import sys
from dataclasses import dataclass
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock
import pytest


@pytest.fixture
def switches(component, monkeypatch):
    @dataclass(frozen=True, kw_only=True)
    class Description:
        key: str
        name: str = ''
        icon: str = ''
        entity_category: str = ''
        entity_registry_enabled_default: bool = True
    def module(name, **attrs):
        mod = ModuleType(name); mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)
    class Entity:
        def __init__(self, coordinator, data):
            self.coordinator, self._entry_data = coordinator, data
            self.entity_id = 'switch.test'
    module('homeassistant.components.switch', SwitchEntity=type('Switch', (), {}), SwitchEntityDescription=Description)
    module('homeassistant.config_entries', ConfigEntry=object)
    module('homeassistant.const', EntityCategory=SimpleNamespace(CONFIG='config'))
    module('homeassistant.helpers.entity_platform', AddEntitiesCallback=object)
    module('vigicam_test.entity', VIGIEntity=Entity)
    return component('switch')


@pytest.mark.asyncio
async def test_fresh_fields_preserved_and_rejected_write_falls_back(switches, component):
    desc = next(d for d in switches.SWITCHES if d.key == 'person_detection')
    api = SimpleNamespace(set_person_detection=AsyncMock())
    fresh = {'enabled': 'off', 'msg_push_enabled': 'off', 'record_enabled': 'on'}
    oapi = SimpleNamespace(call=AsyncMock(side_effect=[{'result': fresh}, {}]))
    coord = SimpleNamespace(data={'openapi_people': {'enabled': 'off', 'msg_push_enabled': 'on'}},
                            async_request_refresh=AsyncMock())
    entity = switches.VIGISwitch(coord, {'api': api, 'openapi': oapi}, desc)
    await entity.async_turn_on()
    assert oapi.call.await_args_list[1].args[1] == {**fresh, 'enabled': 'on'}
    oapi.call.side_effect = [{'result': fresh}, component('openapi').VIGIOpenAPICallError('setter', -10009)]
    await entity.async_turn_on()
    api.set_person_detection.assert_awaited_once_with(True)
    api.set_person_detection.reset_mock()
    oapi.call.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        await entity.async_turn_on()
    api.set_person_detection.assert_not_awaited()
