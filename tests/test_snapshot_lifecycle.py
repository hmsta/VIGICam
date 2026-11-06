import asyncio
from datetime import datetime, timezone
import logging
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
        '_LOGGER': logging.getLogger('test'), '_POST_EVENT_DELAY_RTSP': 0,
    })
    obj = ns['VIGILastDetectionImage'](SimpleNamespace(hass=SimpleNamespace(async_create_task=asyncio.create_task)),
        {'api': SimpleNamespace(sd_lock=asyncio.Lock(), _identity_valid=True)})
    obj._unsub_dispatcher = MagicMock()
    return obj


@pytest.mark.asyncio
async def test_unload_cancels_snapshot_and_removes_coordinator_listener(snapshot):
    entered = asyncio.Event()
    async def grab(event):
        entered.set()
        await asyncio.Event().wait()
    snapshot._grab_rtsp_snapshot = grab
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
    await snapshot._grab_rtsp_snapshot({'type': 'motion'})
    spawn.assert_not_awaited()
