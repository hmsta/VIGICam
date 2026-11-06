from unittest.mock import AsyncMock
import pytest


@pytest.mark.asyncio
async def test_identity_blocks_commands_until_same_camera_returns(component):
    mod = component('api')
    api = mod.VIGICamera('camera', 'user', 'password')
    api._post = AsyncMock(return_value={})
    with pytest.raises(mod.VIGIIdentityError):
        api.check_identity({'mac': 'AA-BB-CC-DD-EE-01'}, 'aabbccddee02')
    for method in ('set', 'do'):
        with pytest.raises(mod.VIGIIdentityError):
            await api._request({'method': method})
    api._post.assert_not_awaited()
    with pytest.raises(mod.VIGIIdentityError):
        api.check_identity({}, 'aabbccddee02')
    api.check_identity({'mac': 'AA:BB:CC:DD:EE:02'}, 'aa-bb-cc-dd-ee-02')
    assert api._identity_valid


@pytest.mark.parametrize('value,expected', [('AA%3ABB%3ACC%3ADD%3AEE%3AFF', 'aabbccddeeff'), ('192.168.100.110', None)])
def test_identity_normalization(component, value, expected):
    assert component('api').canonical_mac(value) == expected


def test_entities_keep_config_entry_identity_after_mac_format_changes():
    from boundary_helpers import load_functions
    class Base:
        def __class_getitem__(cls, _): return cls
        def __init__(self, coordinator): pass
    ns = load_functions('entity.py', {'VIGIEntity'}, {'CoordinatorEntity': Base, 'VIGICoordinator': object})
    entity = ns['VIGIEntity'](None, {'device_info': {'mac': 'AA:BB:CC:DD:EE:FF'},
                                  'ip': '192.0.2.1', 'unique_id': 'aa-bb-cc-dd-ee-ff'})
    assert entity._device_id == 'aa-bb-cc-dd-ee-ff'


@pytest.mark.asyncio
async def test_identity_change_while_authenticating_blocks_pending_write(component):
    mod = component('api')
    api = mod.VIGICamera('unused.invalid', 'user', 'pw')
    async def authenticate(*args):
        api._identity_valid = False
        api._stok = 'token'
    api._ensure_authenticated = authenticate
    api._post = AsyncMock(return_value={'error_code': 0})
    with pytest.raises(mod.VIGIIdentityError):
        await api._request({'method': 'set'})
    api._post.assert_not_awaited()
