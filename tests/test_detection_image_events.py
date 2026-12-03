import asyncio
from types import SimpleNamespace, MethodType
from unittest.mock import MagicMock, AsyncMock
import pytest
from boundary_helpers import load_functions


@pytest.fixture
def image_events():
    clock = SimpleNamespace(monotonic=lambda: 10)
    ns = load_functions('image.py', {'_handle_event', '_smart_event_fallback'}, {
        'callback': lambda fn: fn, 'time': clock, 'asyncio': SimpleNamespace(sleep=AsyncMock()), '_OPENAPI_WAIT_S': 2})
    instance = SimpleNamespace(_has_event_capture=True, _include_audio=False, _last_openapi_event=float('-inf'), _fallback_task=None,
                              _unsub_dispatcher=True, _start_grab=MagicMock(), hass=SimpleNamespace(async_create_task=asyncio.create_task))
    for name in ('_handle_event', '_smart_event_fallback'):
        setattr(instance, name, MethodType(ns[name], instance))
    return instance


@pytest.mark.asyncio
async def test_audio_event_suppresses_smart_catchall_snapshot(image_events):
    obj = image_events
    obj._handle_event({'active': True, 'type': 'smart_event', 'producer': 'onvif'})
    obj._handle_event({'active': True, 'type': 'audio_anomaly', 'producer': 'openapi'})
    await obj._fallback_task
    obj._start_grab.assert_not_called()


@pytest.mark.asyncio
async def test_smart_fallback_runs_when_named_event_is_missing(image_events):
    event = {'active': True, 'type': 'smart_event', 'producer': 'onvif'}
    image_events._handle_event(event)
    await image_events._fallback_task
    image_events._start_grab.assert_called_once_with(event)


@pytest.mark.asyncio
async def test_vehicle_and_audio_opt_in_still_capture(image_events):
    vehicle = {'active': True, 'type': 'vehicle', 'producer': 'openapi'}
    image_events._handle_event(vehicle)
    image_events._start_grab.assert_called_with(vehicle)
    image_events._include_audio = True
    audio = {'active': True, 'type': 'audio_anomaly', 'producer': 'openapi'}
    image_events._handle_event(audio)
    image_events._start_grab.assert_called_with(audio)
