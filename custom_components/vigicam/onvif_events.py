"""ONVIF pull-point event subscription for VIGI cameras.

Establishes a pull-point subscription at startup and polls for events in a
background task. Motion/person/vehicle/tamper events are dispatched as HA
signals so binary_sensor entities can update their state without waiting for
the 30-second coordinator cycle.

Auth note: VIGI cameras require WS-Security PasswordDigest where the digest
is SHA1(nonce + created + raw_password). Using SHA1(password) first — as some
libraries do — produces NotAuthorized on these cameras.

Subscription address is returned by the camera on port 1024, not port 80.
Pull calls must go to that subscription address, not the main service URL.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any
from xml.etree import ElementTree as ET

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .onvif_soap import NS, OnvifError, envelope, post_soap, require_response

_LOGGER = logging.getLogger(__name__)

ONVIF_SERVICE_URL = "http://{}:80/onvif/service"
PULL_TIMEOUT_S = 8          # camera holds connection this long if no events
SUBSCRIPTION_DURATION = "PT1H"
RENEW_MARGIN_S = 300        # renew 5 min before expiry
RESUBSCRIBE_DELAY_S = 15   # backoff between subscribe attempts
AUTO_CLEAR_S = 15           # seconds before a detected state auto-resets

SIGNAL_VIGICAM_EVENT = "vigicam_event_{}"  # format with entry_id

_CREATE_ACTION = "http://www.onvif.org/ver10/events/wsdl/EventPortType/CreatePullPointSubscriptionRequest"
_PULL_ACTION = "http://www.onvif.org/ver10/events/wsdl/PullPointSubscription/PullMessagesRequest"
_RENEW_ACTION = "http://docs.oasis-open.org/wsn/bw-2/SubscriptionManager/RenewRequest"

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
    ) -> None:
        self._hass = hass
        self._ip = ip
        self._username = username
        self._password = password
        self._entry_id = entry_id
        self._sub_address: str | None = None
        self._sub_expiry: datetime | None = None
        self._reference_parameters: tuple[ET.Element, ...] = ()
        self._task: asyncio.Task | None = None
        self._session: aiohttp.ClientSession | None = None

    @property
    def is_connected(self) -> bool:
        """True when an active pull-point subscription exists."""
        return (
            self._sub_address is not None
            and self._task is not None
            and not self._task.done()
        )

    async def async_start(self) -> None:
        """Start the polling loop, which subscribes and keeps re-subscribing.

        The task is always created, even if the first subscribe fails. Previously a camera
        that was rebooting when HA started left events dead until the integration was
        reloaded by hand; the loop now simply retries.
        """
        self._session = aiohttp.ClientSession()
        if not await self._subscribe():
            _LOGGER.warning(
                "ONVIF subscribe failed for %s — retrying in the background; "
                "binary sensors will not update in real time until it succeeds",
                self._ip,
            )
        self._task = self._hass.async_create_background_task(
            self._poll_loop(),
            f"vigicam_onvif_{self._entry_id}",
        )

    async def async_stop(self) -> None:
        """Stop polling and release resources."""
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self._session and not self._session.closed:
            await self._session.close()

    # ── SOAP ─────────────────────────────────────────────────────────────────

    def _envelope(self, url: str, action: str, body: str) -> str:
        parameters = self._reference_parameters if url == self._sub_address else ()
        return envelope(url, action, body, self._username, self._password, parameters)

    async def _soap(self, url: str, action: str, body: str, timeout: int = 15) -> ET.Element:
        return await post_soap(
            self._session, url, action, self._envelope(url, action, body), timeout
        )

    # ── Subscription ─────────────────────────────────────────────────────────

    async def _subscribe(self) -> bool:
        try:
            url = ONVIF_SERVICE_URL.format(self._ip)
            resp = await self._soap(
                url, _CREATE_ACTION,
                "<tev:CreatePullPointSubscription>"
                f"<tev:InitialTerminationTime>{SUBSCRIPTION_DURATION}</tev:InitialTerminationTime>"
                "</tev:CreatePullPointSubscription>",
                timeout=10,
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
            self._reference_parameters = tuple(parameters) if parameters is not None else ()
            self._sub_expiry = None
            term = resp.findtext("wsnt:TerminationTime", namespaces=NS)
            if term:
                self._sub_expiry = datetime.fromisoformat(term.replace("Z", "+00:00"))
            _LOGGER.debug("ONVIF subscription: %s expires %s", self._sub_address, self._sub_expiry)
            return True
        except Exception as exc:
            _LOGGER.warning("ONVIF subscribe failed for %s: %s", self._ip, exc)
            return False

    async def _renew(self) -> None:
        if not self._sub_address:
            return
        try:
            resp = await self._soap(
                self._sub_address, _RENEW_ACTION,
                f"<wsnt:Renew>"
                f"<wsnt:TerminationTime>{SUBSCRIPTION_DURATION}</wsnt:TerminationTime>"
                f"</wsnt:Renew>",
                timeout=10,
            )
            require_response(resp, "wsnt:RenewResponse")
            _LOGGER.debug("ONVIF subscription renewed for %s", self._ip)
        except Exception as exc:
            _LOGGER.warning("ONVIF renew failed for %s: %s — will re-subscribe", self._ip, exc)
            self._sub_address = None

    # ── Polling ───────────────────────────────────────────────────────────────

    async def _pull(self) -> list[dict[str, Any]]:
        resp = await self._soap(
            self._sub_address, _PULL_ACTION,
            "<tev:PullMessages>"
            f"<tev:Timeout>PT{PULL_TIMEOUT_S}S</tev:Timeout>"
            "<tev:MessageLimit>100</tev:MessageLimit>"
            "</tev:PullMessages>",
            timeout=PULL_TIMEOUT_S + 5,
        )
        require_response(resp, "tev:PullMessagesResponse")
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
        return events

    async def _poll_loop(self) -> None:
        while True:
            try:
                # Without a subscription there is nothing to pull from: _pull() would post
                # to a None address and raise on every pass. Re-subscribe first instead.
                if not self._sub_address:
                    if self._session is None or self._session.closed:
                        self._session = aiohttp.ClientSession()
                    if not await self._subscribe():
                        await asyncio.sleep(RESUBSCRIBE_DELAY_S)
                        continue

                if (
                    self._sub_expiry
                    and (self._sub_expiry - datetime.now(timezone.utc)).total_seconds()
                    < RENEW_MARGIN_S
                ):
                    await self._renew()
                    if not self._sub_address and not await self._subscribe():
                        await asyncio.sleep(RESUBSCRIBE_DELAY_S)
                        continue

                events = await self._pull()
                for event in events:
                    _LOGGER.debug(
                        "ONVIF event %s: topic=%s data=%s",
                        self._ip, event["topic"], event["data"],
                    )
                    self._dispatch(event)

            except asyncio.CancelledError:
                return
            except Exception as exc:
                _LOGGER.warning(
                    "ONVIF poll error for %s: %s — re-subscribing in %s s",
                    self._ip, exc, RESUBSCRIBE_DELAY_S,
                )
                # Drop the subscription and let the top of the loop rebuild it, so a
                # failed re-subscribe backs off instead of falling straight into _pull().
                self._sub_address = None
                await asyncio.sleep(RESUBSCRIBE_DELAY_S)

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

        # VIGI cameras use Is* boolean fields (IsMotion, IsTamper, IsPeople, etc.)
        # Scan for the first Is* or Value field to determine active state.
        active = True  # default to active if no recognisable field present
        for key, val in data.items():
            if key.startswith("Is") or key == "Value":
                active = str(val).lower() in ("true", "1", "yes")
                break

        # The ONVIF Source block identifies which detection zone fired.
        # TP-Link cameras put this in a "Rule" SimpleItem (e.g. "Area1", "Line1").
        source = event.get("source", {})
        area: str | None = source.get("Rule") or source.get("RuleName") or source.get("RuleRegionID")

        async_dispatcher_send(
            self._hass,
            SIGNAL_VIGICAM_EVENT.format(self._entry_id),
            {"type": event_type, "active": active, "area": area},
        )
