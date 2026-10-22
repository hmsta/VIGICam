import logging
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from test_onvif_soap import fault, response


@pytest.mark.parametrize("url,expected", [
    ("http://user:secret@camera:1040/event?token=private#fragment", "http://camera:1040/event"),
    ("http://[::1]:1040/events", "http://[::1]:1040/events"),
    ("http://camera/events", "http://camera/events"),
])
def test_diagnostic_endpoint_omits_credentials(component, url, expected):
    assert component("onvif_soap").debug_endpoint(url) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "fault", "disconnect"])
async def test_http_logs_metadata_without_xml_or_url_secrets(component, caplog, outcome):
    soap = component("onvif_soap")
    caplog.set_level(logging.DEBUG, logger=soap.__name__)
    session = MagicMock()
    http = AsyncMock(status=500 if outcome == "fault" else 200)
    http.headers = {"Connection": "keep-alive", "Keep-Alive": "timeout=90, max=10"}
    http.text.return_value = fault("NotAuthorized") if outcome == "fault" else response("<Result/>")
    session.post.return_value.__aenter__.return_value = http
    if outcome == "disconnect":
        session.post.return_value.__aenter__.side_effect = aiohttp.ServerDisconnectedError("private-error-text")
    args = (session, "http://urluser:urlpassword@camera:1040/event?secret=private-query", "urn:action",
            "private-request-with-authentication", 13)
    if outcome == "success":
        await soap.post_soap(*args)
    else:
        with pytest.raises((soap.OnvifFault, aiohttp.ServerDisconnectedError)):
            await soap.post_soap(*args)
    log = caplog.text
    assert "endpoint=http://camera:1040/event" in log
    assert "elapsed=" in log
    if outcome == "fault":
        assert "status=500" in log and "NotAuthorized" in log
    elif outcome == "disconnect":
        assert "ServerDisconnectedError" in log
    else:
        assert "status=200" in log and "timeout=90, max=10" in log
    for secret in ("urluser", "urlpassword", "private-query", "private-request", "private-error-text", "<Result", "<e:Fault"):
        assert secret not in log
