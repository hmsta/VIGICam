"""ONVIF PTZ client for VIGI cameras.

Provides ContinuousMove, Stop and GotoPreset via the ONVIF PTZ service
(same endpoint as events, http://{ip}:80/onvif/service).

Auth: same WS-Security PasswordDigest as onvif_events.py —
SHA1(nonce_bytes + created_utf8 + raw_password_utf8).

The PTZ service address and a PTZ-capable media profile are discovered on demand.
"""
from __future__ import annotations

import asyncio
import logging

from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import aiohttp

from .onvif_soap import NS, OnvifError, discover_services, envelope, post_soap, require_response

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


class VIGIOnvifPtz:
    """On-demand ONVIF PTZ client — no background task, session reused per instance."""

    def __init__(self, ip: str, username: str, password: str) -> None:
        # A jog's auto-stop timer lives here, not in the caller: two buttons pressed in
        # quick succession used to have the first press's stop cancel the second move.
        self._stop_task: asyncio.Task | None = None
        self._ip = ip
        self._username = username
        self._password = password
        self._url = f"http://{ip}:80/onvif/service"
        self._session: aiohttp.ClientSession | None = None
        self._profile_token: str | None = None
        self._profile_lock = asyncio.Lock()

    async def _ensure_profile(self) -> None:
        async with self._profile_lock:
            if self._profile_token is not None:
                return
            services = await discover_services(
                self._get_session(), f"http://{self._ip}:80/onvif/service", self._username, self._password,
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
                    self._url = services["PTZ"]
                    return
            raise OnvifError("Camera has no ONVIF media profile with a PTZ configuration")

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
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

    async def continuous_move(self, pan: float, tilt: float, zoom: float) -> None:
        await self._ensure_profile()
        await self._soap("ContinuousMove",
            f'<tptz:ContinuousMove>'
            f'<tptz:ProfileToken>{escape(self._profile_token)}</tptz:ProfileToken>'
            f'<tptz:Velocity>'
            f'<tt:PanTilt x="{pan:.4f}" y="{tilt:.4f}"/>'
            f'<tt:Zoom x="{zoom:.4f}"/>'
            f'</tptz:Velocity>'
            f'</tptz:ContinuousMove>')

    async def jog(self, pan: float, tilt: float, zoom: float, duration: float) -> None:
        """Move for *duration* seconds, then stop — superseding any jog already running."""
        if self._stop_task and not self._stop_task.done():
            self._stop_task.cancel()
        await self.continuous_move(pan, tilt, zoom)

        async def _delayed_stop() -> None:
            try:
                await asyncio.sleep(duration)
                await self.stop()
            except asyncio.CancelledError:
                pass            # a newer jog took over; it owns the stop now

        self._stop_task = asyncio.create_task(_delayed_stop())

    async def stop(self) -> None:
        await self._ensure_profile()
        await self._soap("Stop",
            f'<tptz:Stop>'
            f'<tptz:ProfileToken>{escape(self._profile_token)}</tptz:ProfileToken>'
            f'<tptz:PanTilt>true</tptz:PanTilt>'
            f'<tptz:Zoom>true</tptz:Zoom>'
            f'</tptz:Stop>')

    async def goto_preset(self, token: str) -> None:
        await self._ensure_profile()
        await self._soap("GotoPreset",
            f'<tptz:GotoPreset>'
            f'<tptz:ProfileToken>{escape(self._profile_token)}</tptz:ProfileToken>'
            f'<tptz:PresetToken>{escape(token)}</tptz:PresetToken>'
            f'</tptz:GotoPreset>')
