import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_storage_timeout_preserves_presence_but_marks_unavailable(component, monkeypatch):
    class Coordinator:
        def __class_getitem__(cls, _):
            return cls
        def __init__(self, *args, **kwargs):
            pass
    mod = ModuleType("homeassistant.helpers.update_coordinator")
    mod.DataUpdateCoordinator = Coordinator
    mod.UpdateFailed = type("UpdateFailed", (Exception,), {})
    monkeypatch.setitem(sys.modules, mod.__name__, mod)
    module = component("coordinator")
    names = ["device_info", "motion_detection", "image_switch", "image_common", "alarm", "led", "audio_speaker",
             "audio_microphone", "storage", "tamper", "network", "lens_mask", "connection_info"]
    api = SimpleNamespace(**{f"get_{name}": AsyncMock(return_value={}) for name in names})
    api.get_device_info.return_value = {"mac": "AABBCCDDEEFF"}
    api.get_storage.return_value = {"status": "normal"}
    coordinator = module.VIGICoordinator(None, api)
    api.get_motion_detection.return_value = {'enabled': 'on'}
    await coordinator._async_update_data()
    assert coordinator.has_sd_card and coordinator.storage_available and coordinator.sd_presence_known
    api.get_storage.side_effect = component("api").VIGIError("timeout")
    data = await coordinator._async_update_data()
    assert coordinator.has_sd_card
    assert not coordinator.storage_available and not coordinator.sd_presence_known
    assert data["storage"] == {}
    api.get_motion_detection.side_effect = component('api').VIGIError('one failed read')
    for _ in range(3):
        assert (await coordinator._async_update_data())['motion']['enabled'] == 'on'
    assert (await coordinator._async_update_data())['motion'] == {}
    api.get_device_info.side_effect = component("api").VIGIError("offline")
    with pytest.raises(mod.UpdateFailed):
        await coordinator._async_update_data()
    errors = ModuleType('homeassistant.exceptions')
    errors.ConfigEntryAuthFailed = type('ConfigEntryAuthFailed', (Exception,), {})
    monkeypatch.setitem(sys.modules, errors.__name__, errors)
    stop = AsyncMock()
    broken_stop = AsyncMock(side_effect=RuntimeError("cleanup failed"))
    coordinator.stop_on_auth_failure.extend([broken_stop, stop])
    api.get_device_info.side_effect = None
    api.get_motion_detection.side_effect = component('api').VIGIAuthError('changed password')
    for _ in range(2):
        with pytest.raises(errors.ConfigEntryAuthFailed):
            await coordinator._async_update_data()
    stop.assert_awaited_once()


def test_sd_capability_is_unavailable_during_unknown_storage(sensor_module):
    coordinator = SimpleNamespace(last_update_success=True, has_sd_card=True, sd_presence_known=False)
    desc = sensor_module.VIGICapabilityDescription(key="cap_sd_card", name="SD Card", icon="mdi:sd")
    sensor = sensor_module.VIGICapabilityBinarySensor(coordinator, {}, desc)
    assert not sensor.available
    assert sensor.is_on  # Last known presence is retained, not published as removal.
