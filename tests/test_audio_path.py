from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest
from boundary_helpers import load_functions


@pytest.mark.asyncio
async def test_disallowed_audio_path_is_checked_in_executor(component):
    check = MagicMock()
    executor = AsyncMock(return_value=False)
    hass = SimpleNamespace(config=SimpleNamespace(is_allowed_path=check), async_add_executor_job=executor)
    ns = load_functions('__init__.py', {'_fetch_audio_bytes'}, {'VIGIError': component('api').VIGIError})
    with pytest.raises(component('api').VIGIError, match='not allowed'):
        await ns['_fetch_audio_bytes'](hass, '/private/secret.wav')
    executor.assert_awaited_once_with(check, '/private/secret.wav')
    check.assert_not_called()
