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
