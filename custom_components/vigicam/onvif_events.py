"""ONVIF pull-point event subscription for VIGI cameras.

Establishes a pull-point subscription at startup and polls for events in a
background task. Motion/person/vehicle/tamper events are dispatched as HA
signals so binary_sensor entities can update their state without waiting for
the 30-second coordinator cycle.

Auth note: VIGI cameras require WS-Security PasswordDigest where the digest
is SHA1(nonce + created + raw_password). Using SHA1(password) first — as some
libraries do — produces NotAuthorized on these cameras.

The camera returns a dedicated subscription address, often on a dynamic port.
Pull calls must go to that subscription address, not the main service URL.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Any
from xml.etree import ElementTree as ET

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .onvif_soap import (
    NS, OnvifError, OnvifFault, debug_endpoint, discover_services,
    envelope, post_soap, require_response, soap_trace_config,
)

_LOGGER = logging.getLogger(__name__)

ONVIF_SERVICE_URL = "http://{}:80/onvif/service"
PULL_TIMEOUT_S = 60         # maximum wait; the camera returns immediately on events
HTTP_TIMEOUT_MARGIN_S = 30  # allow camera processing and network delay after the wait
CONTROL_TIMEOUT_S = 10
SUBSCRIPTION_DURATION = "PT1H"
RENEW_MARGIN_S = 300        # renew 5 min before expiry
RESUBSCRIBE_DELAY_S = 15   # backoff between subscribe attempts
TRANSPORT_RETRIES = 1       # one quiet retry before reporting a sustained outage
TRANSPORT_RETRY_DELAY_S = 1
AUTO_CLEAR_S = 15           # seconds before a detected state auto-resets
# A failed long poll and its retry can both consume their full HTTP timeout.
# Include renewal and retry delays so health checks do not flap during recovery.
HEALTH_TIMEOUT_S = (
    (TRANSPORT_RETRIES + 1) * (PULL_TIMEOUT_S + HTTP_TIMEOUT_MARGIN_S + CONTROL_TIMEOUT_S)
    + TRANSPORT_RETRIES * TRANSPORT_RETRY_DELAY_S + 5
)

SIGNAL_VIGICAM_OPENAPI_CONNECTION = "vigicam_openapi_connection_{}"
SIGNAL_VIGICAM_CONNECTION = "vigicam_connection_{}"
SIGNAL_VIGICAM_EVENT = "vigicam_event_{}"  # format with entry_id

_CREATE_ACTION = "http://www.onvif.org/ver10/events/wsdl/EventPortType/CreatePullPointSubscriptionRequest"
_PULL_ACTION = "http://www.onvif.org/ver10/events/wsdl/PullPointSubscription/PullMessagesRequest"
_RENEW_ACTION = "http://docs.oasis-open.org/wsn/bw-2/SubscriptionManager/RenewRequest"
_UNSUBSCRIBE_ACTION = "http://docs.oasis-open.org/wsn/bw-2/SubscriptionManager/UnsubscribeRequest"
_SYNC_ACTION = "http://www.onvif.org/ver10/events/wsdl/PullPointSubscription/SetSynchronizationPointRequest"

# Maps substrings found in ONVIF topic strings → event type name used by binary sensors.
# Verified topic names from GetEventProperties on VIGI C540V + InSight S245:
#   tns1:RuleEngine/tns1:CellMotionDetector/tns1:Motion      → IsMotion
#   tns1:RuleEngine/tns1:TamperDetector/tns1:Tamper          → IsTamper
#   tns1:RuleEngine/tns1:IntrusionDetector/tns1:Intrusion    → IsIntrusion
#   tns1:RuleEngine/tns1:LineCrossDetector/tns1:LineCross    → IsLineCross
#   tns1:RuleEngine/tns1:PeopleDetector/tns1:People          → IsPeople
#   tns1:RuleEngine/tns1:TPSmartEventDetector/tns1:TPSmartEvent → IsTPSmartEvent
# TPSmartEvent is a catch-all for vehicle, sound, loitering, abandoned object, scene change.
# More specific entries must come before broader ones (first match wins).
TOPIC_KEYWORD_MAP: dict[str, str] = {
    "TPSmartEvent": "smart_event",
    "CellMotion":   "motion",
    "LineCross":    "line_cross",
    "Intrusion":    "intrusion",
    "People":       "person",
    "Tamper":       "tamper",
    "Motion":       "motion",  # fallback for non-CellMotion motion topics
}


class VIGIOnvifEvents:
    """Manages an ONVIF pull-point subscription for a single VIGI camera."""

    def __init__(
        self,
        hass: HomeAssistant,
        ip: str,
        username: str,
        password: str,
        entry_id: str,
        onvif_port: int = 80,
    ) -> None:
        self._hass = hass
        self._ip = ip
        self._username = username
        self._password = password
        self._entry_id = entry_id
        self._onvif_port = onvif_port
        self._service_url: str | None = None
        self._sub_address: str | None = None
        self._sub_expiry: datetime | None = None
        self._reference_parameters: tuple[ET.Element, ...] = ()
        self._expiry_deadline: float | None = None
        self._renew_at: float | None = None
        self._last_success: float | None = None
        self._connected = False
        self._task: asyncio.Task | None = None
        self._stop_task: asyncio.Task | None = None
        self._session: aiohttp.ClientSession | None = None
        self._subscription_number = 0
        self._subscription_started: float | None = None
        self._pull_attempts = 0
        self._pull_successes = 0

    @property
    def is_connected(self) -> bool:
        """Remain healthy through one bounded transport retry on the same subscription."""
        return (
            self._connected
            and self._last_success is not None
            and time.monotonic() - self._last_success < HEALTH_TIMEOUT_S
            and self._sub_address is not None
            and self._task is not None
            and not self._task.done()
        )

    async def async_start(self) -> None:
        """Start the polling loop, which subscribes and keeps re-subscribing.

        The task is always created, even if the first subscribe fails. Previously a camera
        that was rebooting when HA started left events dead until the integration was
        reloaded by hand; the loop now simply retries.
        """
        if self._stop_task is not None or (self._task and not self._task.done()):
            return
        _LOGGER.debug(
            "ONVIF client starting camera=%s diagnostics=3 pull_timeout=%ss http_timeout=%ss "
            "requested_lease=%s aiohttp=%s http_reuse=enabled transport_retries=%s health_timeout=%ss",
            self._ip, PULL_TIMEOUT_S, PULL_TIMEOUT_S + HTTP_TIMEOUT_MARGIN_S,
            SUBSCRIPTION_DURATION, aiohttp.__version__, TRANSPORT_RETRIES, HEALTH_TIMEOUT_S,
        )
        self._session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(),
            trace_configs=[soap_trace_config()],
        )
        self._task = self._hass.async_create_background_task(
            self._poll_loop(),
            f"vigicam_onvif_{self._entry_id}",
        )

    async def async_stop(self) -> None:
        """Share a shielded cleanup task across shutdown, unload and cancellation."""
        if self._stop_task is None:
            self._stop_task = asyncio.create_task(self._do_stop())
        await asyncio.shield(self._stop_task)

    async def _do_stop(self) -> None:
        try:
            if self._task is not None:
                if not self._task.done():
                    self._task.cancel()
                # A poll's own teardown can raise while it is being cancelled.
                # Still release its subscription and session.
                await asyncio.gather(self._task, return_exceptions=True)
            await self._unsubscribe()
        finally:
            if self._session and not self._session.closed:
                await self._session.close()
            self._task = None
            self._set_connected(False)

    # ── SOAP ─────────────────────────────────────────────────────────────────

    def _envelope(self, url: str, action: str, body: str) -> str:
        parameters = self._reference_parameters if url == self._sub_address else ()
        return envelope(url, action, body, self._username, self._password, parameters)

    async def _soap(self, url: str, action: str, body: str, timeout: int = 15) -> ET.Element:
        operation = action.rsplit("/", 1)[-1]
        self._log_subscription("request", operation)
        try:
            return await post_soap(
                self._session, url, action, self._envelope(url, action, body), timeout
            )
        except (Exception, asyncio.CancelledError) as exc:
            self._log_subscription("request_failed", f"{operation}:{type(exc).__name__}")
            raise

    def _log_subscription(self, transition: str, operation: str = "-") -> None:
        if not _LOGGER.isEnabledFor(logging.DEBUG):
            return
        now = time.monotonic()
        age = now - self._subscription_started if self._subscription_started is not None else None
        last_ok = now - self._last_success if self._last_success is not None else None
        remaining = self._expiry_deadline - now if self._expiry_deadline is not None else None
        _LOGGER.debug(
            "ONVIF subscription camera=%s id=%s transition=%s operation=%s endpoint=%s "
            "age_s=%s pull_attempts=%s pull_successes=%s since_last_success_s=%s lease_remaining_s=%s",
            self._ip, self._subscription_number, transition, operation,
            debug_endpoint(self._sub_address) if self._sub_address else "-",
            round(age, 3) if age is not None else None, self._pull_attempts, self._pull_successes,
            round(last_ok, 3) if last_ok is not None else None,
            round(remaining, 3) if remaining is not None else None,
        )

    # ── Subscription ─────────────────────────────────────────────────────────

    async def _subscribe(self) -> bool:
        try:
            if self._service_url is None:
                services = await discover_services(
                    self._session, (ONVIF_SERVICE_URL.format(self._ip) if self._onvif_port == 80 else
                                    f"http://{self._ip}:{self._onvif_port}/onvif/service"), self._username, self._password,
                )
                self._service_url = services.get("Events")
                if not self._service_url:
                    raise OnvifError("Camera does not advertise an ONVIF event service")
            url = self._service_url
            resp = await self._soap(
                url, _CREATE_ACTION,
                "<tev:CreatePullPointSubscription>"
                f"<tev:InitialTerminationTime>{SUBSCRIPTION_DURATION}</tev:InitialTerminationTime>"
                "</tev:CreatePullPointSubscription>",
                timeout=CONTROL_TIMEOUT_S,
            )
            require_response(resp, "tev:CreatePullPointSubscriptionResponse")
            reference = resp.find("tev:SubscriptionReference", NS)
            if reference is None:
                raise OnvifError("Missing subscription endpoint reference")
            address = None
            parameters = None
            for prefix in ("wsa5", "wsa"):
                address = reference.find(f"{prefix}:Address", NS)
                if address is not None:
                    parameters = reference.find(f"{prefix}:ReferenceParameters", NS)
                    break
            if address is None or not (address.text or "").strip():
                raise OnvifError("Missing subscription address")
            self._sub_address = address.text.strip()
            self._subscription_number += 1
            self._subscription_started = time.monotonic()
            self._pull_attempts = 0
            self._pull_successes = 0
            self._reference_parameters = tuple(parameters) if parameters is not None else ()
            self._update_expiry(resp, "wsnt", renewed=True)
            await self._synchronize()
            self._log_subscription("created")
            return True
        except Exception as exc:
            _LOGGER.warning("ONVIF subscribe failed for %s: %s", self._ip, exc)
            await self._unsubscribe()
            return False

    def _update_expiry(self, response: ET.Element, prefix: str, *, renewed: bool = False) -> None:
        """Translate the camera's remaining lease into a monotonic deadline."""
        try:
            current = datetime.fromisoformat(response.findtext(f"{prefix}:CurrentTime", namespaces=NS).replace("Z", "+00:00"))
            expiry = datetime.fromisoformat(response.findtext(f"{prefix}:TerminationTime", namespaces=NS).replace("Z", "+00:00"))
            if current.tzinfo is None or expiry.tzinfo is None:
                raise ValueError("timestamps must include a timezone")
            lifetime = (expiry - current).total_seconds()
            if lifetime <= 0:
                raise ValueError("subscription has expired")
        except (AttributeError, ValueError) as exc:
            raise OnvifError("Missing or invalid subscription times") from exc
        now = time.monotonic()
        deadline = now + lifetime
        if renewed or expiry != self._sub_expiry or self._expiry_deadline is None:
            self._expiry_deadline = deadline
            # Short leases must not cause a Renew on every poll.
            self._renew_at = deadline - min(RENEW_MARGIN_S, lifetime / 2)
        else:
            # Repeated responses must not continually postpone a scheduled renewal.
            self._expiry_deadline = min(self._expiry_deadline, deadline)
        self._sub_expiry = expiry
        _LOGGER.debug(
            "ONVIF lease camera=%s id=%s response=%s camera_current=%s termination=%s "
            "reported_remaining_s=%.3f renew_in_s=%.3f",
            self._ip, self._subscription_number, response.tag.rsplit("}", 1)[-1],
            current.isoformat(), expiry.isoformat(), lifetime, self._renew_at - now,
        )

    async def _renew(self) -> None:
        resp = await self._soap(
            self._sub_address, _RENEW_ACTION,
            "<wsnt:Renew>"
            f"<wsnt:TerminationTime>{SUBSCRIPTION_DURATION}</wsnt:TerminationTime>"
            "</wsnt:Renew>", timeout=CONTROL_TIMEOUT_S,
        )
        require_response(resp, "wsnt:RenewResponse")
        self._update_expiry(resp, "wsnt", renewed=True)
        _LOGGER.debug("ONVIF subscription renewed for %s, expires %s", self._ip, self._sub_expiry)

    async def _synchronize(self) -> None:
        """Request current property states when a subscription starts."""
        try:
            response = await self._soap(
                self._sub_address, _SYNC_ACTION, "<tev:SetSynchronizationPoint/>", timeout=CONTROL_TIMEOUT_S,
            )
            require_response(response, "tev:SetSynchronizationPointResponse")
        except OnvifFault as exc:
            if not {"ActionNotSupported", "OptionalActionNotImplemented"}.intersection(exc.codes):
                raise
            _LOGGER.debug("ONVIF synchronization unsupported by %s: %s", self._ip, exc)

    def _set_connected(self, connected: bool) -> None:
        if self._connected == connected:
            return
        self._connected = connected
        self._log_subscription("connected" if connected else "disconnected")
        async_dispatcher_send(
            self._hass, SIGNAL_VIGICAM_CONNECTION.format(self._entry_id), connected,
        )

    async def _unsubscribe(self) -> None:
        """Release the remote pull point before discarding its local reference."""
        try:
            if self._sub_address and self._session and not self._session.closed:
                response = await self._soap(
                    self._sub_address, _UNSUBSCRIBE_ACTION, "<wsnt:Unsubscribe/>", timeout=5,
                )
                require_response(response, "wsnt:UnsubscribeResponse")
                self._log_subscription("unsubscribed")
        except Exception as exc:
            _LOGGER.debug("ONVIF unsubscribe failed for %s: %s", self._ip, exc)
        finally:
            self._log_subscription("released")
            self._sub_address = None
            self._sub_expiry = None
            self._expiry_deadline = None
            self._renew_at = None
            self._reference_parameters = ()
            self._last_success = None
            self._subscription_started = None
            self._set_connected(False)

    # ── Polling ───────────────────────────────────────────────────────────────

    async def _pull(self) -> list[dict[str, Any]]:
        # Short leases need a chance to renew before a full long poll completes.
        # The loop renews first when due; events can still return at any time.
        pull_timeout = PULL_TIMEOUT_S
        if self._renew_at is not None:
            pull_timeout = min(pull_timeout, max(1, int(self._renew_at - time.monotonic())))
        self._pull_attempts += 1
        resp = await self._soap(
            self._sub_address, _PULL_ACTION,
            "<tev:PullMessages>"
            f"<tev:Timeout>PT{pull_timeout}S</tev:Timeout>"
            "<tev:MessageLimit>100</tev:MessageLimit>"
            "</tev:PullMessages>",
            timeout=pull_timeout + HTTP_TIMEOUT_MARGIN_S,
        )
        require_response(resp, "tev:PullMessagesResponse")
        self._update_expiry(resp, "tev")
        events = []
        for notification in resp.findall("wsnt:NotificationMessage", NS):
            topic_node = notification.find("wsnt:Topic", NS)
            message = notification.find("wsnt:Message/tt:Message", NS)
            if topic_node is None or message is None:
                continue
            topic = "".join(topic_node.itertext()).strip()
            if not topic:
                continue
            sections = {}
            for section in ("Source", "Key", "Data"):
                sections[section.lower()] = {
                    item.attrib["Name"]: item.attrib["Value"]
                    for item in message.findall(f"tt:{section}/tt:SimpleItem", NS)
                    if "Name" in item.attrib and "Value" in item.attrib
                }
            events.append({
                "topic": topic,
                "operation": message.get("PropertyOperation"),
                **sections,
            })
        self._pull_successes += 1
        _LOGGER.debug(
            "ONVIF poll result camera=%s id=%s attempt=%s successes=%s notifications=%s parsed_events=%s",
            self._ip, self._subscription_number, self._pull_attempts, self._pull_successes,
            len(resp.findall("wsnt:NotificationMessage", NS)), len(events),
        )
        return events

    async def _poll_loop(self) -> None:
        transport_failures = 0
        try:
            while True:
                try:
                    if not self._sub_address:
                        if not await self._subscribe():
                            await asyncio.sleep(RESUBSCRIBE_DELAY_S)
                            continue
                    if self._renew_at is not None and time.monotonic() >= self._renew_at:
                        await self._renew()
                    events = await self._pull()
                    self._last_success = time.monotonic()
                    self._set_connected(True)
                    if transport_failures:
                        self._log_subscription("transport_recovered")
                    transport_failures = 0
                    for event in events:
                        _LOGGER.debug("ONVIF event %s: %s", self._ip, event)
                        self._dispatch(event)
                except (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, TimeoutError) as exc:
                    transport_failures += 1
                    # A closed HTTP connection does not invalidate its ONVIF subscription.
                    # aiohttp discards the broken socket; the next POST opens a new one.
                    if (transport_failures <= TRANSPORT_RETRIES and self._sub_address
                            and self._expiry_deadline is not None
                            and time.monotonic() < self._expiry_deadline):
                        _LOGGER.debug(
                            "ONVIF transport error for %s (%s); retrying existing subscription (%s/%s)",
                            self._ip, type(exc).__name__, transport_failures, TRANSPORT_RETRIES,
                        )
                        await asyncio.sleep(TRANSPORT_RETRY_DELAY_S)
                        continue
                    self._set_connected(False)
                    _LOGGER.warning("ONVIF transport failed for %s after %s consecutive failures: %s",
                                    self._ip, transport_failures, type(exc).__name__)
                    await self._unsubscribe()
                    transport_failures = 0
                    await asyncio.sleep(RESUBSCRIBE_DELAY_S)
                except Exception as exc:
                    self._set_connected(False)
                    _LOGGER.warning("ONVIF poll failed for %s: %s: %s", self._ip, type(exc).__name__, exc)
                    await self._unsubscribe()
                    transport_failures = 0
                    await asyncio.sleep(RESUBSCRIBE_DELAY_S)
        except asyncio.CancelledError:
            return
        finally:
            self._set_connected(False)

    def _dispatch(self, event: dict[str, Any]) -> None:
        topic = event["topic"]
        data = event["data"]

        event_type = None
        for keyword, etype in TOPIC_KEYWORD_MAP.items():
            if keyword.lower() in topic.lower():
                event_type = etype
                break

        if event_type is None:
            _LOGGER.debug("Unmapped ONVIF topic (add to TOPIC_KEYWORD_MAP if needed): %s", topic)
            return

        operation = event.get("operation")
        if operation not in (None, "Initialized", "Changed", "Deleted"):
            _LOGGER.debug("Ignoring unsupported property operation %s", operation)
            return
        active = None
        if operation == "Deleted":
            active = False
        else:
            has_state_field = False
            for key, value in data.items():
                if key.startswith("Is") or key in ("State", "LogicalState", "Value"):
                    has_state_field = True
                    if value.strip().lower() in ("true", "1"):
                        active = True
                    elif value.strip().lower() in ("false", "0"):
                        active = False
                    if active is not None:
                        break
            if active is None:
                if operation is not None or has_state_field:
                    # A missing/unknown property value is not an active detection.
                    _LOGGER.debug("Ignoring property without a boolean state: %s", event)
                    return
                active = True  # A stateless notification is a pulse.

        source = event.get("source", {})
        key_items = event.get("key", {})
        area = source.get("Rule") or source.get("RuleName") or source.get("RuleRegionID")
        # Prefix spelling is not part of a topic's identity. Source and Key together
        # identify independent properties (zones, video sources, tracked objects).
        topic_path = "/".join(part.split(":")[-1] for part in topic.split("/"))
        source_id = (topic_path, tuple(sorted(source.items())), tuple(sorted(key_items.items())))
        async_dispatcher_send(
            self._hass,
            SIGNAL_VIGICAM_EVENT.format(self._entry_id),
            {"type": event_type, "active": active, "area": area,
             "source_id": source_id, "producer": "onvif",
             "is_property": operation is not None, "operation": operation},
        )
