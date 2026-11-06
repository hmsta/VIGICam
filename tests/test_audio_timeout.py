import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest
from boundary_helpers import load_functions


@pytest.mark.asyncio
async def test_conversion_timeout_kills_child_and_reports_error(component, monkeypatch):
    ns = load_functions('__init__.py', {'communicate_or_kill', '_audio_to_camera_wav'},
                        {'asyncio': asyncio, 'VIGIError': component('api').VIGIError})
    proc = SimpleNamespace(communicate=AsyncMock(side_effect=TimeoutError()), kill=MagicMock(),
                           wait=AsyncMock(), returncode=-9)
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', AsyncMock(return_value=proc))
    with pytest.raises(component('api').VIGIError, match='timed out'):
        await ns['_audio_to_camera_wav'](b'audio')
    proc.kill.assert_called_once()
    proc.wait.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelled_conversion_kills_and_reaps_process():
    ns = load_functions('__init__.py', {'communicate_or_kill'}, {'asyncio': asyncio})
    entered = asyncio.Event()
    async def communicate(**kwargs):
        entered.set()
        await asyncio.Event().wait()
    proc = SimpleNamespace(communicate=communicate, kill=MagicMock(), wait=AsyncMock())
    task = asyncio.create_task(ns['communicate_or_kill'](proc, 20))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    proc.kill.assert_called_once()
    proc.wait.assert_awaited_once()
