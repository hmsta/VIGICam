import asyncio
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import pytest


@pytest.fixture
def ptz_client(component):
    ptz = component("onvif_ptz")
    client = ptz.VIGIOnvifPtz("camera", "user", "password")
    client._profile_token = "custom&profile"
    client._config_token = "config"
    client._timeout_range = (1, 60)
    client._soap = AsyncMock()
    return client


@pytest.mark.asyncio
async def test_jog_sets_device_deadline_and_stop_timer(component, ptz_client):
    soap = component("onvif_soap")
    await ptz_client.jog(0.3, 0, 0, 1)
    action, body = ptz_client._soap.call_args.args
    request = ET.fromstring(ptz_client._envelope("urn:action", body))
    assert action == "ContinuousMove"
    assert request.findtext(".//tptz:Timeout", namespaces=soap.NS) == "PT1S"
    assert request.findtext(".//tptz:ProfileToken", namespaces=soap.NS) == "custom&profile"
    assert ptz_client._stop_task is not None
    await ptz_client.close()
    assert [call.args[0] for call in ptz_client._soap.call_args_list] == ["ContinuousMove", "Stop"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [TimeoutError(), asyncio.CancelledError()])
async def test_lost_or_cancelled_move_reply_still_stops(ptz_client, failure):
    ptz_client._soap.side_effect = [failure, None]
    with pytest.raises(type(failure)):
        await ptz_client.jog(0.3, 0, 0, 1)
    assert [call.args[0] for call in ptz_client._soap.call_args_list] == ["ContinuousMove", "Stop"]
    assert not ptz_client._moving
    await ptz_client.close()


@pytest.mark.asyncio
async def test_new_jog_replaces_previous_stop_without_leaving_tasks(ptz_client):
    await ptz_client.jog(0.3, 0, 0, 20)
    previous = ptz_client._stop_task
    await ptz_client.jog(-0.3, 0, 0, 20)
    assert previous.done()
    assert ptz_client._stop_task is not previous
    current = ptz_client._stop_task
    await ptz_client.close()
    assert current.done()
    assert ptz_client._stop_task is None


@pytest.mark.asyncio
async def test_close_never_reopens_session(component, ptz_client):
    ptz_client._session = MagicMock(closed=False)
    ptz_client._session.close = AsyncMock()
    await ptz_client.jog(0.3, 0, 0, 20)
    timer = ptz_client._stop_task
    await ptz_client.close()
    assert timer.done()
    ptz_client._session.close.assert_awaited_once()
    with pytest.raises(component("onvif_soap").OnvifError, match="closed"):
        await ptz_client.jog(0.3, 0, 0, 20)


@pytest.mark.asyncio
async def test_auto_stop_uses_same_serialized_stop_path(ptz_client):
    await ptz_client._delayed_stop(0)
    ptz_client._soap.assert_awaited_once()
    assert ptz_client._soap.call_args.args[0] == "Stop"
    await ptz_client.close()


@pytest.mark.asyncio
async def test_limits_come_from_camera_options(component, ptz_client, monkeypatch):
    ptz = component("onvif_ptz")
    soap = component("onvif_soap")
    ptz_client._timeout_range = None
    xml = f'''<p:GetConfigurationOptionsResponse xmlns:p="{soap.NS['tptz']}" xmlns:t="{soap.NS['tt']}">
        <p:PTZConfigurationOptions><t:PTZTimeout><t:Min>PT2S</t:Min><t:Max>PT1M</t:Max>
        </t:PTZTimeout></p:PTZConfigurationOptions></p:GetConfigurationOptionsResponse>'''
    monkeypatch.setattr(ptz, "post_soap", AsyncMock(return_value=ET.fromstring(xml)))
    try:
        assert await ptz_client._device_timeout(1) == 2  # Local Stop still occurs at 1 second.
        with pytest.raises(soap.OnvifError, match="up to 60"):
            await ptz_client._device_timeout(61)
    finally:
        await ptz_client.close()


@pytest.mark.asyncio
async def test_preset_token_is_escaped(ptz_client, component):
    await ptz_client.goto_preset("preset<&")
    body = ptz_client._soap.call_args.args[1]
    root = ET.fromstring(ptz_client._envelope("urn:action", body))
    assert root.findtext(".//tptz:PresetToken", namespaces=component("onvif_soap").NS) == "preset<&"
    await ptz_client.close()
