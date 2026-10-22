import asyncio
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import aiohttp
import pytest

from test_onvif_soap import EVENTS, WSNT


def timed_response(operation="RenewResponse", current="00:00:00", expiry="01:00:00"):
    ns = EVENTS if operation == "PullMessagesResponse" else WSNT
    return ET.fromstring(f'''<r:{operation} xmlns:r="{ns}">
        <r:CurrentTime>2026-10-22T{current}Z</r:CurrentTime>
        <r:TerminationTime>2026-10-22T{expiry}Z</r:TerminationTime>
    </r:{operation}>''')


@pytest.fixture
def client(component):
    events = component("onvif_events")
    client = events.VIGIOnvifEvents(None, "camera", "user", "password", "entry")
    client._session = MagicMock(closed=False)
    client._session.close = AsyncMock()
    client._synchronize = AsyncMock()
    client._sub_address = "http://camera:1040/events"
    client._update_expiry(timed_response(), "wsnt")
    return client


def test_clock_skew_and_short_lease_renewal(component, client, monkeypatch):
    events = component("onvif_events")
    monkeypatch.setattr(events.time, "monotonic", lambda: 1000)
    client._update_expiry(timed_response(expiry="00:01:00"), "wsnt", renewed=True)
    assert client._expiry_deadline == 1060
    assert client._renew_at == 1030
    monkeypatch.setattr(events.time, "monotonic", lambda: 1010)
    client._update_expiry(timed_response("PullMessagesResponse", "00:00:10", "00:01:00"), "tev")
    assert client._renew_at == 1030  # Poll responses do not keep postponing renewal.


@pytest.mark.asyncio
async def test_renew_updates_expiry(component, client, monkeypatch):
    events = component("onvif_events")
    monkeypatch.setattr(events.time, "monotonic", lambda: 5000)
    client._soap = AsyncMock(return_value=timed_response(expiry="02:00:00"))
    await client._renew()
    assert client._sub_expiry.hour == 2
    assert client._expiry_deadline == 12200
    assert client._renew_at == 11900


@pytest.mark.parametrize("xml", ["<r/>", '<r xmlns="http://docs.oasis-open.org/wsn/b-2"><CurrentTime>bad</CurrentTime></r>'])
def test_missing_times_cannot_reuse_old_expiry(component, client, xml):
    with pytest.raises(component("onvif_soap").OnvifError):
        client._update_expiry(ET.fromstring(xml), "wsnt")


@pytest.mark.asyncio
async def test_disconnect_retries_same_subscription(component, client, monkeypatch):
    events = component("onvif_events")
    client._pull = AsyncMock(side_effect=[aiohttp.ServerDisconnectedError(), [], asyncio.CancelledError()])
    client._subscribe = AsyncMock()
    client._unsubscribe = AsyncMock()
    sleep = AsyncMock()
    monkeypatch.setattr(events.asyncio, "sleep", sleep)
    await client._poll_loop()
    assert client._pull.await_count == 3
    assert client._sub_address == "http://camera:1040/events"
    client._subscribe.assert_not_awaited()
    client._unsubscribe.assert_not_awaited()
    client._synchronize.assert_awaited_once()
    sleep.assert_awaited_once_with(events.TRANSPORT_RETRY_DELAY_S)


@pytest.mark.asyncio
async def test_repeated_disconnects_release_and_back_off(component, client, monkeypatch):
    events = component("onvif_events")
    client._pull = AsyncMock(side_effect=aiohttp.ServerDisconnectedError())
    client._soap = AsyncMock(return_value=ET.fromstring(f'<n:UnsubscribeResponse xmlns:n="{WSNT}"/>'))

    async def sleep(delay):
        if delay == events.RESUBSCRIBE_DELAY_S:
            raise asyncio.CancelledError()

    monkeypatch.setattr(events.asyncio, "sleep", sleep)
    await client._poll_loop()
    assert client._pull.await_count == events.TRANSPORT_RETRIES + 1
    assert client._soap.call_args.args[1] == events._UNSUBSCRIBE_ACTION
    assert client._sub_address is None


@pytest.mark.asyncio
async def test_fault_backs_off_instead_of_hot_loop(component, client, monkeypatch):
    events = component("onvif_events")
    client._pull = AsyncMock(side_effect=events.OnvifFault(("NotAuthorized",), "denied"))
    client._soap = AsyncMock(side_effect=events.OnvifFault(("NotAuthorized",), "denied"))
    sleep = AsyncMock(side_effect=asyncio.CancelledError())
    monkeypatch.setattr(events.asyncio, "sleep", sleep)
    await client._poll_loop()
    sleep.assert_awaited_once_with(events.RESUBSCRIBE_DELAY_S)
    assert client._pull.await_count == 1
    assert client._sub_address is None


@pytest.mark.asyncio
async def test_stop_cancels_poll_unsubscribes_and_closes(component, client):
    events = component("onvif_events")
    client._task = asyncio.create_task(asyncio.sleep(100))
    client._soap = AsyncMock(return_value=ET.fromstring(f'<n:UnsubscribeResponse xmlns:n="{WSNT}"/>'))
    await client.async_stop()
    assert client._soap.call_args.args[1] == events._UNSUBSCRIBE_ACTION
    assert client._sub_address is None
    assert client._sub_expiry is None
    assert client._reference_parameters == ()
    assert not client.is_connected
    client._session.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_health_requires_recent_success(component, client, monkeypatch):
    events = component("onvif_events")
    client._task = asyncio.create_task(asyncio.sleep(100))
    try:
        monkeypatch.setattr(events.time, "monotonic", lambda: 1000)
        assert not client.is_connected
        client._last_success = 1000
        client._set_connected(True)
        assert client.is_connected
        client._last_success = 900
        assert not client.is_connected
    finally:
        client._task.cancel()
        await asyncio.gather(client._task, return_exceptions=True)
