"""Exercise real aiohttp sockets against a local synthetic ONVIF camera."""
import asyncio
import logging
from collections import Counter
from types import SimpleNamespace
from xml.etree import ElementTree as ET

from aiohttp import web
import pytest


@pytest.mark.asyncio
async def test_full_subscription_survives_server_disconnect_without_new_pullpoint(component, sensor_module, monkeypatch, caplog):
    events = component("onvif_events")
    soap = component("onvif_soap")
    caplog.set_level(logging.DEBUG, logger=soap.__name__)
    caplog.set_level(logging.DEBUG, logger=events.__name__)
    calls = Counter()
    notifications = []
    transitions = []
    resumed = asyncio.Event()
    request_errors = []
    auth_values = set()
    connections = Counter()
    connection_headers = []
    base = ""

    async def camera(request):
        connections[request.transport] += 1
        connection_headers.append(request.headers.get("Connection"))
        root = ET.fromstring(await request.text())
        for field in ("Username", "Password", "Nonce"):
            auth_values.add(root.findtext(f".//wsse:{field}", namespaces=soap.NS))
        action = root.findtext("s:Header/wsa5:Action", namespaces=soap.NS)
        operation = root.find("s:Body", soap.NS)[0].tag.split("}")[-1]
        calls[operation] += 1
        if f'action="{action}"' not in request.headers["Content-Type"]:
            request_errors.append("HTTP and WS-Addressing actions disagree")
        if operation != "GetCapabilities" and not action.endswith("Request"):
            request_errors.append("Nonstandard event action")
        if operation in ("PullMessages", "SetSynchronizationPoint", "Unsubscribe"):
            if request.path != "/subscription/one":
                request_errors.append("Subscription operation used wrong endpoint")
            token = root.find("s:Header/{urn:test}Token", soap.NS)
            if token is None or token.text != "reference-token":
                request_errors.append("Lost endpoint reference parameter")
        if operation == "GetCapabilities":
            body = f'''<tds:GetCapabilitiesResponse><tds:Capabilities><tt:Events>
                <tt:XAddr>{base}/events</tt:XAddr></tt:Events></tds:Capabilities></tds:GetCapabilitiesResponse>'''
        elif operation == "CreatePullPointSubscription":
            body = f'''<tev:CreatePullPointSubscriptionResponse><tev:SubscriptionReference>
                <wsa5:Address>{base}/subscription/one</wsa5:Address><wsa5:ReferenceParameters>
                <t:Token xmlns:t="urn:test">reference-token</t:Token></wsa5:ReferenceParameters>
                </tev:SubscriptionReference><wsnt:CurrentTime>2030-01-01T00:00:00Z</wsnt:CurrentTime>
                <wsnt:TerminationTime>2030-01-01T01:00:00Z</wsnt:TerminationTime></tev:CreatePullPointSubscriptionResponse>'''
        elif operation == "SetSynchronizationPoint":
            body = "<tev:SetSynchronizationPointResponse/>"
        elif operation == "PullMessages":
            assert root.findtext("s:Body/tev:PullMessages/tev:Timeout", namespaces=soap.NS) == "PT60S"
            if calls[operation] == 2:
                request.transport.close()  # Complete request received, no SOAP reply.
                return web.Response()
            await asyncio.sleep(0.01)
            body = '''<tev:PullMessagesResponse><tev:CurrentTime>2030-01-01T00:00:00Z</tev:CurrentTime>
                <tev:TerminationTime>2030-01-01T01:00:00Z</tev:TerminationTime>
                <wsnt:NotificationMessage><wsnt:Topic>x:RuleEngine/x:CellMotionDetector/x:Motion</wsnt:Topic>
                <wsnt:Message><tt:Message PropertyOperation="Initialized"><tt:Source>
                <tt:SimpleItem Value="A" Name="Rule"/></tt:Source><tt:Data>
                <tt:SimpleItem Value="true" Name="IsMotion"/></tt:Data></tt:Message></wsnt:Message>
                </wsnt:NotificationMessage></tev:PullMessagesResponse>'''
            if calls[operation] > 2:
                # Recovery returns no state snapshot. The known True must survive.
                response = ET.fromstring(f'<r xmlns:tev="{soap.NS["tev"]}" xmlns:wsnt="{soap.NS["wsnt"]}" xmlns:tt="{soap.NS["tt"]}">{body}</r>')[0]
                response.remove(response.find("wsnt:NotificationMessage", soap.NS))
                body = ET.tostring(response, encoding="unicode")
        elif operation == "Unsubscribe":
            body = "<wsnt:UnsubscribeResponse/>"
        else:
            request_errors.append(f"Unexpected operation {operation}")
            body = "<s:Fault/>"
        namespaces = " ".join(f'xmlns:{key}="{value}"' for key, value in soap.NS.items())
        return web.Response(text=f'<s:Envelope {namespaces}><s:Body>{body}</s:Body></s:Envelope>', content_type="application/soap+xml")

    def dispatch(_hass, signal, value):
        if signal == events.SIGNAL_VIGICAM_EVENT.format("entry"):
            notifications.append(value)
            sensor._handle_event(value)
        elif signal == events.SIGNAL_VIGICAM_CONNECTION.format("entry"):
            transitions.append(value)
            sensor._handle_connection(value)

    app = web.Application()
    app.router.add_post("/{path:.*}", camera)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    base = f"http://127.0.0.1:{runner.addresses[0][1]}"
    monkeypatch.setattr(events, "ONVIF_SERVICE_URL", base + "/device")
    monkeypatch.setattr(events, "TRANSPORT_RETRY_DELAY_S", 0.01)
    monkeypatch.setattr(events, "async_dispatcher_send", dispatch)
    hass = SimpleNamespace(async_create_background_task=lambda coro, name: asyncio.create_task(coro, name=name))
    client = events.VIGIOnvifEvents(hass, "unused", "user<&", "password", "entry")
    description = next(d for d in sensor_module.BINARY_SENSORS if d.event_type == "motion")
    sensor = sensor_module.VIGIEventBinarySensor(SimpleNamespace(last_update_success=True),
        {"entry_id": "entry", "onvif_events": client}, description)
    pull = client._pull

    async def observe_pull():
        if calls["PullMessages"] >= 2:
            assert client.is_connected
            assert sensor.available and sensor.is_on is True
        result = await pull()
        if calls["PullMessages"] >= 3:
            resumed.set()
        return result

    client._pull = observe_pull
    try:
        await client.async_start()
        await asyncio.wait_for(resumed.wait(), 3)
        assert client.is_connected
        assert sensor.available and sensor.is_on is True
        assert transitions == [True]
    finally:
        await client.async_stop()
        await runner.cleanup()
    assert request_errors == []
    assert calls["CreatePullPointSubscription"] == 1
    assert calls["SetSynchronizationPoint"] == 1
    assert calls["Unsubscribe"] == 1
    assert len(notifications) == 1 and notifications[0]["active"] is True
    assert transitions == [True, False]  # Disconnect only when explicitly stopped.
    assert sensor.is_on is None
    assert client._session.closed
    assert client._session.connector is None
    assert any(request_count > 1 for request_count in connections.values())
    assert all(header != "close" for header in connection_headers)
    log = "\n".join(record.getMessage() for record in caplog.records
                    if record.name in (soap.__name__, events.__name__))
    assert "connection=new" in log
    assert "connection=reused" in log
    assert "http_reuse=enabled" in log
    assert "diagnostics=3" in log and "http_timeout=90s" in log
    assert "transition=transport_recovered" in log
    assert "operation=PullMessagesRequest" in log
    assert "error=ServerDisconnectedError" in log
    assert "age_s=" in log and "pull_attempts=2 pull_successes=1" in log
    assert "transition=created" in log and "transition=unsubscribed" in log
    assert "camera_current=2030-01-01T00:00:00+00:00" in log
    assert "parsed_events=1" in log
    assert all(value not in log for value in auth_values if value)
