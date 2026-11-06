from unittest.mock import AsyncMock, MagicMock
import pytest


@pytest.mark.asyncio
async def test_shared_session_has_request_timeout_and_malformed_reply_is_retryable(component):
    mod = component('api')
    response = MagicMock()
    response.json = AsyncMock(return_value=[])
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock(closed=False)
    session.post.return_value = context
    api = mod.VIGICamera('camera', 'user', 'password', session=session)
    with pytest.raises(mod.VIGIError):
        await api._post('https://camera/', {})
    assert session.post.call_args.kwargs['timeout'].total == 10
