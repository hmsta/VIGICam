"""Thumbnail pipeline tests use synthetic frames/API only."""
import asyncio
import ssl
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest


@pytest.mark.asyncio
async def test_thumbnail_connect_does_not_load_system_certificates(component, monkeypatch):
    mod = component("recording_thumbnail")
    blocked = MagicMock(side_effect=AssertionError("Blocking certificate-store access"))
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", blocked)
    monkeypatch.setattr(ssl.SSLContext, "set_default_verify_paths", blocked)
    reader = SimpleNamespace(readuntil=AsyncMock(return_value=b"HTTP/1.1 200 OK\r\n\r\n"))
    writer = SimpleNamespace(write=MagicMock(), drain=AsyncMock(),
                             transport=SimpleNamespace(abort=MagicMock()))
    connect = AsyncMock(return_value=(reader, writer))
    monkeypatch.setattr(mod.asyncio, "open_connection", connect)
    connection = mod.NativeThumbnailConnection(SimpleNamespace(_ip="camera"))
    try:
        await connection._connect()
        await connection._connect("Digest test")
        blocked.assert_not_called()
        for call in connect.await_args_list:
            assert call.args == ("camera", 8443)
            context = call.kwargs["ssl"]
            assert context.protocol == ssl.PROTOCOL_TLS_CLIENT
            assert not context.check_hostname
            assert context.verify_mode == ssl.CERT_NONE
        assert b"Authorization: Digest test\r\n" in writer.write.call_args.args[0]
    finally:
        await connection.close()


@pytest.mark.asyncio
async def test_thumbnail_cache_and_priority(component, monkeypatch):
    mod = component("recording_thumbnail")
    service = mod.ThumbnailService(lambda: "unused")
    service._load = AsyncMock(return_value=b"jpeg")
    manager = SimpleNamespace(state="idle", api=SimpleNamespace(sd_lock=asyncio.Lock()))
    segment = {"start":100,"end":120,"event":26}
    assert await service.get("a", manager, {}, segment) == b"jpeg"
    manager.state = "playing"
    assert await service.get("a", manager, {}, segment) == b"jpeg"
    with pytest.raises(mod.RecordingError, match="busy"):
        await service.get("a", manager, {}, {**segment,"start":101})
    service._load.assert_awaited_once()
    manager.state = "idle"
    async with service.playback_priority("a"):
        with pytest.raises(mod.RecordingError, match="busy"):
            await service.get("a", manager, {}, {**segment,"start":101})
    assert not service.priority
    await service.close_camera("a")
    assert not service.cache and service.bytes == 0


@pytest.mark.asyncio
async def test_playback_cancels_preview_and_releases_sd_lock(component):
    mod = component("recording_thumbnail")
    service = mod.ThumbnailService(lambda:"unused")
    entered = asyncio.Event()
    manager = SimpleNamespace(state="idle",api=SimpleNamespace(sd_lock=asyncio.Lock()))
    async def load(*_):
        async with manager.api.sd_lock:
            entered.set()
            await asyncio.Event().wait()
    service._load = load
    task = asyncio.create_task(service.get("a",manager,{},{"start":100,"end":120,"event":26}))
    await entered.wait()
    async with service.playback_priority("a"):
        assert not manager.api.sd_lock.locked()
        assert not service.jobs
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_thumbnail_cache_is_bounded_per_camera_and_globally(component):
    mod = component("recording_thumbnail")
    service = mod.ThumbnailService(lambda:"unused")
    service._load = AsyncMock(return_value=b"x" * (512 * 1024))
    manager = SimpleNamespace(state="idle",api=SimpleNamespace(sd_lock=asyncio.Lock()))
    for i in range(130):
        await service.get("a",manager,{},{"start":i+1,"end":i+2,"event":26})
    assert service.bytes <= 32 * 1024 * 1024
    assert len(service.cache) == 64
    service._load.return_value=b"x"
    for i in range(200):
        await service.get("b",manager,{},{"start":i+1,"end":i+2,"event":26})
    assert sum(k[0]=="b" for k in service.cache)==128


@pytest.mark.asyncio
async def test_metadata_uses_video_partition_and_existing_client_path(component, monkeypatch):
    mod = component("recording_thumbnail")
    api = SimpleNamespace(sd_lock=asyncio.Lock(),sd_query=AsyncMock(return_value={
        "media":{"file_id":["file"],"start_time":["105"],"event_type":[27]}}))
    manager = SimpleNamespace(state="idle",api=api)
    connection = SimpleNamespace(fetch=AsyncMock(return_value=b"h264"),close=AsyncMock())
    monkeypatch.setattr(mod,"NativeThumbnailConnection",lambda _:connection)
    monkeypatch.setattr(mod,"decode_thumbnail",AsyncMock(return_value=b"jpeg"))
    service = mod.ThumbnailService(lambda:"ffmpeg")
    catalog = {"date":"2026-11-27","start":90,"end":200}
    assert await service.get("a",manager,catalog,{"start":100,"end":120,"event":26})==b"jpeg"
    assert api.sd_query.await_args.args[2]["media_type"]==[1]
    assert api.sd_query.await_args.kwargs["id_field"]=="user_id"
    connection.fetch.assert_awaited_once_with({"file":"file","time":105,"event":27})
    assert not api.sd_lock.locked()
    await service.close_camera("a")
    connection.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_timeout_never_leaves_preview_lock_or_queue(component, monkeypatch):
    mod = component("recording_thumbnail")
    api = SimpleNamespace(sd_lock=asyncio.Lock(),sd_query=AsyncMock(side_effect=TimeoutError()))
    manager = SimpleNamespace(state="idle",api=api)
    service = mod.ThumbnailService(lambda:"unused")
    with pytest.raises(TimeoutError):
        await service.get("a",manager,{"date":"x","start":1,"end":200},{"start":100,"end":120,"event":26})
    assert not api.sd_lock.locked()
    assert not service.jobs
    service._load=AsyncMock(return_value=b"jpeg")
    assert await service.get("a",manager,{},{"start":100,"end":120,"event":26})==b"jpeg"


def test_event_metadata_is_additive_and_preserves_unknown_types(component):
    mod=component("recording_thumbnail")
    s={"start":100,"end":120,"event":26}
    enriched=mod.event_metadata(s)
    assert all(enriched[k]==v for k,v in s.items())
    assert enriched["label"]=="Person" and enriched["category"]=="person"
    assert mod.event_metadata({**s,"event":999})["category"]=="other"
    assert mod.event_id(s)==mod.event_id(dict(s))
    assert mod.DOWNLOAD_TYPES[26]==21 and mod.DOWNLOAD_TYPES[27]==22
