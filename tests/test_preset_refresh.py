from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest
from boundary_helpers import load_functions


@pytest.mark.asyncio
async def test_preset_service_uses_refreshed_coordinator_list():
    coord = SimpleNamespace(presets=[{'id': '3', 'name': 'New'}], async_update_listeners=MagicMock())
    api = SimpleNamespace(goto_preset=AsyncMock())
    ns = load_functions('__init__.py', {'_Outcome', 'handle_goto_preset'}, {
        'HomeAssistantError': RuntimeError, 'ServiceValidationError': ValueError, 'hass': None,
        '_iter_targets': lambda *_: [('camera.test', {'api': api, 'coordinator': coord,
                                                     'presets': [{'id': '1', 'name': 'Old'}]})]})
    await ns['handle_goto_preset'](SimpleNamespace(data={'preset': 'New'}))
    api.goto_preset.assert_awaited_once_with('3')
    assert coord.last_preset == 'New'


@pytest.mark.asyncio
async def test_refresh_after_save_updates_list_and_forces_followup():
    coord = SimpleNamespace(camera=SimpleNamespace(get_presets=AsyncMock(return_value=[{'id':'2','name':'New'}])),
                            presets=[], async_update_listeners=MagicMock())
    ns = load_functions('coordinator.py', {'async_refresh_presets'}, {'_PRESET_REFRESH_TICKS': 1})
    await ns['async_refresh_presets'](coord)
    assert coord.presets == [{'id':'2','name':'New'}]
    assert coord._preset_refresh_counter == 1
    coord.async_update_listeners.assert_called_once()
