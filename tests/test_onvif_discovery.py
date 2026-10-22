from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET

import pytest


@pytest.mark.asyncio
async def test_advertised_service_urls(component, monkeypatch):
    soap = component("onvif_soap")
    xml = f'''<d:GetCapabilitiesResponse xmlns:d="{soap.NS['tds']}" xmlns:t="{soap.NS['tt']}">
        <d:Capabilities><t:Events><t:XAddr>http://camera:8080/events</t:XAddr></t:Events>
        <t:Media><t:XAddr>http://camera/media</t:XAddr></t:Media>
        <t:PTZ><t:XAddr>http://camera/ptz</t:XAddr></t:PTZ></d:Capabilities>
        </d:GetCapabilitiesResponse>'''
    monkeypatch.setattr(soap, "post_soap", AsyncMock(return_value=ET.fromstring(xml)))
    result = await soap.discover_services(None, "http://camera/service", "user", "password")
    assert result == {"Events": "http://camera:8080/events", "Media": "http://camera/media", "PTZ": "http://camera/ptz"}


@pytest.mark.asyncio
async def test_discovery_does_not_hide_authentication_faults(component, monkeypatch):
    soap = component("onvif_soap")
    monkeypatch.setattr(soap, "post_soap", AsyncMock(side_effect=soap.OnvifFault(("NotAuthorized",), "denied")))
    with pytest.raises(soap.OnvifFault):
        await soap.discover_services(None, "http://camera/service", "user", "password")


@pytest.mark.asyncio
async def test_ptz_selects_capable_profile_and_uses_ptz_endpoint(component, monkeypatch):
    ptz = component("onvif_ptz")
    soap = component("onvif_soap")
    discover = AsyncMock(return_value={"Media": "http://camera/media", "PTZ": "http://camera:8080/ptz"})
    monkeypatch.setattr(ptz, "discover_services", discover)
    xml = f'''<m:GetProfilesResponse xmlns:m="{soap.NS['trt']}" xmlns:t="{soap.NS['tt']}">
        <m:Profiles token="fixed"/>
        <m:Profiles token="ptz&amp;2"><t:PTZConfiguration token="config"/></m:Profiles>
        </m:GetProfilesResponse>'''
    post = AsyncMock(return_value=ET.fromstring(xml))
    monkeypatch.setattr(ptz, "post_soap", post)
    client = ptz.VIGIOnvifPtz("camera", "user", "password")
    try:
        await client._ensure_profile()
        await client._ensure_profile()
        assert client._profile_token == "ptz&2"
        assert client._url == "http://camera:8080/ptz"
        assert post.call_args.args[1] == "http://camera/media"
        discover.assert_awaited_once()
    finally:
        await client.close()
