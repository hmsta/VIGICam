from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize('response', [{'errCode': -10009}, {'error_code': -10009}])
async def test_rejected_write_raises(component, response):
    mod = component('openapi')
    api = mod.VIGIOpenAPI('camera', 'user', 'password')
    api._ensure_stok = AsyncMock(return_value='token')
    api._call_raw = AsyncMock(return_value=response)
    with pytest.raises(mod.VIGIOpenAPICallError):
        await api.call('setPeopleDetectionSwitch', {'enabled': 'on'})
    assert await api.call('probe', raise_on_error=False) == response


@pytest.mark.asyncio
async def test_statusless_getter_and_expired_credentials(component):
    mod = component('openapi')
    api = mod.VIGIOpenAPI('camera', 'user', 'password')
    api._ensure_stok = AsyncMock(return_value='token')
    api._call_raw = AsyncMock(return_value={'result': {'enabled': 'on'}})
    assert (await api.call('getSwitch'))['result']['enabled'] == 'on'
    api._call_raw = AsyncMock(return_value={'error_code': -10002})
    with pytest.raises(mod.VIGIOpenAPIAuthError):
        await api.call('getSwitch', raise_on_error=False)
    assert api._call_raw.await_count == 2
