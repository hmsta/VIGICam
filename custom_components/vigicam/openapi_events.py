"""OpenAPI subscribeMsg event listener for VIGI cameras.

Maintains a persistent HTTP connection to port 20443 and parses the
multipart/mixed stream of named detection events. Dispatches HA signals
using the same SIGNAL_VIGICAM_EVENT format as ONVIF, so existing binary
sensor entities handle them without modification.

ONVIF handles: Motion, Person, Tamper, Intrusion, LineCrossing, SmartDetection.
subscribeMsg handles: Vehicle, AudioAnomaly, Loitering, SceneChange,
ObjectLeftTaken, AreaEntry, AreaExit — types that ONVIF bundles together as
the SmartDetection catch-all. Shared detection notifications are also used as
a fallback while ONVIF is unavailable.

Push Notifications controls which named events the camera sends. This integration
only reads those settings; it never enables notifications on the camera.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import TYPE_CHECKING

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .onvif_events import SIGNAL_VIGICAM_EVENT, SIGNAL_VIGICAM_OPENAPI_CONNECTION
from .openapi import VIGIOpenAPIAuthError, VIGIOpenAPIError

if TYPE_CHECKING:
    from .openapi import VIGIOpenAPI
    from .onvif_events import VIGIOnvifEvents

_LOGGER = logging.getLogger(__name__)

# Camera sends a heartbeat every 15s; allow 3× before declaring the stream dead.
_HEARTBEAT_TIMEOUT = 45

# Maps OpenAPI event_type strings → internal type strings used by binary sensors.
# Shared types prefer ONVIF properties over OpenAPI event pulses.
_EVENT_TYPE_MAP: dict[str, str] = {
    "VehicleDetection":      "vehicle",
    "AudioAnomalyDetection": "audio_anomaly",
    "LoiterDetection":       "loitering",
    "SceneChangeDetection":  "scene_change",
    "DropAndTakeDetection":  "object_left_taken",
    "AreaEntryDetection":    "area_entry",
    "AreaLeaveDetection":    "area_exit",
    # Received from subscribeMsg and used when ONVIF is unavailable.
    "MotionDetection":       "motion",
    "PeopleDetection":       "person",
    "TamperDetection":       "tamper",
    "CrossLineDetection":    "line_cross",
    "InvasionDetection":     "intrusion",
}

_SHARED_TYPES = {"motion", "person", "tamper", "line_cross", "intrusion"}

# Detection settings inspected read-only on first connection.
# Format: (getter_method, setter_method)
_MSG_PUSH_METHODS: tuple[tuple[str, str], ...] = (
    ("getVehicleDetectionSwitch",      "setVehicleDetectionSwitch"),
    ("getAudioAnomalyDetectionSwitch", "setAudioAnomalyDetectionSwitch"),
    ("getLoiterDetectionSwitch",       "setLoiterDetectionSwitch"),
    ("getSceneChangeDetectionSwitch",  "setSceneChangeDetectionSwitch"),
    ("getAreaEntryDetectionSwitch",    "setAreaEntryDetectionSwitch"),
    ("getAreaLeaveDetectionSwitch",    "setAreaLeaveDetectionSwitch"),
    ("getDropAndTakeDetectionSwitch",  "setDropAndTakeDetectionSwitch"),
)


class VIGIOpenAPIEventListener:
    """Persistent subscribeMsg connection for a single VIGI camera."""

    def __init__(
        self, hass: HomeAssistant, openapi: "VIGIOpenAPI", entry_id: str,
        onvif: "VIGIOnvifEvents | None" = None,
    ) -> None:
        self._hass = hass
        self._openapi = openapi
        self._entry_id = entry_id
        self._onvif = onvif
        self._seen_types: set[str] = set()
        self._connected = False
        self._task: asyncio.Task | None = None
        self._msg_push_initialised = False
        self._last_message: float | None = None

    @property
    def is_connected(self) -> bool:
        return (self._task is not None and not self._task.done()
                and self._last_message is not None
                and time.monotonic() - self._last_message < _HEARTBEAT_TIMEOUT)

    def provides(self, event_type: str) -> bool:
        """Shared fallback availability requires evidence that this camera emits it."""
        return event_type in self._seen_types or event_type in set(_EVENT_TYPE_MAP.values()) - _SHARED_TYPES

    def _set_connected(self, connected: bool) -> None:
        self._last_message = time.monotonic() if connected else None
        if connected == self._connected:
            return
        self._connected = connected
        async_dispatcher_send(self._hass, SIGNAL_VIGICAM_OPENAPI_CONNECTION.format(self._entry_id), connected)

    async def async_start(self) -> None:
        self._task = self._hass.async_create_background_task(
            self._run_loop(),
            f"vigicam_openapi_events_{self._entry_id}",
        )

    async def async_stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._set_connected(False)

    # ── Main loop ─────────────────────────────────────────────────────────────

    async def _run_loop(self) -> None:
        backoff = 5
        while True:
            try:
                if not self._msg_push_initialised:
                    await self._check_msg_push()
                    self._msg_push_initialised = True
                await self._connect_and_stream()
                backoff = 5
            except asyncio.CancelledError:
                self._set_connected(False)
                return
            except VIGIOpenAPIAuthError:
                self._set_connected(False)
                _LOGGER.warning("OpenAPI credentials rejected for %s; event retries stopped", self._openapi._ip)
                return
            except Exception as exc:
                if self._connected:
                    backoff = 5
                self._set_connected(False)
                _LOGGER.warning(
                    "OpenAPI event stream dropped for %s: %s — reconnecting in %ds",
                    self._openapi._ip, exc, backoff,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120)

    # ── msg_push initialisation ───────────────────────────────────────────────

    async def _check_msg_push(self) -> None:
        """Read notification settings without modifying the user's configuration."""
        for getter, _setter in _MSG_PUSH_METHODS:
            try:
                reply = await self._openapi.call(getter, raise_on_error=False)
                if self._openapi.err_code(reply) != 0:
                    continue
                result = reply.get("result", reply)
                if "enabled" not in result:
                    result = next((v for v in result.values()
                                   if isinstance(v, dict) and "enabled" in v), {})
                if result.get("enabled") == "on" and result.get("msg_push_enabled") == "off":
                    _LOGGER.info("OpenAPI: %s notifications are disabled on %s; camera settings unchanged",
                                 getter, self._openapi._ip)
            except VIGIOpenAPIAuthError:
                raise
            except Exception as exc:
                _LOGGER.debug("OpenAPI: could not read %s: %s", getter, exc)

    # ── Streaming connection ──────────────────────────────────────────────────

    async def _connect_and_stream(self) -> None:
        stok = await self._openapi._ensure_stok()
        url = f"{self._openapi._base}/stok={stok}"
        body = {"method": "subscribeMsg", "params": {"event_type": ["all"], "heartbeat": 15}}

        # Persistent connection — must NOT use force_close.
        conn = aiohttp.TCPConnector(ssl=self._openapi._ssl)
        timeout = aiohttp.ClientTimeout(total=None, connect=10, sock_read=None)

        async with aiohttp.ClientSession(connector=conn, timeout=timeout) as session:
            async with session.post(url, json=body) as resp:
                if resp.status != 200:
                    raise VIGIOpenAPIError(f"subscribeMsg returned HTTP {resp.status}")
                _LOGGER.debug("OpenAPI event stream connected for %s", self._openapi._ip)
                await self._read_stream(resp)

    async def _read_stream(self, resp: aiohttp.ClientResponse) -> None:
        while True:
            try:
                line = await asyncio.wait_for(
                    resp.content.readline(), timeout=_HEARTBEAT_TIMEOUT
                )
            except asyncio.TimeoutError:
                raise VIGIOpenAPIError("Heartbeat timeout — no data received in 45s")
            if not line:
                raise VIGIOpenAPIError("Stream closed by camera")

            line = line.strip()
            if not line:
                continue
            # Skip multipart boundary and header lines.
            if line.startswith(b"--") or line.lower().startswith(b"content-"):
                continue

            try:
                data = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                _LOGGER.debug(
                    "OpenAPI: unrecognised stream data from %s: %r",
                    self._openapi._ip, line[:120],
                )
                continue

            if "Heartbeat" in data or "event_type" in data:
                self._set_connected(True)

            if "Heartbeat" in data:
                _LOGGER.debug("OpenAPI heartbeat from %s", self._openapi._ip)
            elif "event_type" in data:
                _LOGGER.debug(
                    "OpenAPI raw event from %s: %s", self._openapi._ip, data
                )
                area: str | None = (
                    data.get("detection_area")
                    or data.get("area_name")
                    or data.get("rule_name")
                    or data.get("region_name")
                )
                self._dispatch(data["event_type"], area=area)

    # ── Dispatch ──────────────────────────────────────────────────────────────

    def _dispatch(self, event_type: str, area: str | None = None) -> None:
        mapped = _EVENT_TYPE_MAP.get(event_type)
        if mapped is None:
            if event_type not in _EVENT_TYPE_MAP:
                _LOGGER.debug(
                    "OpenAPI: unknown event type '%s' from %s — add to _EVENT_TYPE_MAP",
                    event_type, self._openapi._ip,
                )
            return
        self._seen_types.add(mapped)
        if mapped in _SHARED_TYPES and self._onvif is not None and self._onvif.is_connected:
            return
        _LOGGER.debug(
            "OpenAPI event: %s → %s on %s", event_type, mapped, self._openapi._ip
        )
        async_dispatcher_send(
            self._hass,
            SIGNAL_VIGICAM_EVENT.format(self._entry_id),
            {"type": mapped, "active": True, "area": area, "producer": "openapi",
             "source_id": (event_type, area), "is_property": False},
        )
