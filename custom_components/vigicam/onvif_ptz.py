"""ONVIF PTZ client for VIGI cameras.

Provides ContinuousMove, Stop and GotoPreset via the advertised ONVIF PTZ service.

Auth: same WS-Security PasswordDigest as onvif_events.py —
SHA1(nonce_bytes + created_utf8 + raw_password_utf8).

The PTZ service address and a PTZ-capable media profile are discovered on demand.
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
import time

from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import aiohttp

from .onvif_soap import NS, OnvifError, discover_services, envelope, post_soap, require_response, soap_trace_config

_LOGGER = logging.getLogger(__name__)

_NS = "http://www.onvif.org/ver20/ptz/wsdl"
_ACTIONS = {
    "ContinuousMove": f"{_NS}/ContinuousMove",
    "Stop":           f"{_NS}/Stop",
    "GotoPreset":     f"{_NS}/GotoPreset",
}

# Move speed applied when direction buttons are pressed (0.0–1.0)
DEFAULT_SPEED = 0.3
# How long a direction button press moves the camera before auto-stopping
BUTTON_MOVE_S = 1.0
DEFAULT_MOVE_TIMEOUT_S = 30.0


class VIGIOnvifPtz:
    """On-demand ONVIF PTZ client — no background task, session reused per instance."""

    def __init__(self, ip: str, username: str, password: str, onvif_port: int = 80) -> None:
        # A jog's auto-stop timer lives here, not in the caller: two buttons pressed in
        # quick succession used to have the first press's stop cancel the second move.
        self._stop_task: asyncio.Task | None = None
        self._ip = ip
        self._username = username
        self._password = password
        self._service_url = f"http://{ip}:{onvif_port}/onvif/service"
        self._url = self._service_url
        self._session: aiohttp.ClientSession | None = None
        self._profile_token: str | None = None
        self._profile_lock = asyncio.Lock()
        self._command_lock = asyncio.Lock()
        self._config_token: str | None = None
        self._timeout_range: tuple[float, float] | None = None
        self._closed = False
        self._moving = False

    async def _ensure_profile(self) -> None:
        async with self._profile_lock:
            if self._profile_token is not None:
                return
            services = await discover_services(
                self._get_session(), self._service_url, self._username, self._password,
            )
            if not services.get("Media") or not services.get("PTZ"):
                raise OnvifError("Camera does not advertise ONVIF Media and PTZ services")
            url = services["Media"]
            action = f"{NS['trt']}/GetProfiles"
            response = await post_soap(
                self._get_session(), url, action,
                envelope(url, action, "<trt:GetProfiles/>", self._username, self._password), 10,
            )
            require_response(response, "trt:GetProfilesResponse")
            for profile in response.findall("trt:Profiles", NS):
                if profile.get("token") and profile.find("tt:PTZConfiguration", NS) is not None:
                    self._profile_token = profile.attrib["token"]
                    self._config_token = profile.find("tt:PTZConfiguration", NS).get("token")
                    self._url = services["PTZ"]
                    return
            raise OnvifError("Camera has no ONVIF media profile with a PTZ configuration")

    def _get_session(self) -> aiohttp.ClientSession:
        if self._closed:
            raise OnvifError("PTZ client is closed")
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(trace_configs=[soap_trace_config()])
        return self._session

    async def _cancel_stop_task(self) -> None:
        task, self._stop_task = self._stop_task, None
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def close(self) -> None:
        async with self._command_lock:
            if self._closed:
                return
            await self._cancel_stop_task()
            try:
                if self._moving:
                    await self._best_effort_stop()
            finally:
                self._closed = True
                if self._session and not self._session.closed:
                    await self._session.close()

    def _envelope(self, action: str, body: str) -> str:
        return envelope(self._url, action, body, self._username, self._password)

    async def _soap(self, action_key: str, body: str) -> ET.Element:
        action = _ACTIONS[action_key]
        response = await post_soap(
            self._get_session(), self._url, action, self._envelope(action, body), 10
        )
        return require_response(response, f"tptz:{action_key}Response")

    @staticmethod
    def _duration_seconds(value: str | None) -> float:
        match = re.fullmatch(r"P(?:(\d+(?:\.\d+)?)D)?T(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?", value or "")
        if not match or not any(match.groups()):
            raise OnvifError("Invalid PTZ timeout range")
        return sum(float(part or 0) * scale for part, scale in zip(match.groups(), (86400, 3600, 60, 1)))

    async def _device_timeout(self, duration: float) -> float:
        if self._timeout_range is None:
            if not self._config_token:
                raise OnvifError("PTZ profile has no configuration token")
            action = f"{_NS}/GetConfigurationOptions"
            body = ("<tptz:GetConfigurationOptions>"
                    f"<tptz:ConfigurationToken>{escape(self._config_token)}</tptz:ConfigurationToken>"
                    "</tptz:GetConfigurationOptions>")
            response = await post_soap(
                self._get_session(), self._url, action, self._envelope(action, body), 10,
            )
            require_response(response, "tptz:GetConfigurationOptionsResponse")
            limits = response.find("tptz:PTZConfigurationOptions/tt:PTZTimeout", NS)
            if limits is None:
                raise OnvifError("Camera does not advertise a continuous-move timeout range")
            low = self._duration_seconds(limits.findtext("tt:Min", namespaces=NS))
            high = self._duration_seconds(limits.findtext("tt:Max", namespaces=NS))
            if not (math.isfinite(low) and math.isfinite(high) and 0 <= low <= high and high > 0):
                raise OnvifError("Invalid PTZ timeout range")
            self._timeout_range = (low, high)
        low, high = self._timeout_range
        if duration > high:
            raise OnvifError(f"Camera supports movement durations up to {high:g} seconds")
        return max(low, duration)

    async def continuous_move(
        self, pan: float, tilt: float, zoom: float, timeout: float = DEFAULT_MOVE_TIMEOUT_S,
    ) -> None:
        """Move with both a camera-enforced deadline and a local Stop timer."""
        if not all(math.isfinite(value) and -1 <= value <= 1 for value in (pan, tilt, zoom)):
            raise ValueError("PTZ velocities must be between -1 and 1")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("PTZ duration must be positive and finite")
        async with self._command_lock:
            if self._closed:
                raise OnvifError("PTZ client is closed")
            await self._ensure_profile()
            device_timeout = await self._device_timeout(timeout)
            await self._cancel_stop_task()
            started = time.monotonic()
            self._moving = True  # The camera may execute the request even if its reply is lost.
            try:
                await self._soap("ContinuousMove",
                    '<tptz:ContinuousMove>'
                    f'<tptz:ProfileToken>{escape(self._profile_token)}</tptz:ProfileToken>'
                    '<tptz:Velocity>'
                    f'<tt:PanTilt x="{pan:.4f}" y="{tilt:.4f}"/>'
                    f'<tt:Zoom x="{zoom:.4f}"/>'
                    '</tptz:Velocity>'
                    f'<tptz:Timeout>PT{device_timeout:g}S</tptz:Timeout>'
                    '</tptz:ContinuousMove>')
            except (Exception, asyncio.CancelledError):
                await self._best_effort_stop()
                raise
            self._stop_task = asyncio.create_task(
                self._delayed_stop(max(0, timeout - (time.monotonic() - started)))
            )

    async def jog(self, pan: float, tilt: float, zoom: float, duration: float) -> None:
        await self.continuous_move(pan, tilt, zoom, timeout=duration)

    async def _delayed_stop(self, duration: float) -> None:
        try:
            await asyncio.sleep(duration)
            await self.stop()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            _LOGGER.warning("ONVIF PTZ delayed Stop failed for %s: %s", self._ip, exc)

    async def _send_stop(self) -> None:
        await self._soap("Stop",
            '<tptz:Stop>'
            f'<tptz:ProfileToken>{escape(self._profile_token)}</tptz:ProfileToken>'
            '<tptz:PanTilt>true</tptz:PanTilt>'
            '<tptz:Zoom>true</tptz:Zoom>'
            '</tptz:Stop>')
        self._moving = False

    async def _best_effort_stop(self) -> None:
        try:
            await self._send_stop()
        except Exception as exc:
            _LOGGER.warning("ONVIF PTZ Stop failed for %s: %s", self._ip, exc)

    async def stop(self) -> None:
        async with self._command_lock:
            if self._closed:
                raise OnvifError("PTZ client is closed")
            await self._ensure_profile()
            await self._cancel_stop_task()
            await self._send_stop()

    async def goto_preset(self, token: str) -> None:
        async with self._command_lock:
            if self._closed:
                raise OnvifError("PTZ client is closed")
            await self._ensure_profile()
            await self._cancel_stop_task()
            if self._moving:
                await self._send_stop()
            await self._soap("GotoPreset",
                '<tptz:GotoPreset>'
                f'<tptz:ProfileToken>{escape(self._profile_token)}</tptz:ProfileToken>'
                f'<tptz:PresetToken>{escape(token)}</tptz:PresetToken>'
                '</tptz:GotoPreset>')
