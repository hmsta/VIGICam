"""VIGI camera data update coordinator — polls all state every 30 s."""
from __future__ import annotations

from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import VIGIAuthError, VIGICamera, VIGIError
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN

if TYPE_CHECKING:
    from .openapi import VIGIOpenAPI

_LOGGER = logging.getLogger(__name__)

# How many coordinator ticks between OpenAPI re-checks when has_openapi=False.
# 10 ticks × 30 s = 5 minutes.
_OPENAPI_RECHECK_TICKS = 10
_PRESET_REFRESH_TICKS = 1  # refresh each 30-second poll


class VIGICoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(
        self,
        hass: HomeAssistant,
        camera: VIGICamera,
        *,
        has_ptz: bool = False,
        has_sd_card: bool = False,
        has_openapi: bool = False,
        openapi: "VIGIOpenAPI | None" = None,
        config_entry=None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            **({"config_entry": config_entry} if config_entry is not None else {}),
            name=DOMAIN,
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self.stop_on_auth_failure = []
        self._auth_failed = False
        self._batch_enabled = hasattr(camera, "get_many")
        self._batch_worked = False
        self._batch_refusals = 0
        self._unsupported = set()
        self._last_good = {}
        self._missed_polls = {}
        self.config_entry = config_entry
        self.camera = camera
        self.has_ptz = has_ptz
        self.has_sd_card = has_sd_card
        self.storage_available = False
        self.sd_presence_known = False
        self.has_openapi = has_openapi
        self.openapi: VIGIOpenAPI | None = openapi
        self.presets: list[dict] = []
        self.last_preset: str | None = None  # last preset selected from HA; None = unknown
        self._openapi_recheck_counter: int = 0
        self._preset_refresh_counter: int = 0

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            results = await self._fetch_all()
            if self._auth_failed and self.config_entry is not None:
                self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
            self._auth_failed = False
            return results
        except VIGIAuthError as exc:
            from homeassistant.exceptions import ConfigEntryAuthFailed
            if not self._auth_failed:
                self._auth_failed = True
                for stop in self.stop_on_auth_failure:
                    try:
                        await stop()
                    except Exception as cleanup_error:
                        _LOGGER.warning("Event cleanup failed after authentication rejection: %s", cleanup_error)
            raise ConfigEntryAuthFailed(f"Authentication error: {exc}") from exc
        except (VIGIError, TimeoutError) as exc:
            raise UpdateFailed(f"Camera communication error: {exc}") from exc

    async def _fetch_all(self) -> dict[str, Any]:
        results: dict[str, Any] = {}

        async def safe_get(key: str, coro):
            try:
                results[key] = await coro
                return True
            except VIGIAuthError:
                raise
            except VIGIError as exc:
                _LOGGER.debug("Could not fetch %s: %s", key, exc)
                results[key] = {}
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("Unexpected error fetching %s: %s", key, exc)
                results[key] = {}

        getters = {
            "device_info": "get_device_info", "motion": "get_motion_detection",
            "image_switch": "get_image_switch", "image_common": "get_image_common",
            "alarm": "get_alarm", "led": "get_led", "speaker": "get_audio_speaker",
            "microphone": "get_audio_microphone", "storage": "get_storage",
            "tamper": "get_tamper", "network": "get_network", "lens_mask": "get_lens_mask",
        }
        batch = None
        if self._batch_enabled:
            try:
                batch = await self.camera.get_many(list(getters))
                if not isinstance(batch.get("device_info"), dict) or not batch["device_info"]:
                    raise VIGIError("Combined reply omitted device information", code=-1)
                self._batch_refusals = 0
            except VIGIAuthError:
                raise
            except VIGIError as exc:
                if self._batch_worked and exc.code is None:
                    raise
                self._batch_refusals += 1
                if self._batch_refusals >= 3:
                    self._batch_enabled = False
                batch = None
        # Identity must be verified before using any other returned state.
        results["device_info"] = batch["device_info"] if batch is not None else await self.camera.get_device_info()
        if not isinstance(results["device_info"], dict) or not results["device_info"]:
            raise VIGIError("Camera returned no usable device information")
        if self.config_entry is not None:
            self.camera.check_identity(results["device_info"], self.config_entry.unique_id)
        for key, method in getters.items():
            if key == "device_info":
                continue
            if batch is not None and key in batch:
                results[key] = batch[key]
            elif batch is not None and key in self._unsupported:
                results[key] = {}
            else:
                read_ok = await safe_get(key, getattr(self.camera, method)())
                if batch is not None:
                    if results[key]:
                        # Firmware omits a supported field in combined replies.
                        self._batch_enabled = False
                    elif read_ok and not self._batch_worked:
                        self._unsupported.add(key)
        if batch is not None:
            self._batch_worked = True

        # This is a read-only "do" command and cannot join the "get" batch.
        await safe_get("connection_info", self.camera.get_connection_info())

        if self.has_ptz:
            # Refresh periodically, not just once: presets added or renamed in the camera's
            # own web UI or the VIGI app would otherwise never reach HA.
            self._preset_refresh_counter += 1
            if not self.presets or self._preset_refresh_counter >= _PRESET_REFRESH_TICKS:
                self._preset_refresh_counter = 0
                try:
                    self.presets = await self.camera.get_presets()
                except VIGIAuthError:
                    raise
                except VIGIError:
                    self.presets = self.presets or []
            results["presets"] = self.presets
            await safe_get("target_track", self.camera.get_target_track())

        if self.has_openapi and self.openapi:
            async def safe_openapi(key: str, method: str) -> None:
                try:
                    raw = await self.openapi.call(method)
                    value = raw.get("result", raw)
                    if not isinstance(value, dict):
                        raise ValueError("OpenAPI result must be an object")
                    results[key] = {k: v for k, v in value.items() if k not in {"errCode", "error_code"}}
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.debug("OpenAPI %s failed: %s", method, exc)
                    results[key] = {}

            await safe_openapi("openapi_sd", "getSdCardStatus")
            await safe_openapi("openapi_device", "getDeviceStatus")
            await safe_openapi("openapi_people", "getPeopleDetectionSwitch")
            await safe_openapi("openapi_vehicle", "getVehicleDetectionSwitch")

        # Update has_sd_card from live storage data on every refresh.
        storage = results.get("storage", {})
        self.storage_available = bool(storage.get("status"))
        self.sd_presence_known = _detect_sd_card(storage)
        if self.sd_presence_known:
            self.has_sd_card = True
        # Unknown/error firmware states are not proof of physical card removal.

        # Periodically probe for OpenAPI becoming available.
        if not self.has_openapi:
            self._openapi_recheck_counter += 1
            if self._openapi_recheck_counter >= _OPENAPI_RECHECK_TICKS:
                self._openapi_recheck_counter = 0
                await self._recheck_openapi()

        # Keep short-lived read failures from inventing "off" states. Storage has
        # explicit availability semantics and must never use a cached success here.
        for key, value in list(results.items()):
            if key in {"storage", "openapi_sd", "presets", "connection_info"}:
                continue
            if value:
                self._last_good[key] = value
                self._missed_polls[key] = 0
            else:
                missed = self._missed_polls.get(key, 0) + 1
                self._missed_polls[key] = missed
                if missed <= 3 and key in self._last_good:
                    results[key] = self._last_good[key]
        return results

    async def async_refresh_presets(self) -> None:
        """Re-read presets after a save or delete.

        Keeps the old list if the read comes back empty (a failed read looks the same),
        and forces the next poll to re-read anyway: presets are written through OpenAPI
        and read through the JSON API, which may lag.
        """
        presets = await self.camera.get_presets()
        if presets or not self.presets:
            self.presets = presets
        self._preset_refresh_counter = _PRESET_REFRESH_TICKS
        self.async_update_listeners()

    async def _recheck_openapi(self) -> None:
        from .openapi import VIGIOpenAPI, try_openapi

        ip = self.camera._ip
        if await try_openapi(ip, self.camera._username, self.camera._password):
            self.has_openapi = True
            self.openapi = VIGIOpenAPI(ip, self.camera._username, self.camera._password,
                                       write_allowed=lambda: self.camera._identity_valid)
            _LOGGER.info(
                "OpenAPI is now available on %s — reload the VIGICam integration "
                "to enable Vehicle Detection and other OpenAPI sensors",
                ip,
            )


def _detect_sd_card(storage: dict) -> bool:
    """Return True only when a usable SD card is present."""
    return str(storage.get("status") or "").lower() in {"normal", "full"}
