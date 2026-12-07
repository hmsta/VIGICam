"""Daily totals and HA lifecycle boundaries; no camera connections."""
import asyncio
from datetime import datetime, timedelta, timezone
import logging
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from boundary_helpers import load_functions


@pytest.fixture
def duration(component):
    catalog_mod = component('recording_catalog')
    api_mod = component('api')
    clock = SimpleNamespace(now=datetime(2026, 12, 7, 5, tzinfo=timezone.utc))
    scheduled = []

    class UpdateFailed(Exception):
        pass

    class Coordinator:
        def __class_getitem__(cls, _):
            return cls
        def __init__(self, hass, logger, **kwargs):
            self.hass, self.options = hass, kwargs
            self.data, self.last_update_success = None, False
            self.async_shutdown = AsyncMock()
        async def async_refresh(self):
            try:
                self.data = await self._async_update_data()
                self.last_update_success = True
            except UpdateFailed:
                self.last_update_success = False

    class Entity:
        def __init__(self, coordinator, data):
            self.coordinator, self.hass = coordinator, coordinator.hass
            self.async_write_ha_state = MagicMock()
        @property
        def available(self):
            return self.coordinator.last_update_success
        async def async_added_to_hass(self):
            pass
        async def async_will_remove_from_hass(self):
            pass
        def _handle_coordinator_update(self):
            self.async_write_ha_state()

    def schedule(hass, callback, when):
        cancel = MagicMock()
        scheduled.append((callback, when, cancel))
        return cancel

    ns = load_functions('recording_duration.py',
        {'recorded_seconds', 'RecordingDurationCoordinator', 'RecordingDurationTodaySensor'}, {
            'DataUpdateCoordinator': Coordinator, 'UpdateFailed': UpdateFailed,
            'VIGIEntity': Entity, 'SensorEntity': type('Sensor', (), {}),
            'SensorDeviceClass': SimpleNamespace(DURATION='duration'),
            'SensorStateClass': SimpleNamespace(MEASUREMENT='measurement'),
            'UnitOfTime': SimpleNamespace(MINUTES='min'), 'callback': lambda fn: fn,
            'async_track_point_in_utc_time': schedule,
            'asyncio': asyncio, 'datetime': datetime, 'timedelta': timedelta, 'timezone': timezone,
            'ZoneInfo': ZoneInfo, '_LOGGER': logging.getLogger('duration-test'),
            'dt_util': SimpleNamespace(utcnow=lambda: clock.now),
            'day_bounds': catalog_mod.day_bounds, 'VIGIError': api_mod.VIGIError,
            'VIGIAuthError': api_mod.VIGIAuthError,
        })
    hass = SimpleNamespace(config=SimpleNamespace(time_zone='Asia/Bangkok'), async_create_task=asyncio.create_task)
    main = SimpleNamespace(last_update_success=True, storage_available=True, has_sd_card=True)
    day = clock.now.astimezone(ZoneInfo(hass.config.time_zone)).date()
    start, end = catalog_mod.day_bounds(day, hass.config.time_zone)
    catalogue = SimpleNamespace(get=AsyncMock(return_value={
        'date': str(day), 'start': start, 'end': end, 'segments': [], 'stale': False}))
    coord = ns['RecordingDurationCoordinator'](hass, object(), main, catalogue)
    sensor = ns['RecordingDurationTodaySensor'](coord, {})
    return SimpleNamespace(**ns, coord=coord, sensor=sensor, clock=clock, scheduled=scheduled,
                           catalogue=catalogue, main=main, hass=hass, failure=UpdateFailed)


@pytest.mark.parametrize('ranges,cutoff,expected', [
    ([], 200, 0),
    ([(100, 120), (100, 120), (110, 130), (130, 140), (160, 170)], 200, 50),
    ([(80, 110), (190, 220)], 200, 20),
    ([(100, 130), (150, 170)], 120, 20),
    ([(50, 90), (210, 220)], 200, 0),
])
def test_duration_merges_overlaps_and_clips_day_and_future(duration, ranges, cutoff, expected):
    catalogue = {'start': 100, 'end': 200, 'segments': [
        {'start': a, 'end': b, 'event': i} for i, (a, b) in enumerate(ranges)]}
    assert duration.recorded_seconds(catalogue, cutoff) == expected


@pytest.mark.asyncio
async def test_metadata_only_initial_read_and_minutes(duration):
    d = duration
    d.catalogue.get.assert_not_called()
    assert d.coord.options['update_interval'] == timedelta(minutes=15)
    start = d.catalogue.get.return_value['start']
    d.catalogue.get.return_value['segments'] = [{'start': start + 20, 'end': start + 1450}]
    await d.coord.async_refresh()
    d.catalogue.get.assert_awaited_once_with(d.coord.today(), 'Asia/Bangkok')
    assert d.sensor.available
    assert d.sensor.native_value == 23.83
    assert d.sensor._attr_name == 'Recording Duration Today'
    assert d.sensor._unique_id_suffix == 'recording_duration_today'
    assert d.sensor.extra_state_attributes == {'recording_date': '2026-12-07', 'timezone': 'Asia/Bangkok'}


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['last_update_success', 'storage_available', 'has_sd_card'])
async def test_unavailable_camera_or_card_does_not_query(duration, field):
    setattr(duration.main, field, False)
    await duration.coord.async_refresh()
    duration.catalogue.get.assert_not_awaited()
    assert not duration.sensor.available
    assert duration.sensor.native_value is None


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['timeout', 'api', 'auth', 'stale'])
async def test_failed_or_busy_query_is_unavailable_not_zero(duration, failure):
    d = duration
    d.coord.data = {'date': str(d.coord.today()), 'timezone': 'Asia/Bangkok', 'seconds': 1430}
    if failure == 'stale':
        d.catalogue.get.return_value['stale'] = True
    else:
        d.catalogue.get.side_effect = {'timeout': TimeoutError(), 'api': d.VIGIError('offline'),
                                      'auth': d.VIGIAuthError('rejected')}[failure]
    await d.coord.async_refresh()
    assert not d.sensor.available
    assert d.coord.data['seconds'] == 1430


@pytest.mark.asyncio
async def test_empty_day_is_valid_zero(duration):
    await duration.coord.async_refresh()
    assert duration.sensor.available
    assert duration.sensor.native_value == 0


@pytest.mark.asyncio
async def test_midnight_hides_previous_day_and_queries_new_day(duration):
    d = duration
    await d.sensor.async_added_to_hass()
    await asyncio.gather(*d.sensor._refresh_tasks)
    d.coord.data['seconds'] = 1430
    callback, midnight, cancel = d.scheduled[-1]
    assert midnight == datetime(2026, 12, 7, 17, tzinfo=timezone.utc)
    d.clock.now = midnight
    d.catalogue.get.side_effect = TimeoutError()
    callback(midnight)
    assert not d.sensor.available
    assert d.sensor.native_value is None
    assert d.sensor.extra_state_attributes == {}
    await asyncio.gather(*d.sensor._refresh_tasks)
    assert d.catalogue.get.call_args.args[0].isoformat() == '2026-12-08'
    assert not d.sensor.available
    cancel.assert_called_once()
    await d.sensor.async_will_remove_from_hass()


@pytest.mark.asyncio
async def test_day_changed_while_query_was_running_is_not_published(duration):
    d = duration
    async def read(*args):
        d.clock.now += timedelta(days=1)
        return {'start': 0, 'end': 2**40, 'segments': [], 'stale': False}
    d.catalogue.get.side_effect = read
    await d.coord.async_refresh()
    assert not d.sensor.available
    assert d.coord.data is None


@pytest.mark.asyncio
async def test_timezone_change_invalidates_old_total_and_reschedules_midnight(duration):
    d = duration
    await d.sensor.async_added_to_hass()
    await asyncio.gather(*d.sensor._refresh_tasks)
    d.hass.config.time_zone = 'America/New_York'
    assert not d.sensor.available
    d.clock.now = datetime(2026, 3, 8, 5, tzinfo=timezone.utc)
    d.sensor._handle_coordinator_update()
    assert d.scheduled[-1][1] == datetime(2026, 3, 9, 4, tzinfo=timezone.utc)  # 23-hour day
    await d.sensor.async_will_remove_from_hass()


@pytest.mark.asyncio
async def test_entity_removal_cancels_query_and_midnight_timer(duration):
    d = duration
    entered, cancelled = asyncio.Event(), asyncio.Event()
    async def blocked(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
    d.catalogue.get.side_effect = blocked
    await d.sensor.async_added_to_hass()
    await entered.wait()
    callback, when, cancel = d.scheduled[-1]
    await d.sensor.async_will_remove_from_hass()
    assert cancelled.is_set()
    cancel.assert_called_once()
    d.coord.async_shutdown.assert_awaited_once()
    callback(when)
    assert len(d.scheduled) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('has_openapi', [False, True])
async def test_sensor_setup_reuses_viewer_catalogue_without_opening_connections(duration, monkeypatch, has_openapi):
    d = duration
    module = ModuleType('vigicam_test.recording_duration')
    module.RecordingDurationCoordinator = d.RecordingDurationCoordinator
    module.RecordingDurationTodaySensor = d.RecordingDurationTodaySensor
    monkeypatch.setitem(sys.modules, module.__name__, module)
    http = ModuleType('vigicam_test.recording_http')
    http.DATA_KEY = 'vigicam_recordings'
    monkeypatch.setitem(sys.modules, http.__name__, http)
    setup = load_functions('sensor.py', {'async_setup_entry'}, {
        '__package__': 'vigicam_test', 'DOMAIN': 'vigicam', 'SENSORS': [],
        'OPENAPI_SD_SENSORS': [], 'OPENAPI_DEVICE_SENSORS': [],
    })['async_setup_entry']
    entry = SimpleNamespace(entry_id='camera', options={'enable_recordings': False})
    data = {'coordinator': d.main, 'has_openapi': has_openapi}
    d.hass.data = {'vigicam': {'camera': data}, 'vigicam_recordings': SimpleNamespace(
        managers={'camera': SimpleNamespace(catalog=d.catalogue)})}
    add = MagicMock()
    await setup(d.hass, entry, add)
    sensor, = add.call_args.args[0]
    assert sensor.coordinator.catalogue is d.catalogue
    assert sensor.coordinator.main_coordinator is d.main
    d.catalogue.get.assert_not_called()  # Polling begins only when HA adds the enabled entity.
