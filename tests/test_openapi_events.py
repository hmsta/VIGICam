from types import SimpleNamespace
from unittest.mock import MagicMock
from unittest.mock import AsyncMock
import pytest
import asyncio


def test_shared_events_fall_back_only_when_onvif_is_unavailable(component, monkeypatch):
    events = component("openapi_events")
    send = MagicMock()
    monkeypatch.setattr(events, "async_dispatcher_send", send)
    onvif = SimpleNamespace(is_connected=True)
    listener = events.VIGIOpenAPIEventListener(None, SimpleNamespace(_ip="camera"), "entry", onvif)
    assert not listener.provides("motion")
    listener._dispatch("MotionDetection", "Area1")
    assert listener.provides("motion")
    send.assert_not_called()
    onvif.is_connected = False
    listener._dispatch("MotionDetection", "Area1")
    result = send.call_args.args[-1]
    assert result["type"] == "motion"
    assert result["active"] is True
    assert result["is_property"] is False
    assert result["producer"] == "openapi"


@pytest.mark.asyncio
async def test_notification_check_never_writes_camera_settings(component):
    mod = component('openapi_events')
    api = SimpleNamespace(_ip='camera', err_code=lambda r: r.get('errCode', 0),
        call=AsyncMock(return_value={'result': {'enabled': 'on', 'msg_push_enabled': 'off'}}))
    listener = mod.VIGIOpenAPIEventListener(None, api, 'entry')
    await listener._check_msg_push()
    assert api.call.await_count == 7
    assert all(call.args[0].startswith('get') and len(call.args) == 1 for call in api.call.await_args_list)


@pytest.mark.asyncio
async def test_healthy_connection_resets_reconnect_backoff(component, monkeypatch):
    mod = component('openapi_events')
    listener = mod.VIGIOpenAPIEventListener(None, SimpleNamespace(_ip='camera'), 'entry')
    listener._msg_push_initialised = True
    attempts = 0
    delays = []
    async def connect():
        nonlocal attempts
        attempts += 1
        if attempts == 3:
            listener._set_connected(True)
        if attempts == 4:
            raise asyncio.CancelledError
        raise mod.VIGIOpenAPIError('connection closed')
    async def sleep(delay):
        delays.append(delay)
    listener._connect_and_stream = connect
    monkeypatch.setattr(mod.asyncio, 'sleep', sleep)
    await listener._run_loop()
    assert delays == [5, 10, 5]


def test_dedicated_openapi_types_are_always_dispatched(component, monkeypatch):
    events = component("openapi_events")
    send = MagicMock()
    monkeypatch.setattr(events, "async_dispatcher_send", send)
    listener = events.VIGIOpenAPIEventListener(None, SimpleNamespace(_ip="camera"), "entry", SimpleNamespace(is_connected=True))
    listener._dispatch("VehicleDetection")
    assert send.call_args.args[-1]["type"] == "vehicle"
    assert listener.provides("vehicle")
    assert not listener.provides("smart_event")


def test_connection_health_emits_transitions_and_expires(component, monkeypatch):
    events = component("openapi_events")
    send = MagicMock()
    monkeypatch.setattr(events, "async_dispatcher_send", send)
    listener = events.VIGIOpenAPIEventListener(None, SimpleNamespace(_ip="camera"), "entry")
    listener._task = MagicMock()
    listener._task.done.return_value = False
    assert not listener.is_connected
    listener._set_connected(True)
    assert listener.is_connected
    listener._set_connected(True)
    assert send.call_count == 1
    listener._last_message -= 46
    assert not listener.is_connected
    listener._set_connected(False)
    assert send.call_args.args[-1] is False


def test_sensor_uses_observed_fallback_and_clears_it_on_onvif_return(sensor_module):
    description = next(d for d in sensor_module.BINARY_SENSORS if d.event_type == "motion")
    onvif = SimpleNamespace(is_connected=False)
    openapi = SimpleNamespace(is_connected=True, provides=lambda event_type: event_type == "motion")
    sensor = sensor_module.VIGIEventBinarySensor(SimpleNamespace(last_update_success=True),
        {"entry_id": "entry", "onvif_events": onvif, "openapi_events": openapi}, description)
    assert sensor.available
    sensor._handle_event({"type": "motion", "active": True, "producer": "openapi", "area": "A"})
    assert sensor.is_on
    onvif.is_connected = True
    sensor._handle_connection(True)
    assert sensor.is_on is None
    assert not sensor._clear_cancels
