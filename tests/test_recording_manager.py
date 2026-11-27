import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


def setup_manager(component, *, confirmed=True):
    module = component("recording_manager")
    stream = SimpleNamespace(start=AsyncMock(), stop=AsyncMock(return_value=confirmed),
                             guard=SimpleNamespace(actual_start=None))
    manager = module.RecordingManager(SimpleNamespace(sd_lock=asyncio.Lock()), stream_factory=lambda *_: stream)
    return module, manager, stream


@pytest.mark.asyncio
@pytest.mark.parametrize("complete,confirmed", [(True, True), (False, True), (True, False)])
async def test_download_releases_without_waiting_for_browser_buffer(component, complete, confirmed):
    mod, manager, stream = setup_manager(component, confirmed=confirmed)
    stream.guard = SimpleNamespace(actual_start=100, start=100, end=124, last=123 if complete else 110)
    async def chunks():
        yield b"original video"
    stream.chunks = chunks
    lease = await manager.reserve("u", "a", 100, 124, download=True)
    with pytest.raises(mod.RecordingError, match="playback_busy"):
        await manager.reserve("other", "tab", 100, 124)
    async def read():
        return [part async for part in manager.chunks("u", "a", lease)]
    if complete:
        assert await asyncio.create_task(read()) == [b"original video"]
    else:
        with pytest.raises(mod.RecordingError, match="incomplete_download"):
            await asyncio.create_task(read())
    assert manager.state == "idle"
    assert not manager.api.sd_lock.locked()
    assert manager.release_confirmed is confirmed
    stream.stop.assert_awaited_once()
    await manager.stop("u", "a", lease)
    stream.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_download_rejects_fast_mode_before_allocating(component):
    _, manager, stream = setup_manager(component)
    with pytest.raises(ValueError, match="normal-speed"):
        await manager.reserve("u", "a", 100, 124, download=True, speed=4)
    assert manager.state == "idle"
    assert not manager.api.sd_lock.locked()
    stream.start.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_owner_and_one_attachment(component):
    mod, manager, stream = setup_manager(component)
    entered = asyncio.Event()
    async def chunks():
        entered.set()
        yield b"synthetic"
        await asyncio.Event().wait()
    stream.chunks = chunks
    lease = await manager.reserve("user", "tab-a", 100, 110)
    with pytest.raises(mod.RecordingError, match="playback_busy"):
        await manager.reserve("user", "tab-b", 100, 110)
    with pytest.raises(mod.RecordingError, match="not_playback_owner"):
        await manager.stop("other", "tab-a", lease)
    iterator = manager.chunks("user", "tab-a", lease)
    assert await anext(iterator) == b"synthetic"
    duplicate = manager.chunks("user", "tab-a", lease)
    with pytest.raises(mod.RecordingError, match="already_attached"):
        await anext(duplicate)
    await iterator.aclose()
    assert manager.state == "idle"
    assert not manager.api.sd_lock.locked()
    stream.start.assert_awaited_once()
    stream.stop.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("confirmed", [True, False])
async def test_finished_delivery_retains_viewer_lease_until_buffer_played(component, confirmed):
    mod, manager, stream = setup_manager(component, confirmed=confirmed)
    async def chunks():
        yield b"buffered clip"
    stream.chunks = chunks
    lease = await manager.reserve("u", "a", 100, 124)
    # Read in a separate task, like the HTTP streaming handler.
    async def read():
        return [part async for part in manager.chunks("u", "a", lease)]
    assert await asyncio.create_task(read()) == [b"buffered clip"]
    assert manager.state == "buffered"
    assert manager.api.sd_lock.locked()
    stream.stop.assert_awaited_once()
    assert manager.heartbeat("u", "a", lease)["state"] == "buffered"
    with pytest.raises(mod.RecordingError, match="playback_busy"):
        await manager.reserve("u", "b", 100, 124)
    await manager.stop("u", "a", lease)
    assert manager.state == "idle"
    assert not manager.api.sd_lock.locked()
    stream.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_pause_while_finishing_delivery_stops_transport_once(component):
    _, manager, stream = setup_manager(component)
    entered, finish = asyncio.Event(), asyncio.Event()
    async def chunks():
        yield b"clip"
    async def stop():
        entered.set()
        await finish.wait()
        return True
    stream.chunks, stream.stop.side_effect = chunks, stop
    lease = await manager.reserve("u", "a", 100, 110)
    async def read():
        return [part async for part in manager.chunks("u", "a", lease)]
    reader = asyncio.create_task(read())
    await entered.wait()
    pause = asyncio.create_task(manager.stop("u", "a", lease))
    await asyncio.sleep(0)
    finish.set()
    await asyncio.gather(reader, pause)
    assert manager.state == "idle"
    stream.stop.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_error", [None, TimeoutError(), ConnectionError()])
async def test_unconfirmed_stop_allows_new_attempts(component, stop_error):
    mod, manager, stream = setup_manager(component, confirmed=False)
    stream.stop.side_effect = stop_error
    manager.api._client_id = 18
    lease = await manager.reserve("u", "a", 100, 110)
    result = await manager.stop("u", "a", lease)
    assert result["state"] == "idle"
    assert result["reason"] is None
    assert result["release_confirmed"] is False
    assert not manager.api.sd_lock.locked()
    replacement = SimpleNamespace(start=AsyncMock(side_effect=mod.RecordingError("playback_busy")),
        stop=AsyncMock(return_value=False), guard=SimpleNamespace(actual_start=None))
    manager.stream_factory = lambda *_: replacement
    new_lease = await manager.reserve("u", "b", 100, 110)
    with pytest.raises(mod.RecordingError, match="not_playback_owner"):
        await manager.stop("u", "a", lease)
    # The camera, not an earlier local timeout, decides whether it is busy.
    with pytest.raises(mod.RecordingError, match="playback_busy"):
        await anext(manager.chunks("u", "b", new_lease))
    assert manager.state == "idle"
    assert not manager.api.sd_lock.locked()
    assert manager.api._client_id == 18
    stream.stop.assert_awaited_once()
    replacement.start.assert_awaited_once()
    await manager.close()


@pytest.mark.asyncio
async def test_cancelled_http_stop_keeps_cleanup_alive(component):
    _, manager, stream = setup_manager(component)
    entered, finish = asyncio.Event(), asyncio.Event()
    async def stop():
        entered.set()
        await finish.wait()
        return True
    stream.stop.side_effect = stop
    lease = await manager.reserve("u", "a", 100, 110)
    task = asyncio.create_task(manager.stop("u", "a", lease))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert manager.api.sd_lock.locked()
    finish.set()
    await manager._cleanup
    assert manager.state == "idle"
    stream.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_expired_unattached_lease_is_released(component):
    _, manager, stream = setup_manager(component)
    await manager.reserve("u", "a", 100, 110)
    manager.deadline = 0
    await manager._expire()
    assert manager.state == "idle"
    stream.start.assert_not_called()
    stream.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_different_cameras_can_play_independently(component):
    _, first, _ = setup_manager(component)
    _, second, _ = setup_manager(component)
    await first.reserve("u", "a", 100, 110)
    await second.reserve("u", "a", 100, 110)
    await asyncio.gather(first.close(), second.close())
    assert first.state == second.state == "idle"


@pytest.mark.asyncio
async def test_old_stream_finalizer_cannot_release_replacement(component):
    _, manager, old_stream = setup_manager(component)
    async def chunks():
        yield b"old media"
    old_stream.chunks = chunks
    old_lease = await manager.reserve("u", "a", 100, 110)
    old_iterator = manager.chunks("u", "a", old_lease)
    # The old HTTP consumer can remain suspended after its last write.
    await asyncio.create_task(anext(old_iterator))
    await manager.stop("u", "a", old_lease)
    replacement = SimpleNamespace(stop=AsyncMock(return_value=True), guard=SimpleNamespace(actual_start=None))
    manager.stream_factory = lambda *_: replacement
    new_lease = await manager.reserve("u", "b", 200, 210)
    await old_iterator.aclose()
    try:
        assert manager.state == "reserved"
        assert manager.lease == new_lease
        replacement.stop.assert_not_called()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_unicode_lease_is_denied_cleanly(component):
    mod, manager, _ = setup_manager(component)
    await manager.reserve("u", "a", 100, 110)
    try:
        with pytest.raises(mod.RecordingError, match="not_playback_owner"):
            manager.heartbeat("u", "a", "\u00e9")
    finally:
        await manager.close()
