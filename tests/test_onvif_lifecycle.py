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
    client._synchronize.assert_not_awaited()
    sleep.assert_awaited_once_with(events.TRANSPORT_RETRY_DELAY_S)


@pytest.mark.asyncio
async def test_repeated_disconnects_release_and_back_off(component, client, monkeypatch):
    events = component("onvif_events")
    client._connected = True
    transitions = []
    monkeypatch.setattr(events, "async_dispatcher_send", lambda hass, signal, value: transitions.append(value))

    async def fail():
        assert client._connected  # Keep state through the quiet retry, until it too fails.
        raise aiohttp.ServerDisconnectedError()

    client._pull = AsyncMock(side_effect=fail)
    client._soap = AsyncMock(return_value=ET.fromstring(f'<n:UnsubscribeResponse xmlns:n="{WSNT}"/>'))

    async def sleep(delay):
        if delay == events.RESUBSCRIBE_DELAY_S:
            raise asyncio.CancelledError()

    monkeypatch.setattr(events.asyncio, "sleep", sleep)
    await client._poll_loop()
    assert client._pull.await_count == events.TRANSPORT_RETRIES + 1
    assert client._soap.call_args.args[1] == events._UNSUBSCRIBE_ACTION
    assert client._sub_address is None
    assert transitions == [False]
    client._synchronize.assert_not_awaited()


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
async def test_cancelled_stop_waiter_does_not_interrupt_shared_cleanup(client):
    entered, release = asyncio.Event(), asyncio.Event()
    async def unsubscribe():
        entered.set()
        await release.wait()
    client._unsubscribe = AsyncMock(side_effect=unsubscribe)
    first = asyncio.create_task(client.async_stop())
    await entered.wait()
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    second = asyncio.create_task(client.async_stop())
    await asyncio.sleep(0)
    client._session.close.assert_not_awaited()
    release.set()
    await second
    client._unsubscribe.assert_awaited_once()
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
        # Even a full failed HTTP wait plus the next long poll is not an outage.
        client._last_success = 1000 - (events.PULL_TIMEOUT_S + events.HTTP_TIMEOUT_MARGIN_S
                                      + events.TRANSPORT_RETRY_DELAY_S + events.PULL_TIMEOUT_S)
        assert client.is_connected
        client._last_success = 1000 - events.HEALTH_TIMEOUT_S
        assert not client.is_connected
    finally:
        client._task.cancel()
        await asyncio.gather(client._task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("renew_in,expected_wait", [(300, 60), (25, 25)])
async def test_long_poll_wait_and_http_timeout_allow_renewal(component, client, monkeypatch, renew_in, expected_wait):
    events = component("onvif_events")
    monkeypatch.setattr(events.time, "monotonic", lambda: 1000)
    client._renew_at = 1000 + renew_in
    client._soap = AsyncMock(return_value=timed_response("PullMessagesResponse"))
    await client._pull()
    request = ET.fromstring(client._soap.call_args.args[2].replace(
        "<tev:PullMessages>", f'<tev:PullMessages xmlns:tev="{EVENTS}">'))
    assert request.findtext(f"{{{EVENTS}}}Timeout") == f"PT{expected_wait}S"
    assert client._soap.call_args.kwargs["timeout"] == expected_wait + events.HTTP_TIMEOUT_MARGIN_S


@pytest.mark.asyncio
async def test_renewal_is_checked_before_retrying_a_failed_pull(component, client, monkeypatch):
    events = component("onvif_events")
    now = [1000]
    monkeypatch.setattr(events.time, "monotonic", lambda: now[0])
    client._renew_at = 1010
    client._expiry_deadline = 1200
    calls = []

    async def pull():
        calls.append("pull")
        if len(calls) == 1:
            now[0] = 1010
            raise aiohttp.ServerDisconnectedError()
        raise asyncio.CancelledError()

    async def renew():
        calls.append("renew")
        client._renew_at = 1100

    client._pull = pull
    client._renew = renew
    monkeypatch.setattr(events.asyncio, "sleep", AsyncMock())
    await client._poll_loop()
    assert calls == ["pull", "renew", "pull"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [aiohttp.ServerDisconnectedError(), aiohttp.ClientPayloadError(), TimeoutError()])
async def test_success_resets_quiet_retry_budget(component, client, monkeypatch, error):
    events = component("onvif_events")
    client._pull = AsyncMock(side_effect=[[], error, [], error, [], asyncio.CancelledError()])
    client._unsubscribe = AsyncMock()
    transitions = []
    monkeypatch.setattr(events, "async_dispatcher_send", lambda hass, signal, value: transitions.append(value))
    monkeypatch.setattr(events.asyncio, "sleep", AsyncMock())
    await client._poll_loop()
    assert transitions == [True, False]  # False is emitted only when the loop is stopped.
    client._unsubscribe.assert_not_awaited()
    client._synchronize.assert_not_awaited()


@pytest.mark.asyncio
async def test_expired_subscription_is_not_retried(component, client, monkeypatch):
    events = component("onvif_events")
    client._expiry_deadline = events.time.monotonic() - 1
    client._pull = AsyncMock(side_effect=aiohttp.ServerDisconnectedError())
    client._soap = AsyncMock(return_value=ET.fromstring(f'<n:UnsubscribeResponse xmlns:n="{WSNT}"/>'))
    sleep = AsyncMock(side_effect=asyncio.CancelledError())
    monkeypatch.setattr(events.asyncio, "sleep", sleep)
    await client._poll_loop()
    assert client._pull.await_count == 1
    assert client._sub_address is None
    sleep.assert_awaited_once_with(events.RESUBSCRIBE_DELAY_S)


@pytest.mark.asyncio
async def test_stop_during_quiet_retry_releases_subscription(component, client, monkeypatch):
    events = component("onvif_events")
    retrying = asyncio.Event()
    wait_forever = asyncio.Event()
    client._pull = AsyncMock(side_effect=aiohttp.ServerDisconnectedError())
    client._soap = AsyncMock(return_value=ET.fromstring(f'<n:UnsubscribeResponse xmlns:n="{WSNT}"/>'))

    async def sleep(delay):
        retrying.set()
        await wait_forever.wait()

    monkeypatch.setattr(events.asyncio, "sleep", sleep)
    client._task = asyncio.create_task(client._poll_loop())
    await asyncio.wait_for(retrying.wait(), 1)
    await client.async_stop()
    assert client._pull.await_count == 1
    assert client._sub_address is None
    client._session.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_poll_exception_during_cancellation_does_not_skip_cleanup(client):
    entered = asyncio.Event()
    async def broken_poll():
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            raise RuntimeError('poll teardown failed')
    client._task = asyncio.create_task(broken_poll())
    client._unsubscribe = AsyncMock()
    await entered.wait()
    await client.async_stop()
    client._unsubscribe.assert_awaited_once()
    client._session.close.assert_awaited_once()
