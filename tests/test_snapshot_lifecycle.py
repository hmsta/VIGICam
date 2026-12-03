import asyncio
from datetime import datetime, timezone
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest
from boundary_helpers import load_functions


@pytest.fixture
def snapshot():
    class Base:
        def __init__(self, coordinator, data):
            self._entry_data = data
            self.hass = coordinator.hass
        async def async_will_remove_from_hass(self):
            self.parent_removed = True
    class Image:
        def __init__(self, hass): pass
    ns = load_functions('image.py', {'VIGILastDetectionImage'}, {
        'VIGIEntity': Base, 'ImageEntity': Image, 'callback': lambda fn: fn,
        'asyncio': asyncio, 'datetime': datetime, 'timezone': timezone,
        '_LOGGER': logging.getLogger('test'), '_POST_EVENT_DELAY_SF': 0,
        'time': time, 'fetch_latest_event_image': AsyncMock(return_value=None),
        'get_ffmpeg_manager': lambda hass: SimpleNamespace(binary='ffmpeg'),
    })
    obj = ns['VIGILastDetectionImage'](SimpleNamespace(hass=SimpleNamespace(async_create_task=asyncio.create_task)),
        {'api': SimpleNamespace(sd_lock=asyncio.Lock(), _identity_valid=True),
         'has_event_capture': True, 'ip': 'camera.invalid', 'username': 'test', 'password': 'test'})
    obj._unsub_dispatcher = MagicMock()
    obj.async_write_ha_state = MagicMock()
    obj.fetch_image = ns['fetch_latest_event_image']
    return obj


@pytest.mark.asyncio
async def test_unload_cancels_snapshot_and_removes_coordinator_listener(snapshot):
    entered = asyncio.Event()
    async def grab(event):
        entered.set()
        await asyncio.Event().wait()
    snapshot._grab_event_image = grab
    snapshot._start_grab({'type': 'motion'})
    await entered.wait()
    await snapshot.async_will_remove_from_hass()
    assert not snapshot._grabbing
    assert snapshot.parent_removed


@pytest.mark.asyncio
async def test_delayed_snapshot_does_not_compete_with_playback(snapshot, monkeypatch):
    await snapshot._entry_data['api'].sd_lock.acquire()
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
    await snapshot._grab_event_image({'type': 'motion'})
    spawn.assert_not_awaited()
    snapshot.fetch_image.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('event_type', ['motion', 'smart_event', 'vehicle'])
async def test_unsupported_camera_never_starts_snapshot_work(snapshot, monkeypatch, event_type):
    snapshot._has_event_capture = False
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
    event = {'type': event_type, 'active': True, 'producer': 'onvif'}
    snapshot._handle_event(event)
    assert snapshot._fallback_task is None
    assert snapshot._grab_task is None
    # Also protect work queued before capability changed.
    await snapshot._grab_frame(event)
    snapshot.fetch_image.assert_not_awaited()
    spawn.assert_not_awaited()
    assert await snapshot.async_image() is None


@pytest.mark.asyncio
async def test_camera_stored_image_updates_last_detection(snapshot):
    snapshot.fetch_image.return_value = {
        'jpeg': b'camera-image', 'label': 'Vehicle', 'file_id': '123',
    }
    snapshot._handle_event({'type': 'vehicle', 'active': True, 'producer': 'openapi'})
    await snapshot._grab_task
    snapshot.fetch_image.assert_awaited_once()
    assert await snapshot.async_image() == b'camera-image'
    assert snapshot.image_last_updated is not None
    assert snapshot._attr_extra_state_attributes['source'] == 'event_capture'
    snapshot.async_write_ha_state.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [None, TimeoutError()])
async def test_missing_camera_image_keeps_previous_without_live_fallback(snapshot, monkeypatch, failure):
    snapshot._cached_image = b'previous-image'
    previous_time = datetime.now(timezone.utc)
    snapshot._image_last_updated = previous_time
    snapshot.fetch_image.side_effect = failure
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
    snapshot._handle_event({'type': 'motion', 'active': True, 'producer': 'onvif'})
    await snapshot._grab_task
    snapshot.fetch_image.assert_awaited_once()
    spawn.assert_not_awaited()
    assert await snapshot.async_image() == b'previous-image'
    assert snapshot.image_last_updated == previous_time
    assert not snapshot._grabbing
