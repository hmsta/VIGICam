from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest
from boundary_helpers import load_functions


def flow_namespace(component):
    api = component('api')
    return dict(CONF_HOST='host', CONF_USERNAME='username', CONF_PASSWORD='password',
        CONF_VERIFY_SSL='verify_ssl', CONF_LEGACY_TLS='legacy_tls', DEFAULT_USERNAME='admin',
        VIGIAuthError=api.VIGIAuthError, camera_unique_id=api.camera_unique_id,
        canonical_mac=api.canonical_mac, ConfigEntryState=SimpleNamespace(LOADED='loaded'),
        config_entries=SimpleNamespace(SOURCE_IGNORE='ignore'), _LOGGER=MagicMock())


@pytest.mark.asyncio
async def test_readding_same_camera_updates_address_without_replacing_entry(component):
    ns = load_functions('config_flow.py', {'async_step_user', '_legacy_tls_data'}, flow_namespace(component))
    ns['_test_credentials'] = AsyncMock(return_value=({'mac': 'AA:BB:CC:DD:EE:FF'}, False, False))
    entry = SimpleNamespace(unique_id='aa-bb-cc-dd-ee-ff', source='user', state='setup_error',
                            entry_id='existing', data={'host': 'old', 'custom': True})
    entries = SimpleNamespace(async_update_entry=MagicMock(return_value=True), async_schedule_reload=MagicMock())
    flow = SimpleNamespace(async_set_unique_id=AsyncMock(return_value=None),
        _async_current_entries=lambda **kw: [entry], hass=SimpleNamespace(config_entries=entries),
        async_abort=lambda **kw: kw)
    result = await ns['async_step_user'](flow, {'host': 'new', 'username': 'admin', 'password': 'test'})
    assert result['reason'] == 'host_updated'
    entries.async_schedule_reload.assert_called_once_with('existing')
    assert entries.async_update_entry.call_args.kwargs['data'] == {
        'host': 'new', 'username': 'admin', 'password': 'test', 'custom': True, 'verify_ssl': False}
    assert entry.unique_id == 'aa-bb-cc-dd-ee-ff'


@pytest.mark.asyncio
async def test_reauth_rejects_different_camera_and_reloads_unchanged_credentials(component):
    ns = load_functions('config_flow.py', {'async_step_reauth_confirm', '_legacy_tls_data'}, flow_namespace(component))
    ns['_test_credentials'] = AsyncMock(return_value=({'mac': 'AA:BB:CC:DD:EE:01'}, False, False))
    entry = SimpleNamespace(unique_id='aabbccddee02', title='Camera', state='loaded', entry_id='existing', data={'host': 'camera'})
    entries = SimpleNamespace(async_get_entry=lambda _: entry, async_update_entry=MagicMock(return_value=False),
                              async_schedule_reload=MagicMock())
    flow = SimpleNamespace(context={'entry_id': 'existing'}, _host='camera', _username='admin',
                           hass=SimpleNamespace(config_entries=entries), async_abort=lambda **kw: kw)
    assert (await ns['async_step_reauth_confirm'](flow, {'password': 'test'}))['reason'] == 'wrong_camera'
    entries.async_update_entry.assert_not_called()
    ns['_test_credentials'].return_value = ({'mac': 'AA-BB-CC-DD-EE-02'}, False, False)
    assert (await ns['async_step_reauth_confirm'](flow, {'password': 'test'}))['reason'] == 'reauth_successful'
    entries.async_schedule_reload.assert_called_once_with('existing')
