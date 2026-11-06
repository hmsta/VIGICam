import asyncio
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


@pytest.mark.asyncio
async def test_concurrent_openapi_calls_share_one_login(component):
    api = component('openapi').VIGIOpenAPI('unused.invalid', 'user', 'pw')
    async def auth():
        await asyncio.sleep(0)
        return 'fresh'
    api._do_auth = AsyncMock(side_effect=auth)
    api._call_raw = AsyncMock(return_value={'errCode': 0})
    await asyncio.gather(*(api.call('getStatus') for _ in range(10)))
    api._do_auth.assert_awaited_once()


@pytest.mark.asyncio
async def test_late_expiry_response_reuses_already_refreshed_token(component):
    import time
    api = component('openapi').VIGIOpenAPI('unused.invalid', 'user', 'pw')
    api._stok, api._stok_expiry = 'old', time.monotonic() + 60
    both_started, release_old = asyncio.Event(), asyncio.Event()
    old_calls = 0
    async def raw(token, method, params):
        nonlocal old_calls
        if token == 'old':
            old_calls += 1
            if old_calls == 2:
                both_started.set()
            await release_old.wait()
            return {'errCode': -10002}
        return {'errCode': 0}
    api._call_raw = raw
    api._do_auth = AsyncMock(return_value='fresh')
    tasks = [asyncio.create_task(api.call('getStatus')) for _ in range(2)]
    await both_started.wait()
    release_old.set()
    await asyncio.gather(*tasks)
    api._do_auth.assert_awaited_once()


@pytest.mark.asyncio
async def test_non_object_openapi_response_is_not_success(component):
    mod = component('openapi')
    api = mod.VIGIOpenAPI('unused.invalid', 'user', 'pw')
    api._ensure_stok = AsyncMock(return_value='token')
    api._call_raw = AsyncMock(return_value=[])
    with pytest.raises(mod.VIGIOpenAPIError):
        await api.call('setSomething', {})


@pytest.mark.asyncio
async def test_openapi_write_rechecks_identity_after_auth(component):
    mod = component('openapi')
    allowed = True
    api = mod.VIGIOpenAPI('unused.invalid', 'user', 'pw', write_allowed=lambda: allowed)
    async def token():
        nonlocal allowed
        allowed = False
        return 'token'
    api._ensure_stok = token
    api._call_raw = AsyncMock(return_value={'errCode': 0})
    with pytest.raises(mod.VIGIOpenAPIError, match='identity'):
        await api.call('motorMove', {})
    api._call_raw.assert_not_awaited()
