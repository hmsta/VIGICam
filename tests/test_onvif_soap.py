import base64
import hashlib
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import pytest

SOAP = "http://www.w3.org/2003/05/soap-envelope"
EVENTS = "http://www.onvif.org/ver10/events/wsdl"
WSNT = "http://docs.oasis-open.org/wsn/b-2"
TT = "http://www.onvif.org/ver10/schema"
WSA = "http://www.w3.org/2005/08/addressing"


def response(operation):
    return f'<e:Envelope xmlns:e="{SOAP}"><e:Body>{operation}</e:Body></e:Envelope>'


def fault(code="ResourceUnknown"):
    return response(f'''<e:Fault><e:Code><e:Value>e:Sender</e:Value>
        <e:Subcode><e:Value>x:{code}</e:Value></e:Subcode></e:Code>
        <e:Reason><e:Text xml:lang="en">Subscription expired</e:Text></e:Reason></e:Fault>''')


def test_escaped_xml_fresh_security_and_addressing(component):
    soap = component("onvif_soap")
    roots = [ET.fromstring(soap.envelope(
        "http://camera/service?a=1&b=2", "urn:action", "<tev:PullMessages/>",
        "user<&", "test password",
    )) for _ in range(2)]
    root = roots[0]
    ns = soap.NS
    assert root.findtext(".//wsse:Username", namespaces=ns) == "user<&"
    assert root.findtext(".//wsa5:To", namespaces=ns).endswith("?a=1&b=2")
    nonce = root.findtext(".//wsse:Nonce", namespaces=ns)
    created = root.findtext(".//wsu:Created", namespaces=ns)
    expected = base64.b64encode(hashlib.sha1(
        base64.b64decode(nonce) + created.encode() + b"test password"
    ).digest()).decode()
    assert root.findtext(".//wsse:Password", namespaces=ns) == expected
    assert nonce != roots[1].findtext(".//wsse:Nonce", namespaces=ns)
    assert root.findtext(".//wsa5:MessageID", namespaces=ns) != roots[1].findtext(".//wsa5:MessageID", namespaces=ns)
    assert root.findtext(".//wsa5:ReplyTo/wsa5:Address", namespaces=ns) == WSA + "/anonymous"


@pytest.mark.parametrize("status", [200, 500])
def test_fault_not_silently_accepted(component, status):
    soap = component("onvif_soap")
    with pytest.raises(soap.OnvifFault) as error:
        soap.parse_response(fault(), status)
    assert error.value.codes == ("Sender", "ResourceUnknown")
    assert "Subscription expired" in str(error.value)


@pytest.mark.parametrize("text,status", [
    ("<html>failure</html>", 401), ("not XML", 502),
    (response("<Result/>"), 500), (response(""), 200),
    ('<!DOCTYPE x [<!ENTITY x "expanded">]><x>&x;</x>', 200),
])
def test_bad_response_not_success(component, text, status):
    with pytest.raises(component("onvif_soap").OnvifError):
        component("onvif_soap").parse_response(text, status)


@pytest.mark.asyncio
async def test_transport_sends_matching_action_and_checks_fault(component):
    soap = component("onvif_soap")
    session = MagicMock()
    http = AsyncMock(status=500)
    http.text.return_value = fault("NotAuthorized")
    session.post.return_value.__aenter__.return_value = http
    with pytest.raises(soap.OnvifFault):
        await soap.post_soap(session, "http://camera/", "urn:action", "xml", 13)
    assert 'action="urn:action"' in session.post.call_args.kwargs["headers"]["Content-Type"]


@pytest.mark.asyncio
async def test_subscription_reference_and_parameters(component):
    events = component("onvif_events")
    client = events.VIGIOnvifEvents(None, "camera", "user", "password", "entry")
    client._synchronize = AsyncMock()
    client._service_url = "http://camera/events"
    client._soap = AsyncMock(return_value=ET.fromstring(f'''
        <v:CreatePullPointSubscriptionResponse xmlns:v="{EVENTS}" xmlns:a="{WSA}" xmlns:n="{WSNT}">
          <v:SubscriptionReference><a:Address>http://camera:1040/events</a:Address>
            <a:ReferenceParameters><id:Token xmlns:id="urn:camera">abc</id:Token></a:ReferenceParameters>
          </v:SubscriptionReference>
          <n:CurrentTime>2026-10-22T00:00:00Z</n:CurrentTime>
          <n:TerminationTime>2026-10-22T01:00:00Z</n:TerminationTime>
        </v:CreatePullPointSubscriptionResponse>'''))
    assert await client._subscribe()
    root = ET.fromstring(client._envelope(client._sub_address, events._PULL_ACTION, "<tev:PullMessages/>"))
    token = root.find(f"{{{SOAP}}}Header/{{urn:camera}}Token")
    assert token.text == "abc"
    assert token.get(f"{{{WSA}}}IsReferenceParameter") == "true"


@pytest.mark.asyncio
async def test_alternate_prefixes_reordered_attributes_and_sections(component):
    events = component("onvif_events")
    client = events.VIGIOnvifEvents(None, "camera", "user", "password", "entry")
    client._soap = AsyncMock(return_value=ET.fromstring(f'''
        <v:PullMessagesResponse xmlns:v="{EVENTS}" xmlns:n="{WSNT}" xmlns:t="{TT}">
          <v:CurrentTime>2026-10-22T00:00:00Z</v:CurrentTime>
          <v:TerminationTime>2026-10-22T01:00:00Z</v:TerminationTime>
          <n:NotificationMessage xmlns:unused="urn:unused">
            <n:Topic>topic:RuleEngine/topic:CellMotionDetector/topic:Motion</n:Topic>
            <n:Message><t:Message PropertyOperation="Changed">
              <t:Source><t:SimpleItem Value="Area1" Name="Rule"/></t:Source>
              <t:Key><t:SimpleItem Name="Object" Value="42"/></t:Key>
              <t:Data><t:SimpleItem Value="false" Name="IsMotion"/></t:Data>
            </t:Message></n:Message>
          </n:NotificationMessage>
        </v:PullMessagesResponse>'''))
    result = await client._pull()
    assert result[0]["data"] == {"IsMotion": "false"}
    assert result[0]["source"] == {"Rule": "Area1"}
    assert result[0]["key"] == {"Object": "42"}
    assert result[0]["operation"] == "Changed"
