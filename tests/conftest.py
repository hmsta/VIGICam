"""Load protocol modules without starting Home Assistant or contacting a camera."""
import importlib
import sys
from pathlib import Path
from types import ModuleType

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
