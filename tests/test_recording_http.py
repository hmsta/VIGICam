"""HA boundary tests with explicit stubs; not a Home Assistant boot test."""
import asyncio
from dataclasses import dataclass
import json
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import ClientSession, ClientPayloadError, web
import pytest


@pytest.fixture
def http_module(component, monkeypatch):
    def module(name, **attrs):
        mod = ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)
        return mod

    class View:
        requires_auth = True
        @staticmethod
        def json(data, status_code=200, headers=None):
            return web.json_response(data, status=status_code, headers=headers)

    @dataclass
    class StaticPath:
        url_path: str
        path: str
        cache_headers: bool

    module("homeassistant.auth.permissions.const", POLICY_READ="read")
    module("homeassistant.components.http", HomeAssistantView=View, StaticPathConfig=StaticPath)
    module("homeassistant.const", EVENT_HOMEASSISTANT_STOP="stop")
    er = module("homeassistant.helpers.entity_registry", async_get=lambda hass: hass.entities,
                async_entries_for_config_entry=lambda entries, eid: [e for e in entries if e.config_entry_id == eid])
    module("homeassistant.helpers", entity_registry=er)
    return component("recording_http")


def make_hass():
    return SimpleNamespace(entities=[], data={}, config=SimpleNamespace(time_zone="Asia/Bangkok"),
                           http=SimpleNamespace(async_register_static_paths=AsyncMock(), register_view=lambda _: None),
                           bus=SimpleNamespace(async_listen_once=lambda *_: None))


def test_permissions_follow_camera_entity(http_module):
    hass = make_hass()
    hass.entities = [SimpleNamespace(domain="camera", entity_id="camera.allowed", config_entry_id="a", disabled_by=None),
                     SimpleNamespace(domain="camera", entity_id="camera.denied", config_entry_id="b", disabled_by=None)]
    user = SimpleNamespace(id="user", is_admin=False, permissions=SimpleNamespace(check_entity=lambda eid, _: eid == "camera.allowed"))
    assert http_module.can_view(hass, user, "a")
    assert not http_module.can_view(hass, user, "b")
    assert not http_module.can_view(hass, None, "a")
    assert http_module.RecordingViews.requires_auth
    assert http_module.RecordingStreamView.requires_auth
    assert http_module.RecordingDownloadView.requires_auth


@pytest.mark.asyncio
async def test_registry_keeps_client_id_but_not_uncertain_release_across_reload(http_module):
    hass = make_hass()
    registry = http_module.RecordingRegistry(hass)
    entry = SimpleNamespace(entry_id="one", options={"enable_recordings": True})
    api = SimpleNamespace(_ip="unused.invalid", _client_id=18, sd_lock=asyncio.Lock())
    info = {"mac": "AA:BB:CC:DD:EE:FF"}
    await registry.attach(entry, api, info)
    manager = registry.managers["one"]
    manager.stream_factory = lambda *_: SimpleNamespace(stop=AsyncMock(return_value=False))
    await manager.reserve("u", "v", 100, 110)
    await registry.detach("one")

    entry.options["enable_recordings"] = False
    new_api = SimpleNamespace(_ip="unused.invalid", _client_id=None, sd_lock=asyncio.Lock())
    await registry.attach(entry, new_api, info)
    assert new_api._client_id == 18
    assert not new_api.sd_lock.locked()
    assert registry.managers["one"].state == "idle"
    assert "one" not in registry.enabled
    duplicate = SimpleNamespace(entry_id="duplicate", options={"enable_recordings": True})
    with pytest.raises(http_module.RecordingError, match="duplicate_physical_camera"):
        await registry.attach(duplicate, api, info)
    await registry.detach("one")


@pytest.mark.asyncio
async def test_failed_id_recovery_survives_entry_reload(http_module, component):
    mod = component("api")
    registry = http_module.RecordingRegistry(make_hass())
    entry = SimpleNamespace(entry_id="one", options={"enable_recordings":True})
    api = mod.VIGICamera("unused.invalid", "test", "synthetic")
    api._client_id = 8
    api._client_id_error = mod.VIGIClientRecoveryError("Failed retry")
    await registry.attach(entry, api, {"mac":"AABB"})
    await registry.detach("one")
    replacement = mod.VIGICamera("unused.invalid", "test", "synthetic")
    replacement.do = AsyncMock()
    await registry.attach(entry, replacement, {"mac":"AABB"})
    assert replacement._client_id == 8
    with pytest.raises(mod.VIGIClientRecoveryError):
        await replacement.get_client_id()
    replacement.do.assert_not_awaited()
    await registry.detach("one")


@pytest.mark.asyncio
async def test_camera_identity_reserved_until_detach_finishes(http_module):
    registry = http_module.RecordingRegistry(make_hass())
    entry = SimpleNamespace(entry_id="old", options={"enable_recordings": True})
    api = SimpleNamespace(_ip="unused.invalid", _client_id=18, sd_lock=asyncio.Lock())
    info = {"mac": "AA:BB:CC:DD:EE:FF"}
    await registry.attach(entry, api, info)
    entered, finish = asyncio.Event(), asyncio.Event()
    manager = registry.managers["old"]
    async def close():
        entered.set()
        await finish.wait()
        raise TimeoutError("cleanup interrupted")
    manager.close = close
    task = asyncio.create_task(registry.detach("old"))
    await entered.wait()
    try:
        replacement = SimpleNamespace(entry_id="new", options={"enable_recordings": True})
        with pytest.raises(http_module.RecordingError, match="duplicate_physical_camera"):
            await registry.attach(replacement, api, info)
    finally:
        finish.set()
        with pytest.raises(TimeoutError):
            await task
    await registry.attach(replacement, api, info)
    assert registry.managers["new"].state == "idle"
    await registry.detach("new")


class Request(dict):
    def __init__(self, user, body):
        super().__init__(hass_user=user)
        self.body = body
    async def json(self):
        return self.body


@pytest.mark.asyncio
async def test_start_bounds_come_from_catalogue_not_browser(http_module):
    hass = make_hass()
    user = SimpleNamespace(id="u", is_admin=True)
    manager = SimpleNamespace(catalog=SimpleNamespace(get=AsyncMock(return_value={
        "start": 90, "end": 200, "segments": [{"start": 100, "end": 110}],
    })), reserve=AsyncMock(return_value="opaque-lease"))
    registry = SimpleNamespace(managers={"a": manager}, enabled={"a"})
    view = http_module.RecordingViews(hass, registry)
    body = {"action": "start", "viewer": "browser-viewer-01", "start": 100, "end": 99999, "date": "2026-10-30"}
    response = await view.post(Request(user, body), "a")
    assert response.status == 200
    assert json.loads(response.text)["end"] == 110
    manager.reserve.assert_awaited_once_with("u", "browser-viewer-01", 100, 110, earliest_start=100, speed=1)
    body["start"] = 150
    response = await view.post(Request(user, body), "a")
    assert response.status == 503
    assert json.loads(response.text)["error"] == "no_recording"
    assert manager.reserve.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('action,earliest', [('start', 1796619689), ('download', 1796619694)])
async def test_adjacent_events_allow_playback_leadin_without_merging_clips(http_module, action, earliest):
    manager = SimpleNamespace(catalog=SimpleNamespace(get=AsyncMock(return_value={
        'start': 1796576400, 'end': 1796662800,
        'segments': [{'start': 1796619672, 'end': 1796619694, 'event': 26},
                     {'start': 1796619694, 'end': 1796619712, 'event': 26},
                     {'start': 1796619712, 'end': 1796619730, 'event': 26}],
    })), reserve=AsyncMock(return_value='lease'))
    view = http_module.RecordingViews(make_hass(), SimpleNamespace(managers={'a': manager}, enabled={'a'}))
    body = {'action': action, 'viewer': 'browser-viewer-01', 'date': '2026-12-07', 'start': 1796619694}
    response = await view.post(Request(SimpleNamespace(id='u', is_admin=True), body), 'a')
    assert response.status == 200
    assert json.loads(response.text)['end'] == 1796619712
    options = {'speed': 1} if action == 'start' else {'download': True}
    manager.reserve.assert_awaited_once_with('u', 'browser-viewer-01', 1796619694, 1796619712,
                                           earliest_start=earliest, **options)


@pytest.mark.asyncio
async def test_native_speed_validation_and_propagation(http_module):
    manager = SimpleNamespace(catalog=SimpleNamespace(get=AsyncMock(return_value={
        "start":90,"end":200,"segments":[{"start":100,"end":180}]})),
        reserve=AsyncMock(return_value="lease"))
    view = http_module.RecordingViews(make_hass(), SimpleNamespace(managers={"a":manager},enabled={"a"}))
    body = {"action":"start","viewer":"browser-viewer-01","date":"2026-11-01","start":100}
    user = SimpleNamespace(id="u",is_admin=True)
    for invalid in (True, "4", 0, 1.5, 8, 16, None):
        response = await view.post(Request(user,{**body,"speed":invalid}),"a")
        assert response.status == 400
    manager.reserve.assert_not_awaited()
    for speed in (1,2,4):
        response = await view.post(Request(user,{**body,"speed":speed}),"a")
        assert json.loads(response.text)["speed"] == speed
        assert manager.reserve.await_args.kwargs["speed"] == speed


@pytest.mark.asyncio
async def test_download_selects_full_server_segment_at_normal_speed(http_module):
    manager = SimpleNamespace(catalog=SimpleNamespace(get=AsyncMock(return_value={
        "start":90,"end":200,"segments":[{"start":100,"end":180}]})),
        reserve=AsyncMock(return_value="lease"))
    view = http_module.RecordingViews(make_hass(), SimpleNamespace(managers={"a":manager},enabled={"a"}))
    user = SimpleNamespace(id="u", is_admin=True)
    body = {"action":"download","viewer":"browser-viewer-01","date":"2026-11-01","start":150,"end":9999}
    response = await view.post(Request(user, body), "a")
    result = json.loads(response.text)
    assert result == {"lease":"lease","start":100,"end":180,"filename":"vigi-100-180.ts"}
    manager.reserve.assert_awaited_once_with("u", "browser-viewer-01", 100, 180, earliest_start=100, download=True)
    response = await view.post(Request(user, {**body,"speed":4}), "a")
    assert response.status == 400
    response = await view.post(Request(user, {**body,"start":190}), "a")
    assert json.loads(response.text)["error"] == "no_recording"
    assert manager.reserve.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("complete,confirmed", [(True, True), (False, True), (True, False)])
async def test_download_http_success_or_truncated_transfer(http_module, complete, confirmed):
    class Stream:
        guard = SimpleNamespace(actual_start=100, start=100, end=110, last=109 if complete else 103)
        async def start(self):
            pass
        async def chunks(self):
            yield b"recorded TS bytes"
        async def stop(self):
            return confirmed
    manager = http_module.RecordingManager(SimpleNamespace(sd_lock=asyncio.Lock()), stream_factory=lambda *_: Stream())
    lease = await manager.reserve("user", "lab-viewer", 100, 110, download=True)
    registry = SimpleNamespace(managers={"a":manager}, enabled={"a"})
    view = http_module.RecordingDownloadView(make_hass(), registry)
    stream_view = http_module.RecordingStreamView(make_hass(), registry)
    async def handler(request):
        request["hass_user"] = SimpleNamespace(id="user", is_admin=True)
        return await (stream_view if request.path == "/stream" else view).get(request, "a")
    app = web.Application()
    app.router.add_get("/{path}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        async with ClientSession() as session:
            base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
            headers = {"X-VIGI-Viewer":"lab-viewer", "X-VIGI-Lease":lease}
            async with session.get(base + "/download", headers={**headers,"X-VIGI-Lease":"wrong"}) as response:
                assert response.status != 200
            async with session.get(base + "/stream", headers=headers) as response:
                assert response.status == 400
            async with session.get(base + "/download", headers=headers) as response:
                assert response.headers["Content-Disposition"] == 'attachment; filename="vigi-100-110.ts"'
                assert response.headers["Cache-Control"] == "no-store"
                if complete:
                    assert await response.read() == b"recorded TS bytes"
                else:
                    with pytest.raises(ClientPayloadError):
                        await response.read()
            assert manager.state == "idle"
            assert not manager.api.sd_lock.locked()
    finally:
        await manager.close()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_explicit_stop_finishes_http_body_cleanly(http_module):
    class Stream:
        guard = SimpleNamespace(actual_start=100)
        async def start(self):
            pass
        async def chunks(self):
            yield b"synthetic-media"
            await asyncio.Event().wait()
        async def stop(self):
            return True
    api = SimpleNamespace(sd_lock=asyncio.Lock())
    manager = http_module.RecordingManager(api, stream_factory=lambda *_: Stream())
    lease = await manager.reserve("user", "lab-viewer", 100, 110)
    hass = make_hass()
    view = http_module.RecordingStreamView(hass, SimpleNamespace(managers={"a":manager}, enabled={"a"}))
    async def handler(request):
        request["hass_user"] = SimpleNamespace(id="user", is_admin=True)
        return await view.get(request, "a")
    app = web.Application()
    app.router.add_get("/stream", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        async with ClientSession() as session:
            port = site._server.sockets[0].getsockname()[1]
            async with session.get(f"http://127.0.0.1:{port}/stream", headers={"X-VIGI-Viewer":"lab-viewer", "X-VIGI-Lease":lease}) as response:
                assert await response.content.readexactly(15) == b"synthetic-media"
                assert (await manager.stop("user", "lab-viewer", lease))["state"] == "idle"
                assert await response.read() == b""
    finally:
        await manager.close()
        await runner.cleanup()

@pytest.mark.asyncio
async def test_thumbnail_requires_camera_permission_and_catalogue_event(http_module):
    from multidict import MultiDict
    hass = make_hass()
    segment = {"start":100,"end":120,"event":26}
    manager = SimpleNamespace(catalog=SimpleNamespace(get=AsyncMock(return_value={
        "date":"2026-11-27","start":90,"end":200,"segments":[segment]})))
    service = SimpleNamespace(get=AsyncMock(return_value=b"jpeg"))
    registry = SimpleNamespace(managers={"a":manager},enabled={"a"},thumbnails=service)
    view = http_module.RecordingThumbnailView(hass,registry)
    request = Request(SimpleNamespace(id="u",is_admin=False,permissions=SimpleNamespace(check_entity=lambda *_:False)),{})
    request.query = MultiDict({"date":"2026-11-27","event":http_module.event_id(segment)})
    with pytest.raises(web.HTTPForbidden):
        await view.get(request,"a")
    service.get.assert_not_awaited()
    request["hass_user"]=SimpleNamespace(id="u",is_admin=True)
    request.query["event"]="0"*24
    with pytest.raises(web.HTTPNotFound):
        await view.get(request,"a")
    service.get.assert_not_awaited()
    request.query["event"]=http_module.event_id(segment)
    result=await view.get(request,"a")
    assert result.body==b"jpeg" and result.content_type=="image/jpeg"
    assert result.headers["Cache-Control"]=="no-store"
    service.get.assert_awaited_once()
    request.query["event"]="../anything"
    assert (await view.get(request,"a")).status==400
