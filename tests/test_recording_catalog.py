"""Synthetic catalogue responses, never the physical camera."""
import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


def fake_api(rows):
    api = SimpleNamespace(
        sd_lock=asyncio.Lock(), get_client_id=AsyncMock(return_value=7),
        get=AsyncMock(return_value={"basic": {"zone_id": "Asia%2FBangkok"}}),
        do=AsyncMock(return_value={"playback": {"search_video_results": rows}}),
    )
    async def sd_query(module, action, fields, *, id_field):
        return await api.do(module, {action: {**fields, id_field: await api.get_client_id()}})
    api.sd_query = sd_query
    return api


def test_day_bounds_include_dst(component):
    mod = component("recording_catalog")
    for day, hours in [(date(2026, 3, 8), 23), (date(2026, 11, 1), 25)]:
        start, end = mod.day_bounds(day, "America/New_York")
        assert end - start == hours * 3600


@pytest.mark.parametrize('ranges,start,speed,expected', [
    ([(100, 110), (110, 130)], 110, 1, 105),
    ([(100, 109), (110, 130)], 110, 1, 110),
    ([(100, 108), (107, 112), (112, 130)], 112, 1, 107),
    ([(100, 101), (101, 102), (102, 103), (103, 104), (104, 120)], 104, 1, 100),
    ([(100, 110), (110, 130)], 110, 4, 102),
    ([(100, 110), (110, 130)], 120, 1, 115),
    ([(100, 109), (110, 130)], 113, 1, 110),
])
def test_keyframe_leadin_uses_only_continuous_coverage(component, ranges, start, speed, expected):
    segments = [{'start': a, 'end': b, 'event': i} for i, (a, b) in enumerate(ranges)]
    before = [dict(s) for s in segments]
    assert component('recording_catalog').playback_earliest_start(list(reversed(segments)), start, speed) == expected
    assert segments == before


def test_parser_preserves_unknown_events_and_overlaps(component):
    mod = component("recording_catalog")
    rows = [{"search_video_results_0": {"startTime": "100", "endTime": "110", "vedio_type": "26"}},
            {"index1": {"startTime": 105, "endTime": 115, "vedio_type": 999}}]
    assert mod.parse_segments(rows) == [mod.Segment(100, 110, 26), mod.Segment(105, 115, 999)]
    for invalid in [None, "", [{"startTime": 100}], [{"unexpected": []}], [{"startTime": True, "endTime": 5, "vedio_type": 1}]]:
        with pytest.raises(mod.RecordingError):
            mod.parse_segments(invalid)


@pytest.mark.parametrize("field", ["startTime", "endTime", "vedio_type"])
def test_fractional_catalogue_fields_are_not_silently_truncated(component, field):
    mod = component("recording_catalog")
    row = {"startTime": 100, "endTime": 110, "vedio_type": 26}
    row[field] = 100.5
    with pytest.raises(mod.RecordingError, match="invalid_catalogue"):
        mod.parse_segments([row])


def test_out_of_range_day_is_validation_error(component):
    with pytest.raises(ValueError):
        component("recording_catalog").day_bounds(date.max, "UTC")


@pytest.mark.asyncio
async def test_lazy_coalesced_cached_and_busy_reads(component):
    mod = component("recording_catalog")
    api = fake_api([])
    catalogue = mod.RecordingCatalog(api)
    api.do.assert_not_called()
    day = date(2026, 10, 30)
    results = await asyncio.gather(*(catalogue.get(day, "Asia/Bangkok") for _ in range(8)))
    assert all(result["segments"] == [] for result in results)
    assert api.do.await_count == 1
    await api.sd_lock.acquire()
    assert await catalogue.get(day, "Asia/Bangkok", refresh=True) == results[0]
    with pytest.raises(mod.RecordingError, match="playback_busy"):
        await catalogue.get(date(2026, 10, 29), "Asia/Bangkok")
    api.sd_lock.release()
    await catalogue.close()


@pytest.mark.asyncio
async def test_closed_catalogue_rejects_late_http_requests(component):
    mod = component("recording_catalog")
    api = fake_api([])
    catalogue = mod.RecordingCatalog(api)
    await catalogue.close()
    with pytest.raises(mod.RecordingError, match="camera_unavailable"):
        await catalogue.get(date(2026, 10, 30), "Asia/Bangkok")
    api.do.assert_not_called()


@pytest.mark.asyncio
async def test_camera_timezone_crosses_two_calendar_days(component):
    mod = component("recording_catalog")
    api = fake_api([])
    await mod.RecordingCatalog(api).get(date(2026, 10, 30), "UTC")
    assert [call.args[1]["search_video_utility"]["date"] for call in api.do.await_args_list] == ["20261030", "20261031"]


@pytest.mark.asyncio
async def test_duplicate_pages_and_error_are_not_empty(component):
    mod = component("recording_catalog")
    rows = [{"startTime": 1793351520 + i, "endTime": 1793351528 + i, "vedio_type": 27} for i in range(50)]
    api = fake_api(rows)
    catalogue = mod.RecordingCatalog(api)
    with pytest.raises(mod.RecordingError, match="pagination_stalled"):
        await catalogue.get(date(2026, 10, 30), "Asia/Bangkok")
    assert api.do.await_count == 2
    assert not catalogue._cache
    api.do.side_effect = component("api").VIGIError("offline")
    with pytest.raises(component("api").VIGIError, match="offline"):
        await catalogue.get(date(2026, 10, 30), "Asia/Bangkok")


@pytest.mark.asyncio
async def test_client_id_allocated_once_for_concurrent_users(component):
    api_mod = component("api")
    camera = api_mod.VIGICamera("unused.invalid", "test", "synthetic")
    camera.do = AsyncMock(return_value={"user_id": 42, "error_code": 0})
    assert await asyncio.gather(*(camera.get_client_id() for _ in range(12))) == [42] * 12
    camera.do.assert_awaited_once()


@pytest.mark.asyncio
async def test_rejected_id_renews_once_and_coalesces_catalogue_requests(component):
    api_mod = component("api")
    camera = api_mod.VIGICamera("unused.invalid", "test", "synthetic")
    camera._client_id = 5
    camera.get = AsyncMock(return_value={"basic":{"zone_id":"Asia/Bangkok"}})
    camera.do = AsyncMock(side_effect=[api_mod.VIGIError("invalid", code=-71103),
                                     {"user_id":8}, {"playback":{"search_video_results":[]}}])
    catalogue = component("recording_catalog").RecordingCatalog(camera)
    results = await asyncio.gather(*(catalogue.get(date(2026,11,1), "Asia/Bangkok") for _ in range(12)))
    assert all(r["segments"] == [] for r in results)
    assert camera.do.await_count == 3
    calls = camera.do.await_args_list
    assert calls[0].args[1]["search_video_utility"]["id"] == 5
    assert calls[1].args == ("system", {"get_user_id":None})
    assert calls[2].args[1]["search_video_utility"]["id"] == 8
    assert await camera.get_client_id() == 8
    assert camera._client_id_error is None
    await catalogue.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [-71101, -71102, -52405, -40401, None])
async def test_sd_search_does_not_renew_for_other_errors(component, code):
    mod = component("api")
    camera = mod.VIGICamera("unused.invalid", "test", "synthetic")
    camera._client_id = 5
    camera.do = AsyncMock(side_effect=mod.VIGIError("failure", code=code))
    async with camera.sd_lock:
        with pytest.raises(mod.VIGIError):
            await camera.sd_query("playback", "search_video_utility", {}, id_field="id")
    assert camera._client_id == 5
    camera.do.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["allocation", "retry"])
@pytest.mark.parametrize("failure", ["invalid", "timeout", "cancel", "capacity"])
async def test_failed_id_recovery_never_allocates_again_on_next_poll(component, phase, failure):
    mod = component("api")
    camera = mod.VIGICamera("unused.invalid", "test", "synthetic")
    camera._client_id = 5
    error = {"invalid":mod.VIGIError("invalid",code=-71103), "timeout":TimeoutError(),
             "cancel":asyncio.CancelledError(), "capacity":mod.VIGIError("capacity",code=-71101)}[failure]
    replies = [mod.VIGIError("invalid", code=-71103)]
    if phase == "retry":
        replies.append({"user_id":8})
    replies.append(error)
    camera.do = AsyncMock(side_effect=replies)
    async with camera.sd_lock:
        with pytest.raises(type(error)):
            await camera.sd_query("playback", "search_video_utility", {}, id_field="id")
        count = camera.do.await_count
        for _ in range(3):
            with pytest.raises(mod.VIGIError):
                await camera.sd_query("playback", "search_video_utility", {}, id_field="id")
    with pytest.raises(mod.VIGIError):
        await camera.get_client_id()  # Also blocks media starts with an unverified replacement.
    assert camera.do.await_count == count
    assert camera._client_id == (8 if phase == "retry" else None)


@pytest.mark.asyncio
async def test_sd_recovery_requires_lock_and_never_enters_during_playback(component):
    mod = component("api")
    camera = mod.VIGICamera("unused.invalid", "test", "synthetic")
    camera._client_id = 5
    camera.do = AsyncMock()
    with pytest.raises(RuntimeError, match="SD lock"):
        await camera.sd_query("playback", "search_video_utility", {}, id_field="id")
    manager = component("recording_manager").RecordingManager(camera,
        stream_factory=lambda *_: SimpleNamespace(stop=AsyncMock(return_value=False), guard=SimpleNamespace(actual_start=None)))
    lease = await manager.reserve("u", "viewer", 100, 110)
    with pytest.raises(component("recording_catalog").RecordingError, match="playback_busy"):
        await manager.catalog.get(date(2026,11,1), "Asia/Bangkok")
    assert await camera.get_event_images() == []
    camera.do.assert_not_awaited()
    await manager.stop("u", "viewer", lease)
    camera.get = AsyncMock(return_value={"basic": {"zone_id": "Asia/Bangkok"}})
    camera.do.return_value = {"playback": {"search_video_results": []}}
    result = await manager.catalog.get(date(2026,11,1), "Asia/Bangkok")
    assert result["segments"] == []
    assert camera._client_id == 5
    camera.do.assert_awaited_once()
    await manager.close()


@pytest.mark.asyncio
async def test_event_image_search_shares_recovered_id(component):
    mod = component("api")
    camera = mod.VIGICamera("unused.invalid", "test", "synthetic")
    camera._client_id = 5
    camera.do = AsyncMock(side_effect=[mod.VIGIError("invalid",code=-71103),{"user_id":8},{"media":{}}])
    assert await camera.get_event_images() == []
    assert camera.do.await_args_list[2].args[1]["get_media_list"]["user_id"] == 8
    assert await camera.get_client_id() == 8


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [{}, {"user_id": True}, {"user_id": "garbage"}, {"user_id": -1}])
async def test_client_id_never_falls_back_to_one(component, response):
    api_mod = component("api")
    camera = api_mod.VIGICamera("unused.invalid", "test", "synthetic")
    camera.do = AsyncMock(return_value=response)
    with pytest.raises(api_mod.VIGIError):
        await camera.get_client_id()
    with pytest.raises(api_mod.VIGIError):
        await camera.get_client_id()
    camera.do.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelled_client_allocation_is_not_retried(component):
    api_mod = component("api")
    camera = api_mod.VIGICamera("unused.invalid", "test", "synthetic")
    entered = asyncio.Event()
    async def allocate(*_):
        entered.set()
        await asyncio.Event().wait()
    camera.do = AsyncMock(side_effect=allocate)
    task = asyncio.create_task(camera.get_client_id())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(api_mod.VIGIClientIdError):
        await camera.get_client_id()
    camera.do.assert_awaited_once()


@pytest.mark.asyncio
async def test_auth_refresh_is_coalesced(component):
    api_mod = component("api")
    camera = api_mod.VIGICamera("unused.invalid", "test", "synthetic")
    camera._stok = "expired"
    async def authenticate():
        await asyncio.sleep(0)
        camera._stok = "fresh"
    camera._authenticate = AsyncMock(side_effect=authenticate)
    await asyncio.gather(*(camera._ensure_authenticated("expired") for _ in range(10)))
    camera._authenticate.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [False, True])
async def test_old_and_key2_login_variants(component, modern):
    camera = component("api").VIGICamera("unused.invalid", "synthetic-user", "synthetic-password")
    key = "key_2" if modern else "key"
    camera._post = AsyncMock(side_effect=[{"data": {"nonce": "nonce", key: "test%2Bkey"}}, {"stok": "synthetic-token"}])
    camera._encrypt_password = Mock(return_value="encrypted+/=")
    await camera.authenticate()
    camera._encrypt_password.assert_called_once_with("nonce", "test+key")
    login = camera._post.await_args_list[1].args[1]["login"]
    assert login["password"] == ("encrypted%2B%2F%3D" if modern else "encrypted+/=")
    assert (login.get("keyType") == "1") is modern


@pytest.mark.asyncio
async def test_authentication_refusal_does_not_poison_client_allocation(component):
    mod = component('api')
    camera = mod.VIGICamera('unused.invalid', 'user', 'pw')
    camera.do = AsyncMock(side_effect=[mod.VIGIAuthError('login rejected'), {'user_id': 8}])
    with pytest.raises(mod.VIGIAuthError):
        await camera.get_client_id()
    assert camera._client_id_error is None
    assert await camera.get_client_id() == 8
