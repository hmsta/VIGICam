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
    class ValidationError(Exception):
        def __init__(self, **kwargs):
            super().__init__(kwargs.get('translation_key'))
    module('homeassistant.exceptions', ServiceValidationError=ValidationError)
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


@pytest.mark.asyncio
async def test_alarm_requires_output_and_failed_output_is_not_remembered(switches):
    off = {'enabled': 'off', 'light_alarm_enabled': 'off', 'sound_alarm_enabled': 'off'}
    api = SimpleNamespace(get_alarm=AsyncMock(return_value=off), set_alarm=AsyncMock(),
                          set_light_alarm=AsyncMock(side_effect=RuntimeError('rejected')))
    coord = SimpleNamespace(data={'alarm': off}, async_request_refresh=AsyncMock())
    data = {'api': api}
    entities = {d.key: switches.VIGISwitch(coord, data, d) for d in switches.SWITCHES}
    with pytest.raises(RuntimeError):
        await entities['light_alarm'].async_turn_on()
    with pytest.raises(switches.ServiceValidationError, match='alarm_needs_output'):
        await entities['alarm'].async_turn_on()
    api.set_alarm.assert_not_awaited()
    api.get_alarm.return_value = {**off, 'sound_alarm_enabled': 'on'}
    await entities['alarm'].async_turn_on()
    api.set_alarm.assert_awaited_once_with(True)
    assert switches._alarm_has_output({'alarm': {'enabled': 'off'}}, set())
