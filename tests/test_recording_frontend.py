"""Resource lifecycle tests at the HA boundary; no camera or HA server required."""
import asyncio
from dataclasses import dataclass
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock
import sys

import pytest


@pytest.fixture
def frontend(component, monkeypatch):
    def module(name, **attrs):
        value = ModuleType(name)
        value.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, value)

    @dataclass
    class StaticPath:
        url_path: str
        path: str
        cache_headers: bool

    extra = Mock()
    integration = SimpleNamespace(version="0.8.0")
    module("homeassistant.components.http", StaticPathConfig=StaticPath)
    module("homeassistant.components.frontend", add_extra_js_url=extra)
    module("homeassistant.loader", async_get_integration=AsyncMock(return_value=integration))
    return component("recording_frontend"), extra, integration


class Resources:
    """Model lazy storage, including the different write/read type field names."""
    def __init__(self, items=()):
        self.items = list(items)
        self.loaded = False
        self.writes = []

    async def async_get_info(self):
        await asyncio.sleep(0)
        self.loaded = True
        return {"resources": len(self.items)}

    def async_items(self):
        assert self.loaded
        return list(self.items)

    async def async_create_item(self, data):
        assert "res_type" in data and "type" not in data
        self.writes.append("create")
        self.items.append({"id": "new", "url": data["url"], "type": data["res_type"]})

    async def async_update_item(self, identifier, data):
        self.writes.append("update")
        item = next(item for item in self.items if item["id"] == identifier)
        item.update(url=data["url"], type=data["res_type"])

    async def async_delete_item(self, identifier):
        self.writes.append("delete")
        self.items = [item for item in self.items if item["id"] != identifier]


def hass_for(resources, legacy=False):
    data = {"resources": resources} if legacy else SimpleNamespace(resources=resources)
    return SimpleNamespace(data={"lovelace": data},
                           http=SimpleNamespace(async_register_static_paths=AsyncMock()))


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_initial_setup_and_concurrent_reloads_create_one_resource(frontend, legacy):
    mod, extra, _ = frontend
    resources = Resources()
    hass = hass_for(resources, legacy)
    await asyncio.gather(*(mod.async_register_card(hass) for _ in range(4)))
    await mod.async_register_static(hass)  # Backend attach shares the same route.
    assert resources.items == [{"id": "new", "url": mod.RESOURCE_PATH + "?v=0.8.0", "type": "module"}]
    assert resources.writes == ["create"]
    hass.http.async_register_static_paths.assert_awaited_once()
    extra.assert_not_called()


@pytest.mark.asyncio
async def test_upgrade_adopts_manual_resource_and_removes_only_local_duplicates(frontend):
    mod, extra, integration = frontend
    unrelated = [{"id": "other", "url": "/local/another-card.js", "type": "module"},
                 {"id": "remote", "url": "https://example.invalid" + mod.RESOURCE_PATH, "type": "module"}]
    resources = Resources([
        {"id": "manual", "url": mod.RESOURCE_PATH + "?v=0.8.0b1", "type": "js"},
        {"id": "duplicate", "url": mod.RESOURCE_PATH, "type": "module"}, *unrelated])
    hass = hass_for(resources)
    await mod.async_register_card(hass)
    assert resources.items == [{"id": "manual", "url": mod.RESOURCE_PATH + "?v=0.8.0", "type": "module"}, *unrelated]
    assert resources.writes == ["update", "delete"]
    integration.version = "0.8.1"
    await mod.async_register_card(hass)
    assert resources.items[0]["url"].endswith("?v=0.8.1")
    assert resources.items[0]["id"] == "manual"
    extra.assert_not_called()


@pytest.mark.asyncio
async def test_yaml_resources_use_frontend_without_mutating_user_configuration(frontend):
    mod, extra, _ = frontend
    items = [{"url": "/local/other.js", "type": "module"}]
    resources = SimpleNamespace(async_items=lambda: items)
    hass = hass_for(resources)
    await mod.async_register_card(hass)
    extra.assert_called_once_with(hass, mod.RESOURCE_PATH + "?v=0.8.0")
    assert items == [{"url": "/local/other.js", "type": "module"}]


@pytest.mark.asyncio
async def test_storage_failure_does_not_block_setup_and_can_recover(frontend):
    mod, extra, _ = frontend
    resources = Resources()
    hass = hass_for(resources)
    load = resources.async_get_info
    resources.async_get_info = AsyncMock(side_effect=OSError("storage unavailable"))
    await mod.async_register_card(hass)
    extra.assert_called_once()
    resources.async_get_info = load
    await mod.async_register_card(hass)
    assert len(resources.items) == 1


@pytest.mark.asyncio
async def test_cancelled_resource_setup_propagates_and_retry_succeeds(frontend):
    mod, extra, _ = frontend
    resources = Resources()
    hass = hass_for(resources)
    load = resources.async_get_info
    resources.async_get_info = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await mod.async_register_card(hass)
    extra.assert_not_called()
    resources.async_get_info = load
    await mod.async_register_card(hass)
    assert len(resources.items) == 1


def test_integration_declares_setup_order_and_registers_before_camera_setup():
    import ast
    import json
    from pathlib import Path
    root = Path(__file__).parents[1] / "custom_components/vigicam"
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert {"frontend", "lovelace", "http"} <= set(manifest["dependencies"])
    tree = ast.parse((root / "__init__.py").read_text(encoding="utf-8"))
    setup = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_setup")
    assert any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
               and node.func.id == "async_register_card" for node in ast.walk(setup))
