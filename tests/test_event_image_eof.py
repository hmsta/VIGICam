import ssl
from unittest.mock import AsyncMock, MagicMock
import pytest


@pytest.mark.asyncio
async def test_handshake_eof_returns_and_closes_connection(component, monkeypatch):
    mod = component('event_image')
    reader = MagicMock(readline=AsyncMock(return_value=b''))
    writer = MagicMock(drain=AsyncMock(), wait_closed=AsyncMock())
    monkeypatch.setattr(mod.asyncio, 'open_connection', AsyncMock(return_value=(reader, writer)))
    result = await mod._ws_download_h264('camera', 'user', 'password', ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT), 'file', '0')
    assert result is None
    reader.readline.assert_awaited_once()
    writer.close.assert_called_once()
