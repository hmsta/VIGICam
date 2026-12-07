"""Daily recording coverage, queried on demand and every fifteen minutes."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from zoneinfo import ZoneInfo

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import VIGIAuthError, VIGIError
from .entity import VIGIEntity
from .recording_catalog import day_bounds

_LOGGER = logging.getLogger(__name__)


def recorded_seconds(catalogue: dict, cutoff: int) -> int:
    """Sum the union of recorded intervals within this day, up to query time."""
    end = min(catalogue["end"], cutoff)
    intervals = sorted(
        (max(segment["start"], catalogue["start"]), min(segment["end"], end))
        for segment in catalogue["segments"]
    )
    total, covered_until = 0, catalogue["start"]
    for start, stop in intervals:
        start = max(start, covered_until)
        if stop > start:
            total += stop - start
            covered_until = stop
    return total


class RecordingDurationCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass, entry, main_coordinator, catalogue):
        super().__init__(hass, _LOGGER, name="vigicam_recording_duration_today",
                         config_entry=entry, update_interval=timedelta(minutes=15))
        self.main_coordinator = main_coordinator
        self.catalogue = catalogue

    def today(self):
        return dt_util.utcnow().astimezone(ZoneInfo(self.hass.config.time_zone)).date()

    def is_current(self) -> bool:
        return bool(self.data and self.data["date"] == self.today().isoformat()
                    and self.data["timezone"] == self.hass.config.time_zone)

    async def _async_update_data(self):
        main = self.main_coordinator
        if not main.last_update_success or not main.storage_available or not main.has_sd_card:
            raise UpdateFailed("Camera or SD card unavailable")
        now = dt_util.utcnow()
        zone = self.hass.config.time_zone
        day = now.astimezone(ZoneInfo(zone)).date()
        try:
            # Reuse the same catalogue, SD lock and client ID as the viewer.
            # A busy camera may supply cached data; never present stale data as fresh.
            catalogue = await self.catalogue.get(day, zone)
            if catalogue.get("stale"):
                raise UpdateFailed("Recording catalogue busy; retry on next update")
        except (VIGIAuthError, VIGIError, TimeoutError) as exc:
            raise UpdateFailed("Could not read today's recording index") from exc
        if day != self.today() or zone != self.hass.config.time_zone:
            raise UpdateFailed("Recording date changed during query")
        return {"date": day.isoformat(), "timezone": zone,
                "seconds": recorded_seconds(catalogue, int(now.timestamp()))}


class RecordingDurationTodaySensor(VIGIEntity, SensorEntity):
    """Recorded minutes for the current local day; no stream or image requests."""

    _attr_name = "Recording Duration Today"
    _attr_icon = "mdi:timer-outline"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    # This is a day's measurement, not a lifetime counter: midnight, deletions and
    # SD overwrite can reduce it. Do not have HA interpret decreases as meter resets.
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator, entry_data):
        super().__init__(coordinator, entry_data)
        self._midnight_cancel = None
        self._refresh_tasks = set()
        self._removed = True

    @property
    def _unique_id_suffix(self):
        return "recording_duration_today"

    @property
    def available(self):
        main = self.coordinator.main_coordinator
        return (super().available and self.coordinator.is_current()
                and main.last_update_success and main.storage_available and main.has_sd_card)

    @property
    def native_value(self):
        if not self.coordinator.is_current():
            return None
        return round(self.coordinator.data["seconds"] / 60, 2)

    @property
    def extra_state_attributes(self):
        if not self.coordinator.is_current():
            return {}
        return {"recording_date": self.coordinator.data["date"],
                "timezone": self.coordinator.data["timezone"]}

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._removed = False
        self._schedule_midnight()
        self._refresh()

    @callback
    def _refresh(self):
        task = self.hass.async_create_task(self.coordinator.async_refresh())
        self._refresh_tasks.add(task)
        task.add_done_callback(self._refresh_tasks.discard)

    @callback
    def _schedule_midnight(self):
        if self._removed:
            return
        if self._midnight_cancel:
            self._midnight_cancel()
        _, midnight = day_bounds(self.coordinator.today(), self.hass.config.time_zone)
        self._midnight_cancel = async_track_point_in_utc_time(
            self.hass, self._midnight, datetime.fromtimestamp(midnight, timezone.utc))

    @callback
    def _midnight(self, _now):
        if self._removed:
            return
        # Immediately hide yesterday's value even if today's query fails or SD is busy.
        self.async_write_ha_state()
        self._schedule_midnight()
        self._refresh()

    @callback
    def _handle_coordinator_update(self):
        # Follow a Home Assistant timezone change on the next scheduled update.
        self._schedule_midnight()
        super()._handle_coordinator_update()

    async def async_will_remove_from_hass(self):
        self._removed = True
        if self._midnight_cancel:
            self._midnight_cancel()
            self._midnight_cancel = None
        await self.coordinator.async_shutdown()
        tasks = list(self._refresh_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await super().async_will_remove_from_hass()
