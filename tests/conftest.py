"""Load protocol modules without starting Home Assistant or contacting a camera."""
import importlib
import sys
from pathlib import Path
from types import ModuleType
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def component(monkeypatch):
    # A private package name avoids executing the integration's setup module.
    package = ModuleType("vigicam_test")
    package.__path__ = [str(Path(__file__).parents[1] / "custom_components" / "vigicam")]
    monkeypatch.setitem(sys.modules, "vigicam_test", package)
    core = ModuleType("homeassistant.core")
    core.HomeAssistant = object
    core.callback = lambda func: func
    dispatcher = ModuleType("homeassistant.helpers.dispatcher")
    dispatcher.async_dispatcher_send = lambda *args: None
    dispatcher.async_dispatcher_connect = lambda *args: lambda: None
    monkeypatch.setitem(sys.modules, "homeassistant.core", core)
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.dispatcher", dispatcher)
    yield lambda name: importlib.import_module(f"vigicam_test.{name}")
    for name in list(sys.modules):
        if name.startswith("vigicam_test."):
            del sys.modules[name]


@pytest.fixture
def sensor_module(component, monkeypatch):
    def module(name, **attributes):
        value = ModuleType(name)
        value.__dict__.update(attributes)
        monkeypatch.setitem(sys.modules, name, value)

    @dataclass(frozen=True, kw_only=True)
    class Description:
        key: str
        name: str = ""
        icon: str = ""
        device_class: str = ""

    class Entity:
        def __init__(self, coordinator, entry_data):
            self.coordinator = coordinator
            self._entry_data = entry_data
            self.hass = object()
            self.async_write_ha_state = MagicMock()

        @property
        def available(self):
            return self.coordinator.last_update_success

        async def async_added_to_hass(self):
            pass

        async def async_will_remove_from_hass(self):
            pass

    module("homeassistant.components.binary_sensor", BinarySensorEntity=type("BinarySensorEntity", (), {}),
           BinarySensorEntityDescription=Description,
           BinarySensorDeviceClass=SimpleNamespace(**{key: key for key in ("MOTION", "OCCUPANCY", "TAMPER", "SOUND", "PROBLEM")}))
    module("homeassistant.config_entries", ConfigEntry=object)
    module("homeassistant.helpers.entity", EntityCategory=SimpleNamespace(DIAGNOSTIC="diagnostic"))
    module("homeassistant.helpers.entity_platform", AddEntitiesCallback=object)
    module("homeassistant.helpers.event", async_call_later=MagicMock(return_value=MagicMock()))
    module("vigicam_test.entity", VIGIEntity=Entity)
    return component("binary_sensor")
