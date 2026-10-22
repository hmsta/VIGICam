from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


def test_property_dispatch_preserves_false_and_deletion(component, monkeypatch):
    events = component("onvif_events")
    send = MagicMock()
    monkeypatch.setattr(events, "async_dispatcher_send", send)
    client = events.VIGIOnvifEvents(None, "camera", "user", "password", "entry")
    event = {"topic": "p:RuleEngine/p:CellMotionDetector/p:Motion", "source": {"Rule": "A"},
             "key": {"Object": "1"}, "data": {"IsMotion": "false"}, "operation": "Changed"}
    client._dispatch(event)
    result = send.call_args.args[-1]
    assert result["active"] is False
    assert result["is_property"] is True
    assert result["area"] == "A"
    client._dispatch({**event, "data": {}, "operation": "Deleted"})
    assert send.call_args.args[-1]["active"] is False
    assert send.call_args.args[-1]["operation"] == "Deleted"
    send.reset_mock()
    client._dispatch({**event, "data": {"IsMotion": "unknown"}})
    send.assert_not_called()
    client._dispatch({**event, "data": {"IsMotion": "unknown"}, "operation": None})
    send.assert_not_called()


def test_openapi_disconnect_does_not_erase_known_onvif_off(sensor):
    sensor._handle_event(event("A", operation="Deleted"))
    assert sensor.is_on is False
    sensor._handle_openapi_connection(False)
    assert sensor.is_on is False


def test_onvif_disconnect_does_not_erase_openapi_pulse_state(sensor_module):
    description = next(d for d in sensor_module.OPENAPI_BINARY_SENSORS if d.event_type == "vehicle")
    sensor = sensor_module.VIGIEventBinarySensor(SimpleNamespace(last_update_success=True),
        {"entry_id": "entry"}, description)
    sensor._is_on = False
    sensor._handle_connection(False)
    assert sensor.is_on is False


@pytest.fixture
def sensor(sensor_module):
    description = next(d for d in sensor_module.BINARY_SENSORS if d.event_type == "motion")
    return sensor_module.VIGIEventBinarySensor(
        SimpleNamespace(last_update_success=True),
        {"entry_id": "entry", "onvif_events": SimpleNamespace(is_connected=True)}, description,
    )


def event(zone, active=True, **kwargs):
    return {"type": "motion", "producer": "onvif", "source_id": zone, "area": zone,
            "active": active, "is_property": True, "operation": "Changed", **kwargs}


def test_independent_zones_and_no_property_auto_clear(sensor_module, sensor):
    sensor._handle_event(event("A"))
    sensor._handle_event(event("B"))
    sensor._handle_event(event("A", False))
    assert sensor.is_on is True
    assert sensor._attr_extra_state_attributes["detection_zones"] == ["B"]
    sensor_module.async_call_later.assert_not_called()
    sensor._handle_event(event("B", False, operation="Deleted"))
    assert sensor.is_on is False


def test_pulse_expires_only_its_own_source(sensor_module, sensor):
    sensor._handle_event(event("persistent"))
    sensor._handle_event(event("pulse", is_property=False, operation=None))
    callback = sensor_module.async_call_later.call_args.args[-1]
    callback(None)
    assert sensor.is_on is True
    assert sensor._attr_extra_state_attributes["detection_zones"] == ["persistent"]


def test_availability_tracks_event_transport_and_drops_stale_state(sensor):
    sensor._handle_event(event("A"))
    assert sensor.available
    sensor._entry_data["onvif_events"].is_connected = False
    sensor._handle_connection(False)
    assert not sensor.available
    assert sensor.is_on is None
    sensor._entry_data["onvif_events"].is_connected = True
    sensor._handle_connection(True)
    assert sensor.is_on is None  # Wait for synchronization, do not invent an Off state.


@pytest.mark.asyncio
async def test_removal_cancels_all_pulse_timers(sensor_module, sensor):
    cancels = [MagicMock(), MagicMock()]
    sensor_module.async_call_later.side_effect = cancels
    sensor._handle_event(event("A", is_property=False))
    sensor._handle_event(event("B", is_property=False))
    await sensor.async_will_remove_from_hass()
    assert all(cancel.call_count == 1 for cancel in cancels)
