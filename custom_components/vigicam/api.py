"""VIGI/InSight local HTTPS API client.

Authentication protocol:
  1. POST / with get_encrypt_info → receive nonce + RSA public key
  2. Encrypt: base64(RSA_PKCS1v15(MD5("TPCQ75NF2Y:<pass>").upper() + ":" + nonce))
  3. POST / with login credentials → receive stok token
     NOTE: VIGI cameras return stok at the TOP LEVEL of the response,
     unlike Tapo cameras which nest it under result.stok. Both are handled.
  4. All subsequent calls: POST /stok=<token>/ds

Protocol discovered via local network probing; authentication flow based on
the pytapo library (github.com/JurajNyiri/pytapo, MIT licence).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import re
from urllib.parse import unquote
import ssl
import urllib.parse
from typing import Any

import aiohttp
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from .const import TAPO_PASSWORD_PREFIX, TIMEOUT


class VIGIAuthError(Exception):
    pass


class VIGIError(Exception):
    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class VIGIClientIdError(VIGIError):
    reason = "client_id_allocation_uncertain"


class VIGIClientRecoveryError(VIGIError):
    reason = "client_id_recovery_failed"


# Older firmware offers only static-RSA key exchange suites, which Python's default cipher
# list leaves out, so against such a camera the strict handshake ends in "sslv3 alert
# handshake failure" and the camera cannot be added at all. This swaps Python's list for
# OpenSSL's DEFAULT one (wider: it also allows CBC and SHA-1 suites) and names the two GCM
# suites the camera uses. Verification is off for these cameras either way.
_LEGACY_TLS_CIPHERS = "DEFAULT:AES256-GCM-SHA384:AES128-GCM-SHA256:@SECLEVEL=2"


def make_ssl_context(legacy_tls: bool = False) -> ssl.SSLContext:
    """TLS context for talking to a camera: no certificate verification.

    Cameras use a TP-Link internal CA, so verification is off. With *legacy_tls* the
    cipher list also gets the two static-RSA GCM suites (see _LEGACY_TLS_CIPHERS); the
    security level stays at 2. Seen on a VIGI C340, firmware 3.0.0 Build 231229. Only used
    for a camera that has already failed the strict handshake.

    SSLContext() is used directly to avoid the blocking load_default_certs() call that
    ssl.create_default_context() triggers (HA loop guard, Python 3.14+).
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    if legacy_tls:
        ctx.set_ciphers(_LEGACY_TLS_CIPHERS)
    return ctx


# OpenSSL reasons for "no cipher suite in common". Anything else (a reset or EOF while a
# camera is busy or rebooting) must not mark a normal camera as legacy for good.
_NO_SHARED_CIPHER = frozenset({
    "SSLV3_ALERT_HANDSHAKE_FAILURE",
    "NO_SHARED_CIPHER",
    "NO_CIPHERS_AVAILABLE",
})


def is_tls_handshake_error(exc: BaseException) -> bool:
    """True for a TLS failure that a certificate-verification switch cannot fix.

    A certificate error (untrusted or self-signed) is handled by turning verification
    off. What remains, a failed handshake itself (no cipher suite in common), is what the
    legacy TLS retry is for.
    """
    if not isinstance(exc, aiohttp.ClientSSLError) or isinstance(
        exc, aiohttp.ClientConnectorCertificateError
    ):
        return False
    reason = getattr(getattr(exc, "os_error", None), "reason", None)
    return reason in _NO_SHARED_CIPHER



def camera_unique_id(info: dict, fallback: str) -> str:
    """The value config entries are keyed on: the camera's MAC, or the address if none.

    Frozen. Every installed entry's unique_id is this exact output, so changing it (even
    just to strip dashes) would stop re-adding a camera from finding its existing entry and
    create duplicates. Identity comparison uses canonical_mac instead.
    """
    return (info.get("mac") or fallback).replace(":", "").lower()


_MAC_SHAPE = re.compile(r"[0-9a-f]{2}([-:]?)[0-9a-f]{2}(?:\1[0-9a-f]{2}){4}")


def canonical_mac(value: str | None) -> str | None:
    """12 lowercase hex digits if *value* is shaped like a MAC, else None.

    For comparison only — entries stay keyed by camera_unique_id(), which must never
    change. Accepts six hex pairs separated consistently by '-', ':' or nothing, in any
    case and URL-encoded, so a firmware change of MAC format can't lock cameras out.
    A shape test, not a digit count: 192.168.100.110 has twelve digits but is an address.
    """
    if not value:
        return None
    m = _MAC_SHAPE.fullmatch(unquote(value).strip().lower())
    return m.group(0).replace("-", "").replace(":", "") if m else None


class VIGIIdentityError(VIGIError):
    """The configured address now belongs to a different camera."""


# Poll reads, as result key -> (module, section). get_many sends them as one multi-module
# "get"; the camera answers every module in a single reply, an unsupported one as an empty
# object. Verified on a C540V and an InSight S245: identical data, one request instead of
# twelve. Tapo's "multipleRequest" is refused (-40105).
_POLL_READS: dict[str, tuple[str, str]] = {
    "device_info": ("device_info", "basic_info"),
    "motion": ("motion_detection", "motion_det"),
    "image_switch": ("image", "switch"),
    "image_common": ("image", "common"),
    "alarm": ("msg_alarm", "chn1_msg_alarm_info"),
    "led": ("led", "config"),
    "speaker": ("audio_config", "speaker"),
    "microphone": ("audio_config", "microphone"),
    "tamper": ("tamper_detection", "tamper_det"),
    "network": ("network", "wan"),
    "lens_mask": ("lens_mask", "lens_mask"),
    "target_track": ("target_track", "target_track_info"),
    "presets": ("preset", "preset"),
}


def _parse_storage(resp: dict) -> dict:
    """The first disk's info dict from a harddisk_manage reply."""
    hd = resp.get("harddisk_manage", {}).get("hd_info", [])
    # Some firmware returns a list, others a single dict
    if isinstance(hd, list):
        entry = hd[0] if hd else {}
    elif isinstance(hd, dict):
        entry = hd
    else:
        return {}
    # Camera wraps disk data one level deeper: {"hd_info_1": {actual data}}
    # Unwrap if the expected keys aren't at the top level
    if isinstance(entry, dict) and "status" not in entry and "disk_name" not in entry:
        entry = next(iter(entry.values()), {})
    return entry if isinstance(entry, dict) else {}


def _parse_presets(data: dict) -> list[dict]:
    """Parse parallel preset fields without treating scalar strings as arrays."""
    if not isinstance(data, dict):
        raise TypeError("Invalid preset section")
    ids, names = data.get("id", []), data.get("name", [])
    ids = [ids] if type(ids) in (str, int) else ids
    names = [names] if isinstance(names, str) else names
    if (not isinstance(ids, list) or not isinstance(names, list) or len(ids) != len(names)
            or any(type(value) not in (str, int) for value in ids)
            or any(not isinstance(value, str) for value in names)):
        raise TypeError("Invalid preset list")
    return [{"id": str(pid), "name": urllib.parse.unquote(name)} for pid, name in zip(ids, names)]


class VIGICamera:
    def __init__(
        self,
        ip: str,
        username: str,
        password: str,
        session: aiohttp.ClientSession | None = None,
        *, legacy_tls: bool = False,
    ) -> None:
        self._identity_valid = True
        self._legacy_tls = legacy_tls
        self._ip = ip
        self._username = username
        self._password = password
        self._stok: str | None = None
        self._auth_lock = asyncio.Lock()
        self._client_lock = asyncio.Lock()
        self._client_id: int | None = None
        self._client_id_error: VIGIError | None = None
        # Shared by SD catalogue/playback and existing event-image searches.
        self.sd_lock = asyncio.Lock()
        self._base_url = f"https://{ip}"
        # When HA provides a session (via async_get/create_clientsession) it
        # manages that session's lifecycle — we must not close it ourselves.
        self._ha_session = session
        self._own_session: aiohttp.ClientSession | None = None

    def check_identity(self, info: dict, expected: str | None) -> None:
        expected_mac, actual_mac = canonical_mac(expected), canonical_mac(info.get("mac"))
        if expected_mac and actual_mac:
            self._identity_valid = expected_mac == actual_mac
        if not self._identity_valid:
            raise VIGIIdentityError("A different camera is answering at the configured address")

    @property
    def legacy_tls(self):
        return self._legacy_tls

    def _get_session(self) -> aiohttp.ClientSession:
        if self._ha_session is not None and not self._ha_session.closed and not self._legacy_tls:
            return self._ha_session
        # Standalone use (probe scripts, config-flow test) — own no-verify session.
        # SSLContext() is used directly to avoid the blocking load_default_certs()
        # call that ssl.create_default_context() triggers (HA loop guard, Python 3.14+).
        if self._own_session is None or self._own_session.closed:
            ssl_ctx = make_ssl_context(self._legacy_tls)
            self._own_session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(ssl=ssl_ctx),
                timeout=aiohttp.ClientTimeout(total=TIMEOUT),
            )
        return self._own_session

    async def close(self) -> None:
        # Only close the session we created ourselves; HA manages its own sessions.
        if self._own_session and not self._own_session.closed:
            await self._own_session.close()

    async def _post(self, url: str, body: dict) -> dict:
        session = self._get_session()
        try:
            async with session.post(url, json=body, timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as resp:
                result = await resp.json(content_type=None)
                if not isinstance(result, dict):
                    raise ValueError("Camera reply must be an object")
                return result
        except (aiohttp.ClientSSLError, aiohttp.ClientConnectorCertificateError):
            raise  # Let SSL errors propagate as-is so config flow can retry without SSL
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise VIGIError(f"HTTP error communicating with {self._ip}: {exc}") from exc

    def _encrypt_password(self, nonce: str, key_b64: str) -> str:
        """RSA-encrypt the password+nonce. Synchronous but fast (<1ms)."""
        # The cameras send a bare SubjectPublicKeyInfo body (docs/PROTOCOL.md). Also accept
        # a PKCS#1 body, which pycryptodome tolerated under either header and
        # cryptography does not.
        pems = [key_b64] if "BEGIN" in key_b64 else [
            f"-----BEGIN {kind}-----\n{key_b64}\n-----END {kind}-----"
            for kind in ("PUBLIC KEY", "RSA PUBLIC KEY")
        ]
        for pem in pems:
            try:
                rsa_key = load_pem_public_key(pem.encode())
                break
            except ValueError:
                continue
        else:
            raise VIGIError(f"Unreadable login key from {self._ip}")
        pwd_hash = hashlib.md5(
            (TAPO_PASSWORD_PREFIX + self._password).encode()
        ).hexdigest().upper()
        payload = f"{pwd_hash}:{nonce}".encode()
        return base64.b64encode(rsa_key.encrypt(payload, padding.PKCS1v15())).decode()

    async def authenticate(self) -> None:
        """Fetch a fresh stok session token from the camera."""
        async with self._auth_lock:
            await self._authenticate()

    async def _ensure_authenticated(self, expired: str | None = None) -> None:
        async with self._auth_lock:
            if self._stok is None or self._stok == expired:
                await self._authenticate()

    async def _authenticate(self) -> None:
        enc = await self._post(
            self._base_url + "/",
            {"user_management": {"get_encrypt_info": None}, "method": "do"},
        )
        try:
            nonce = enc["data"]["nonce"]
            modern_key = bool(enc["data"].get("key_2"))
            key_b64 = urllib.parse.unquote(enc["data"]["key_2" if modern_key else "key"])
        except KeyError as exc:
            raise VIGIAuthError("Unexpected encrypt_info response") from exc

        encrypted = self._encrypt_password(nonce, key_b64)
        login = await self._post(
            self._base_url + "/",
            {
                "method": "do",
                "login": {
                    "username": self._username,
                    "password": urllib.parse.quote(encrypted, safe="") if modern_key else encrypted,
                    "passwdType": "md5",
                    "encrypt_type": "2",
                    **({"keyType": "1"} if modern_key else {}),
                },
            },
        )
        # VIGI: stok at top level; Tapo: stok under result
        stok = login.get("stok") or login.get("result", {}).get("stok")
        if not stok:
            raise VIGIAuthError(
                f"Login failed (error_code={login.get('error_code')})"
            )
        self._stok = stok

    @property
    def _ds_url(self) -> str:
        return f"{self._base_url}/stok={self._stok}/ds"

    async def _request(self, body: dict) -> dict:
        """POST to /stok=.../ds, re-authenticating once on session expiry."""
        if not self._identity_valid and body.get("method") != "get":
            raise VIGIIdentityError("Camera identity mismatch; command blocked")
        if not self._stok:
            await self._ensure_authenticated()

        if not self._identity_valid and body.get("method") != "get":
            raise VIGIIdentityError("Camera identity mismatch; command blocked")
        used_stok = self._stok
        resp = await self._post(self._ds_url, body)
        error_code = resp.get("error_code", 0)

        if error_code in (-40401, -40415):  # session expired / invalid token
            await self._ensure_authenticated(used_stok)
            if not self._identity_valid and body.get("method") != "get":
                raise VIGIIdentityError("Camera identity mismatch; command blocked")
            resp = await self._post(self._ds_url, body)
            error_code = resp.get("error_code", 0)

        if error_code not in (0, None):
            raise VIGIError(f"Camera API error {error_code}", code=error_code)
        return resp

    async def get_client_id(self) -> int:
        """Allocate lazily; uncertain allocation/recovery remains blocked."""
        if not self._identity_valid:
            raise VIGIIdentityError("Camera identity mismatch; playback blocked")
        async with self._client_lock:
            if self._client_id_error is not None:
                raise self._client_id_error
            if self._client_id is None:
                # An interrupted allocation may already have consumed a camera
                # slot. Latch uncertainty rather than allocate on the next poll.
                self._client_id_error = VIGIClientIdError("Client ID allocation outcome is unknown")
                self._client_id_state_changed()
                try:
                    response = await self.do("system", {"get_user_id": None})
                except (VIGIAuthError, VIGIIdentityError):
                    # Login/preflight refusal proves allocation never succeeded.
                    # Do not carry an uncertainty latch across reauthentication.
                    self._client_id_error = None
                    self._client_id_state_changed()
                    raise
                except VIGIError as exc:
                    if exc.code is not None:
                        self._client_id_error = exc
                        self._client_id_state_changed()
                    raise
                value = response.get("user_id", response.get("system", {}).get("user_id"))
                if isinstance(value, bool) or not isinstance(value, (str, int)):
                    raise VIGIError("Camera did not return a client ID")
                try:
                    client_id = int(value)
                except ValueError as exc:
                    raise VIGIError("Invalid camera client ID") from exc
                if client_id < 0:
                    raise VIGIError("Invalid camera client ID")
                self._client_id = client_id
                self._client_id_error = None
                self._client_id_state_changed()
            return self._client_id

    def _client_id_state_changed(self) -> None:
        """Persistence hook for the standalone lab's durable uncertainty journal."""

    async def sd_query(self, module: str, action: str, fields: dict, *, id_field: str) -> dict:
        """Retry a read-only SD search once after explicit EIDINVALID.

        Caller must hold sd_lock for this whole operation. Playback, reserved
        leases and uncertain cleanup retain that same lock, preventing renewal
        while any of those may still own a camera channel. Never apply this to
        media starts, writes, timeouts, busy errors or capacity errors.
        """
        if not self.sd_lock.locked():
            raise RuntimeError("SD query requires the camera SD lock")
        uid = await self.get_client_id()
        try:
            return await self.do(module, {action: {**fields, id_field: uid}})
        except VIGIError as exc:
            if exc.code != -71103:
                raise
        # The camera explicitly rejected this ID. This is not evidence of an
        # uncertain allocation: obtain one replacement under the same SD lock.
        self._client_id = None
        uid = await self.get_client_id()
        # Keep failed/cancelled retries latched even though an ID was allocated.
        # Subsequent polls and config reloads must not allocate replacements.
        self._client_id_error = VIGIClientRecoveryError("Client ID recovery did not complete successfully")
        self._client_id_state_changed()
        result = await self.do(module, {action: {**fields, id_field: uid}})
        self._client_id_error = None
        self._client_id_state_changed()
        return result

    # ── Low-level helpers ──────────────────────────────────────────────────────

    async def get(self, module: str, name: str | list[str]) -> dict:
        resp = await self._request({"method": "get", module: {"name": name}})
        return resp.get(module, resp)

    async def get_many(self, keys: list[str]) -> dict[str, Any]:
        """Read several _POLL_READS keys (and "storage") in one request.

        Returns only the keys the camera answered. Raises VIGIApiError if it refuses
        the combined request.
        """
        body: dict[str, Any] = {"method": "get"}
        sections: dict[str, list[str]] = {}
        for key in keys:
            if key == "storage":
                body["harddisk_manage"] = {"table": "hd_info"}
            else:
                module, section = _POLL_READS[key]
                sections.setdefault(module, []).append(section)
        for module, names in sections.items():
            body[module] = {"name": names[0] if len(names) == 1 else names}
        resp = await self._request(body)

        out: dict[str, Any] = {}
        for key in keys:
            try:
                if key == "storage":
                    # Answered only with hd_info present: a failed read must not look
                    # like a missing card (that drives the SD repair and reload).
                    hd = resp.get("harddisk_manage")
                    if isinstance(hd, dict) and isinstance(hd.get("hd_info"), (list, dict)):
                        out[key] = _parse_storage(resp)
                    continue
                module, section = _POLL_READS[key]
                data = (resp.get(module) or {}).get(section)
                if key == "presets":
                    # Without "id" an empty section is a failed read, not "no presets".
                    if isinstance(data, dict) and "id" in data:
                        out[key] = _parse_presets(data)
                elif isinstance(data, dict):
                    out[key] = data
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                continue  # an unexpected shape loses this key, not the whole poll
        return out


    async def set(self, module: str, fields: dict) -> None:
        await self._request({"method": "set", module: fields})

    async def do(self, module: str, action: dict) -> dict:
        return await self._request({"method": "do", module: action})

    # ── Device info ───────────────────────────────────────────────────────────

    async def get_device_info(self) -> dict:
        resp = await self.get("device_info", "basic_info")
        info = resp.get("basic_info", resp)
        if not isinstance(info, dict) or not any(key not in {"error_code", "errCode"} for key in info):
            raise VIGIError("Camera returned no usable device information")
        return info

    # ── Motion detection ──────────────────────────────────────────────────────

    async def get_motion_detection(self) -> dict:
        resp = await self.get("motion_detection", "motion_det")
        return resp.get("motion_det", resp)

    async def set_motion_detection(self, enabled: bool) -> None:
        await self.set(
            "motion_detection",
            {"motion_det": {"enabled": "on" if enabled else "off"}},
        )

    async def set_motion_sensitivity(self, value: int) -> None:
        await self.set(
            "motion_detection",
            {"motion_det": {"digital_sensitivity": value}},
        )

    async def set_person_detection(self, enabled: bool) -> None:
        await self.set(
            "motion_detection",
            {"motion_det": {"people_enabled": "on" if enabled else "off"}},
        )

    async def set_vehicle_detection(self, enabled: bool) -> None:
        await self.set(
            "motion_detection",
            {"motion_det": {"vehicle_enabled": "on" if enabled else "off"}},
        )

    async def check_ptz_support(self) -> bool:
        """Return True if the camera exposes PTZ, however many presets are saved.

        Preset count is not a capability test — a PTZ camera with none saved returns an
        empty list, which previously disabled the jog buttons, the PTZ services and the
        target-tracking switch on a perfectly capable camera.

        Fixed cameras instead reject the whole module with error -40106 ("method not
        supported"), and that is the real signal. Verified against a C540V (both modules
        answer) and an InSight S245 (both return -40106).
        """
        for module, name in (("preset", "preset"), ("target_track", "target_track_info")):
            try:
                await self.get(module, name)
                return True
            except VIGIError:
                continue        # this module is unsupported; try the other
            except Exception:   # noqa: BLE001
                return False    # unreachable — don't claim PTZ we could not verify
        return False

    # ── Night vision / spotlight ──────────────────────────────────────────────

    async def get_image_switch(self) -> dict:
        resp = await self.get("image", ["switch"])
        return resp.get("switch", resp)

    async def set_night_vision_mode(self, mode: str) -> None:
        """Older firmware: night_vision_mode is the writable setting."""
        await self.set("image", {"switch": {"night_vision_mode": mode}})

    async def set_pre_night_vision_mode(self, mode: str) -> None:
        """Newer firmware: pre_night_vision_mode is the writable setting.

        On C340/C350-class cameras `night_vision_mode` is a read-only status
        field and writing it is rejected; the preference lives here instead.
        """
        await self.set("image", {"switch": {"pre_night_vision_mode": mode}})

    async def set_spotlight_intensity(self, level: int) -> None:
        await self.set("image", {"switch": {"wtl_intensity_level": level}})

    # ── Image common (brightness, contrast, WDR, etc.) ───────────────────────

    async def get_image_common(self) -> dict:
        resp = await self.get("image", ["common"])
        return resp.get("common", resp)

    async def set_image_common_value(self, key: str, value) -> None:
        await self.set("image", {"common": {key: value}})

    async def set_image_switch_value(self, key: str, value) -> None:
        """Set a single image.switch field. The types list tells the camera which
        fields are being updated (required for partial switch updates)."""
        await self.set("image", {"switch": {key: value, "types": [key]}})

    # ── Lens mask (privacy) ───────────────────────────────────────────────────

    async def get_lens_mask(self) -> dict:
        resp = await self.get("lens_mask", "lens_mask")
        return resp.get("lens_mask", resp)

    async def set_lens_mask(self, enabled: bool) -> None:
        await self.set(
            "lens_mask",
            {"lens_mask": {"enabled": "on" if enabled else "off"}},
        )

    # ── Alarm ─────────────────────────────────────────────────────────────────

    async def get_alarm(self) -> dict:
        resp = await self.get("msg_alarm", "chn1_msg_alarm_info")
        return resp.get("chn1_msg_alarm_info", resp)

    async def set_alarm(self, enabled: bool) -> None:
        await self.set(
            "msg_alarm",
            {"chn1_msg_alarm_info": {"enabled": "on" if enabled else "off"}},
        )

    async def set_light_alarm(self, enabled: bool) -> None:
        await self.set(
            "msg_alarm",
            {"chn1_msg_alarm_info": {"light_alarm_enabled": "on" if enabled else "off"}},
        )

    async def set_sound_alarm(self, enabled: bool) -> None:
        await self.set(
            "msg_alarm",
            {"chn1_msg_alarm_info": {"sound_alarm_enabled": "on" if enabled else "off"}},
        )

    async def trigger_alarm(self) -> None:
        """Manually fire the alarm for 10 seconds (camera auto-stops; stop_alarm() cancels early)."""
        await self.do("msg_alarm", {"manual_msg_alarm": {"action": "start"}})

    async def stop_alarm(self) -> None:
        """Cancel a running manual alarm trigger."""
        await self.do("msg_alarm", {"manual_msg_alarm": {"action": "stop"}})

    async def upload_audio(self, slot_id: int, name: str, data: bytes) -> None:
        """Upload audio to a custom slot (101, 102, or 103).

        Two-step: tell the camera to prepare a slot (get upload URL), then POST the file.
        Supported formats: WAV mono 8 kHz ≤15 s ≤256 KB; MP3 mono ≤15 s ≤128 KB ≤64 kbps.
        """
        resp = await self.do("system", {
            "upload_usr_def_audio": {
                "id": slot_id,
                "audio_name": name,
                "parse_enabled": "on",
            }
        })
        upload_path = urllib.parse.unquote(resp.get("url", ""))
        if upload_path.startswith(".."):
            upload_path = upload_path[2:]

        if not self._stok:
            await self.authenticate()
        upload_url = f"{self._base_url}/stok={self._stok}{upload_path}"

        # Detect MP3 by magic bytes; everything else treated as WAV.
        is_mp3 = data[:3] == b"ID3" or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0)
        content_type = "audio/mpeg" if is_mp3 else "audio/wav"
        filename = f"{name}.mp3" if is_mp3 else f"{name}.wav"

        form = aiohttp.FormData()
        form.add_field("file", data, filename=filename, content_type=content_type)

        session = self._get_session()
        try:
            async with session.post(upload_url, data=form) as response:
                result = await response.json(content_type=None)
        except aiohttp.ClientError as exc:
            raise VIGIError(f"Audio upload HTTP error: {exc}") from exc

        if result.get("error_code", 0) != 0:
            raise VIGIError(
                f"Audio upload failed (error_code={result.get('error_code')}). "
                "Camera requires: WAV mono 8 kHz ≤15 s ≤256 KB or MP3 mono ≤15 s ≤128 KB ≤64 kbps."
            )

    async def delete_audio(self, slot_id: int) -> None:
        """Delete a custom audio slot (101, 102, or 103). No-op if slot is already empty."""
        await self.do("usr_def_audio_alarm", {"delete_audio": {"id": [slot_id]}})

    async def play_audio(
        self,
        slot_id: int = 101,
        times: int = 1,
        pause: float = 1.0,
        audio_duration: float | None = None,
    ) -> None:
        """Play a custom audio slot through the camera speaker.

        times: repeat count (default 1).
        pause: extra gap between plays in seconds (default 1.0).
        audio_duration: if known, sleep for audio_duration + pause between plays so
            the clip finishes before the next trigger. Without it only pause is used,
            which may be too short if pause < clip length.
        """
        import asyncio
        sleep_between = (audio_duration or 0.0) + pause
        for i in range(max(1, times)):
            await self.do("usr_def_audio_alarm", {"test_audio": {"id": slot_id}})
            if i < times - 1:
                await asyncio.sleep(sleep_between)

    async def set_sound_alarm_times(self, times: int) -> None:
        """Set how many times the alarm sound repeats when the alarm is triggered."""
        await self.set(
            "msg_alarm",
            {"chn1_msg_alarm_info": {"sound_alarm_times": str(times)}},
        )

    # ── LED ───────────────────────────────────────────────────────────────────

    async def get_led(self) -> dict:
        resp = await self.get("led", "config")
        return resp.get("config", resp)

    async def set_led(self, enabled: bool) -> None:
        await self.set("led", {"config": {"enabled": "on" if enabled else "off"}})

    # ── Audio ─────────────────────────────────────────────────────────────────

    async def get_audio_speaker(self) -> dict:
        resp = await self.get("audio_config", "speaker")
        return resp.get("speaker", resp)

    async def set_speaker_volume(self, volume: int) -> None:
        await self.set("audio_config", {"speaker": {"volume": volume}})

    async def set_speaker_mute(self, muted: bool) -> None:
        await self.set(
            "audio_config",
            {"speaker": {"mute": "on" if muted else "off"}},
        )

    async def get_audio_microphone(self) -> dict:
        resp = await self.get("audio_config", "microphone")
        return resp.get("microphone", resp)

    async def set_mic_mute(self, muted: bool) -> None:
        await self.set(
            "audio_config",
            {"microphone": {"mute": "on" if muted else "off"}},
        )

    # ── Storage ───────────────────────────────────────────────────────────────

    async def get_storage(self) -> dict:
        """Returns the first disk's info dict from harddisk_manage."""
        resp = await self._request(
            {"method": "get", "harddisk_manage": {"table": "hd_info"}}
        )
        hd = resp.get("harddisk_manage", {}).get("hd_info", [])
        # Some firmware returns a list, others a single dict
        if isinstance(hd, list):
            entry = hd[0] if hd else {}
        elif isinstance(hd, dict):
            entry = hd
        else:
            return {}
        # Camera wraps disk data one level deeper: {"hd_info_1": {actual data}}
        # Unwrap if the expected keys aren't at the top level
        if isinstance(entry, dict) and "status" not in entry and "disk_name" not in entry:
            entry = next(iter(entry.values()), {})
        return entry if isinstance(entry, dict) else {}

    # ── Tamper detection ──────────────────────────────────────────────────────

    async def get_tamper(self) -> dict:
        resp = await self.get("tamper_detection", "tamper_det")
        return resp.get("tamper_det", resp)

    async def set_tamper(self, enabled: bool) -> None:
        await self.set(
            "tamper_detection",
            {"tamper_det": {"enabled": "on" if enabled else "off"}},
        )

    # ── Target tracking (PTZ auto-follow) ────────────────────────────────────

    async def get_target_track(self) -> dict:
        resp = await self.get("target_track", "target_track_info")
        return resp.get("target_track_info", resp)

    async def set_target_track(self, enabled: bool) -> None:
        await self.set(
            "target_track",
            {"target_track_info": {"enabled": "on" if enabled else "off"}},
        )

    # ── PTZ presets ───────────────────────────────────────────────────────────

    async def get_presets(self) -> list[dict]:
        """Return presets; distinguish unsupported firmware from a failed read."""
        try:
            resp = await self.get("preset", "preset")
        except VIGIError as exc:
            if exc.code in (-40105, -40106):
                return []
            raise
        try:
            return _parse_presets(resp.get("preset", resp))
        except (AttributeError, TypeError, ValueError) as exc:
            raise VIGIError("Invalid camera preset reply") from exc

    async def goto_preset(self, preset_id: str) -> None:
        await self.do("preset", {"goto_preset": {"channel": 0, "id": preset_id}})

    # ── Event Image Capture ───────────────────────────────────────────────────

    async def supports_event_image_capture(self) -> bool:
        """Return True if this camera has an SD card image partition.

        Reads picture_total_space_accurate from harddisk_manage.hd_info.
        On cameras with a split SD card partition (e.g. InSight S245 formatted
        for image + video storage) this is a non-zero byte count. On cameras
        without image storage (e.g. VIGI C540V) it is always '0B' regardless
        of whether an SD card is present.

        Both get_media_list(media_type=2) and get_picture_list return
        error_code 0 on both camera models, making them unreliable probes.
        """
        try:
            storage = await self.get_storage()
            pic_space = storage.get("picture_total_space_accurate", "0B")
            return int(pic_space.rstrip("B") or 0) > 0
        except (VIGIError, ValueError):
            return False

    async def get_event_images(self, days_back: int = 1, max_items: int = 5) -> list[dict]:
        """Return the most recent event image entries from the SD card, newest first.

        Each dict: file_id, start_time (unix str), event_type, size.
        Returns [] if event image capture is disabled or no SD card is present.

        Uses get_media_list (not get_picture_list) because get_picture_list returns
        items oldest-first by page and there is no way to request the last page without
        knowing the total count first. get_media_list returns all items for the time
        window in a single call.
        """
        if self.sd_lock.locked():
            return []  # Playback/catalogue owns this camera's SD connection.
        async with self.sd_lock:
            return await self._get_event_images(days_back, max_items)

    async def _get_event_images(self, days_back: int, max_items: int) -> list[dict]:
        import time as _time
        now = int(_time.time())
        try:
            r2 = await self.sd_query("media", "get_media_list", {
                "channel": [0], "media_type": [2], "all_event": 1,
                "start_time": str(now - days_back * 86400), "end_time": str(now),
                "event_type": [1, 2, 3, 4, 5, 6, 7, 8, 12, 13, 14, 16, 18, 26, 27, 28, 34],
            }, id_field="user_id")
        except VIGIError:
            return []
        m = r2.get("media", {})
        fids = m.get("file_id", [])
        starts = m.get("start_time", [])
        if not fids:
            return []
        entries = [
            {
                "file_id": fids[i],
                "start_time": starts[i],
                "event_type": m.get("event_type", [0] * len(fids))[i],
                "size": m.get("size", [0] * len(fids))[i],
            }
            for i in range(len(fids))
        ]
        entries.sort(key=lambda x: int(x["start_time"]), reverse=True)
        return entries[:max_items]

    # ── Network ───────────────────────────────────────────────────────────────

    async def get_network(self) -> dict:
        resp = await self.get("network", "wan")
        return resp.get("wan", resp)

    async def get_connection_info(self) -> dict:
        """Read the active connection, including Wi-Fi signal level and AP."""
        resp = await self.do("network", {"get_connection_type": None})
        return {key: resp[key] for key in ("link_type", "rssi", "ssid", "bssid") if key in resp}
