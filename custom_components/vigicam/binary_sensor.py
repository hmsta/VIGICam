"""Binary sensor entities for VIGI cameras.

Two kinds of binary sensor:
  - Coordinator-based: read from polling data (e.g. loop recording status)
  - Event-based: driven by ONVIF pull-point events (motion, person, vehicle, tamper)

Stateless event pulses auto-clear after AUTO_CLEAR_S seconds. ONVIF properties
retain their reported state until changed or deleted. Event sensors are
unavailable when their event transport is disconnected.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import CONF_FEATURE_DETECTION_EVENTS, DEFAULT_FEATURE_DETECTION_EVENTS, DOMAIN
from .entity import VIGIEntity
from .onvif_events import (
    AUTO_CLEAR_S, SIGNAL_VIGICAM_CONNECTION, SIGNAL_VIGICAM_EVENT, SIGNAL_VIGICAM_OPENAPI_CONNECTION,
)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class VIGIBinarySensorDescription(BinarySensorEntityDescription):
    # For coordinator-based sensors: reads from coordinator.data
    is_on_fn: Callable[[dict], bool | None] = lambda _: None
    supported_fn: Callable[[dict], bool] = lambda _: True
    # For event-based sensors: set to the event_type string from TOPIC_KEYWORD_MAP
    event_type: str | None = None


BINARY_SENSORS: tuple[VIGIBinarySensorDescription, ...] = (
    # ── Coordinator-based ────────────────────────────────────────────────────
    VIGIBinarySensorDescription(
        key="loop_recording",
        name="Loop Recording",
        icon="mdi:rotate-3d-variant",
        is_on_fn=lambda d: d.get("storage", {}).get("loop_record_status") == "1",
        supported_fn=lambda d: "loop_record_status" in d.get("storage", {}),
    ),
    # ── Event-based (ONVIF) ──────────────────────────────────────────────────
    # Topics confirmed from GetEventProperties on both cameras.
    # TPSmartEvent is a TP-Link catch-all covering vehicle, sound, loitering,
    # abandoned object, scene change — indistinguishable at the ONVIF level.
    VIGIBinarySensorDescription(
        key="motion",
        name="Motion",
        device_class=BinarySensorDeviceClass.MOTION,
        event_type="motion",
    ),
    VIGIBinarySensorDescription(
        key="person",
        name="Person Detected",
        device_class=BinarySensorDeviceClass.OCCUPANCY,
        event_type="person",
    ),
    VIGIBinarySensorDescription(
        key="tamper",
        name="Tamper",
        device_class=BinarySensorDeviceClass.TAMPER,
        event_type="tamper",
    ),
    VIGIBinarySensorDescription(
        key="intrusion",
        name="Intrusion",
        device_class=BinarySensorDeviceClass.MOTION,
        icon="mdi:motion-sensor",
        event_type="intrusion",
    ),
    VIGIBinarySensorDescription(
        key="line_cross",
        name="Line Crossing",
        device_class=BinarySensorDeviceClass.MOTION,
        icon="mdi:vector-line",
        event_type="line_cross",
    ),
    VIGIBinarySensorDescription(
        key="smart_event",
        name="Smart Detection",
        device_class=BinarySensorDeviceClass.MOTION,
        icon="mdi:shield-search",
        event_type="smart_event",
    ),
)

# OpenAPI-only sensors — registered only when has_openapi=True.
# These replace the "Smart Detection" catch-all with specific event types.
OPENAPI_BINARY_SENSORS: tuple[VIGIBinarySensorDescription, ...] = (
    VIGIBinarySensorDescription(
        key="vehicle",
        name="Vehicle Detected",
        device_class=BinarySensorDeviceClass.MOTION,
        icon="mdi:car-side",
        event_type="vehicle",
    ),
    VIGIBinarySensorDescription(
        key="audio_anomaly",
        name="Audio Anomaly",
        device_class=BinarySensorDeviceClass.SOUND,
        icon="mdi:ear-hearing",
        event_type="audio_anomaly",
    ),
    VIGIBinarySensorDescription(
        key="loitering",
        name="Loitering",
        device_class=BinarySensorDeviceClass.MOTION,
        icon="mdi:account-clock",
        event_type="loitering",
    ),
    VIGIBinarySensorDescription(
        key="scene_change",
        name="Scene Change",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:image-broken-variant",
        event_type="scene_change",
    ),
    VIGIBinarySensorDescription(
        key="object_left_taken",
        name="Object Left or Taken",
        device_class=BinarySensorDeviceClass.MOTION,
        icon="mdi:bag-personal",
        event_type="object_left_taken",
    ),
    VIGIBinarySensorDescription(
        key="area_entry",
        name="Area Entry",
        device_class=BinarySensorDeviceClass.MOTION,
        icon="mdi:location-enter",
        event_type="area_entry",
    ),
    VIGIBinarySensorDescription(
        key="area_exit",
        name="Area Exit",
        device_class=BinarySensorDeviceClass.MOTION,
        icon="mdi:location-exit",
        event_type="area_exit",
    ),
)


@dataclass(frozen=True, kw_only=True)
class VIGICapabilityDescription:
    key: str
    name: str
    icon: str


CAPABILITY_SENSORS: tuple[VIGICapabilityDescription, ...] = (
    VIGICapabilityDescription(key="cap_ptz",          name="PTZ",                  icon="mdi:pan"),
    VIGICapabilityDescription(key="cap_openapi",       name="OpenAPI",              icon="mdi:api"),
    VIGICapabilityDescription(key="cap_event_capture",  name="Event Image Capture",  icon="mdi:image-multiple"),
    VIGICapabilityDescription(key="cap_sd_card",       name="SD Card",              icon="mdi:sd"),
    VIGICapabilityDescription(key="cap_onvif",         name="ONVIF Events",         icon="mdi:broadcast"),
)

# Maps VIGICapabilityDescription.key → entry_data key for static capabilities.
# SD card and ONVIF are excluded — they are read live from coordinator/onvif_events.
_STATIC_CAPABILITY_KEYS: dict[str, str] = {
    "cap_ptz":         "has_ptz",
    "cap_openapi":     "has_openapi",
    "cap_event_capture": "has_event_capture",
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator = data["coordinator"]
    entities: list[BinarySensorEntity] = []

    # Capability sensors — always present, not gated on feature flags.
    for desc in CAPABILITY_SENSORS:
        entities.append(VIGICapabilityBinarySensor(coordinator, data, desc))

    # Detection event and coordinator-polled sensors.
    if entry.options.get(CONF_FEATURE_DETECTION_EVENTS, DEFAULT_FEATURE_DETECTION_EVENTS):
        for desc in BINARY_SENSORS:
            if desc.event_type is not None:
                entities.append(VIGIEventBinarySensor(coordinator, data, desc))
            elif desc.supported_fn(coordinator.data or {}):
                entities.append(VIGIBinarySensor(coordinator, data, desc))
        if data.get("has_openapi"):
            for desc in OPENAPI_BINARY_SENSORS:
                entities.append(VIGIEventBinarySensor(coordinator, data, desc))

    async_add_entities(entities)


class VIGICapabilityBinarySensor(VIGIEntity, BinarySensorEntity):
    """Diagnostic binary sensor — is a camera capability detected?

    State is set once at startup from entry_data (static capabilities) or read
    live from coordinator.has_sd_card (SD card, which can be inserted/removed).
    On = detected. Missing storage data is unavailable, not removal.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry_data: dict, description: VIGICapabilityDescription) -> None:
        super().__init__(coordinator, entry_data)
        self._desc = description
        self._attr_name = description.name
        self._attr_icon = description.icon
        entry_data_key = _STATIC_CAPABILITY_KEYS.get(description.key)
        self._static_value: bool = bool(entry_data.get(entry_data_key, False)) if entry_data_key else False

    @property
    def _unique_id_suffix(self) -> str:
        return self._desc.key

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._desc.key == "cap_onvif":
            self.async_on_remove(async_dispatcher_connect(
                self.hass,
                SIGNAL_VIGICAM_CONNECTION.format(self._entry_data["entry_id"]),
                self._handle_connection,
            ))

    @callback
    def _handle_connection(self, _connected: bool) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return super().available and (self._desc.key != "cap_sd_card" or self.coordinator.sd_presence_known)

    @property
    def is_on(self) -> bool:
        if self._desc.key == "cap_sd_card":
            return self.coordinator.has_sd_card
        if self._desc.key == "cap_onvif":
            onvif = self._entry_data.get("onvif_events")
            return onvif.is_connected if onvif is not None else False
        return self._static_value


class VIGIBinarySensor(VIGIEntity, BinarySensorEntity):
    """Coordinator-polled binary sensor (e.g. loop recording)."""

    entity_description: VIGIBinarySensorDescription

    def __init__(self, coordinator, entry_data, description):
        super().__init__(coordinator, entry_data)
        self.entity_description = description

    @property
    def _unique_id_suffix(self) -> str:
        return self.entity_description.key

    @property
    def available(self) -> bool:
        return super().available and (self.entity_description.key != "loop_recording" or
                                     "loop_record_status" in (self.coordinator.data or {}).get("storage", {}))

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.is_on_fn(self.coordinator.data or {})


class VIGIEventBinarySensor(VIGIEntity, BinarySensorEntity):
    """Aggregate independent detection properties and expiring event pulses."""

    entity_description: VIGIBinarySensorDescription

    def __init__(self, coordinator, entry_data, description):
        super().__init__(coordinator, entry_data)
        self.entity_description = description
        self._is_on: bool | None = None
        self._states: dict[tuple, bool] = {}
        self._areas: dict[tuple, str] = {}
        self._clear_cancels: dict[tuple, Callable] = {}
        self._unsub_dispatchers: list[Callable] = []
        self._attr_extra_state_attributes: dict = {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        entry_id = self._entry_data["entry_id"]
        self._unsub_dispatchers = [
            async_dispatcher_connect(self.hass, SIGNAL_VIGICAM_EVENT.format(entry_id), self._handle_event),
            async_dispatcher_connect(self.hass, SIGNAL_VIGICAM_CONNECTION.format(entry_id), self._handle_connection),
            async_dispatcher_connect(self.hass, SIGNAL_VIGICAM_OPENAPI_CONNECTION.format(entry_id), self._handle_openapi_connection),
        ]

    async def async_will_remove_from_hass(self) -> None:
        for unsubscribe in self._unsub_dispatchers:
            unsubscribe()
        for cancel in self._clear_cancels.values():
            cancel()
        self._unsub_dispatchers.clear()
        self._clear_cancels.clear()
        await super().async_will_remove_from_hass()

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        event_type = self.entity_description.event_type
        onvif = self._entry_data.get("onvif_events")
        openapi = self._entry_data.get("openapi_events")
        openapi_available = openapi is not None and openapi.is_connected and openapi.provides(event_type)
        if event_type in {d.event_type for d in OPENAPI_BINARY_SENSORS}:
            return openapi_available
        return bool((onvif is not None and onvif.is_connected) or openapi_available)

    @callback
    def _handle_connection(self, connected: bool) -> None:
        onvif_type = self.entity_description.event_type not in {d.event_type for d in OPENAPI_BINARY_SENSORS}
        if connected and onvif_type:
            self._clear_producer("openapi")
        if not connected and onvif_type:
            # A new subscription will send fresh Initialized properties. Never
            # carry a possibly stale True/False value across a subscription gap.
            self._clear_producer("onvif")
        self.async_write_ha_state()

    @callback
    def _handle_openapi_connection(self, connected: bool) -> None:
        onvif = self._entry_data.get("onvif_events")
        if not connected and (
            self.entity_description.event_type in {d.event_type for d in OPENAPI_BINARY_SENSORS}
            or onvif is None or not onvif.is_connected
            or any(source_id[0] == "openapi" for source_id in self._states)
        ):
            self._clear_producer("openapi")
        self.async_write_ha_state()

    def _clear_producer(self, producer: str) -> None:
        for source_id in list(self._states):
            if source_id[0] == producer:
                self._remove_source(source_id)
        self._is_on = any(self._states.values()) if self._states else None
        self._update_areas()

    def _remove_source(self, source_id: tuple) -> None:
        if cancel := self._clear_cancels.pop(source_id, None):
            cancel()
        self._states.pop(source_id, None)
        self._areas.pop(source_id, None)

    def _update_areas(self) -> None:
        areas = sorted({area for key, area in self._areas.items() if self._states.get(key)})
        self._attr_extra_state_attributes = {"detection_zones": areas}
        if len(areas) == 1:
            self._attr_extra_state_attributes["detection_zone"] = areas[0]

    @callback
    def _handle_event(self, event: dict) -> None:
        if event["type"] != self.entity_description.event_type:
            return
        source_id = (event.get("producer", "openapi"), event.get("source_id", event.get("area")))
        if cancel := self._clear_cancels.pop(source_id, None):
            cancel()
        if event.get("operation") == "Deleted":
            self._remove_source(source_id)
        else:
            self._states[source_id] = event["active"]
            if event.get("area"):
                self._areas[source_id] = event["area"]
            if event["active"] and not event.get("is_property", False):
                self._clear_cancels[source_id] = async_call_later(
                    self.hass, AUTO_CLEAR_S, lambda now: self._auto_clear(source_id),
                )
        self._is_on = any(self._states.values())
        self._update_areas()
        self.async_write_ha_state()

    @callback
    def _auto_clear(self, source_id: tuple) -> None:
        self._clear_cancels.pop(source_id, None)
        self._states.pop(source_id, None)
        self._areas.pop(source_id, None)
        self._is_on = any(self._states.values())
        self._update_areas()
        self.async_write_ha_state()

    @property
    def _unique_id_suffix(self) -> str:
        return f"event_{self.entity_description.key}"

    @property
    def is_on(self) -> bool | None:
        return self._is_on
