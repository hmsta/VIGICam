import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
from aiohttp import web
import pytest


def packet(stamp=None):
    if stamp is None:
        return b"\x47\x01\x00\x10" + bytes(184)
    return b"\x47\x1f\xff\x10" + stamp.to_bytes(4, "big") + b"XFIT" + bytes(176)


def test_timestamp_guard_handles_split_packets_and_rejects_skipped_clip(component):
    mod = component("recording_stream")
    guard = mod.TimestampGuard(100, 110)
    data = packet() + packet(100) + packet()
    assert guard.feed(data[:200]) == b""
    assert guard.feed(data[200:]) == data
    assert guard.actual_start == 100
    assert guard.feed(packet(110) + packet()) == b""
    assert guard.ended
    with pytest.raises(mod.RecordingError, match="time_mismatch"):
        mod.TimestampGuard(100, 102).feed(packet(900))


def test_no_timestamp_is_bounded_and_rejected(component):
    mod = component("recording_stream")
    with pytest.raises(mod.RecordingError, match="timestamp_missing"):
        mod.TimestampGuard(100, 110).feed(packet() * 6000)


def test_adjacent_camera_keyframe_is_accepted_but_gap_and_unrelated_clip_are_rejected(component, caplog):
    mod = component('recording_stream')
    catalog = component('recording_catalog')
    segments = [{'start': 1796619672, 'end': 1796619694}, {'start': 1796619694, 'end': 1796619712}]
    earliest = catalog.playback_earliest_start(segments, 1796619694)
    guard = mod.TimestampGuard(1796619694, 1796619712, earliest_start=earliest)
    guard.feed(packet(1796619692))
    assert guard.actual_start == 1796619692
    for stamp in (1796619688, 1796619712):
        with pytest.raises(mod.RecordingError, match='recording_time_mismatch'):
            mod.TimestampGuard(1796619694, 1796619712, earliest_start=earliest).feed(packet(stamp))
    assert 'requested=1796619694 returned=1796619688 earliest=1796619689' in caplog.text
    segments[0]['end'] -= 1  # Real gap must not allow lead-in from another event.
    earliest = catalog.playback_earliest_start(segments, 1796619694)
    with pytest.raises(mod.RecordingError, match='recording_time_mismatch'):
        mod.TimestampGuard(1796619694, 1796619712, earliest_start=earliest).feed(packet(1796619692))
    with pytest.raises(mod.RecordingError, match='recording_time_mismatch'):
        guard.feed(packet(1796619691))
    assert 'previous=1796619692 returned=1796619691' in caplog.text


def test_fast_seek_accepts_bounded_preroll_inside_the_selected_recording(component):
    mod = component('recording_stream')
    guard = mod.TimestampGuard(109, 130, earliest_start=104, speed=4)
    guard.feed(packet(106))
    assert guard.actual_start == 106
    for stamp in (103, 111):
        with pytest.raises(mod.RecordingError, match='recording_time_mismatch'):
            mod.TimestampGuard(109, 130, earliest_start=104, speed=4).feed(packet(stamp))


@pytest.mark.parametrize("stamp", [0, 539910, 2**33 - 90])
def test_fast_missing_pts_repair_preserves_video_payload(component, stamp):
    mod = component("recording_stream")
    pcr = bytes((stamp >> 25, (stamp >> 17) & 255, (stamp >> 9) & 255,
                 (stamp >> 1) & 255, ((stamp & 1) << 7) | 0x7E, 0))
    payload = bytes(range(167))
    source = b"\x47\x40\x44\x35\x07\x50" + pcr + b"\x00\x00\x01\xe0\x00\x00\x80\x00\x00" + payload
    assert len(source) == 188
    result = mod.repair_fast_timestamp(source)
    assert len(result) == 188 and result[:4] == source[:4]
    assert result[4:7] == b"\x02\x40\xff"  # Random access preserved; PCR space reclaimed.
    pes = result[7:]
    assert pes[7:9] == b"\x80\x05"
    p = pes[9:14]
    decoded = ((p[0] & 14) << 29) | (p[1] << 22) | ((p[2] & 254) << 14) | (p[3] << 7) | (p[4] >> 1)
    assert decoded == stamp
    assert pes[14:] == payload
    assert mod.repair_fast_timestamp(result) == result
    normal = mod.TimestampGuard(100,110)
    assert normal.feed(packet(100) + source) == packet(100) + source


def test_seek_preroll_stays_inside_validated_segment(component):
    mod = component("recording_stream")
    guard = mod.TimestampGuard(105, 110, earliest_start=100)
    assert guard.feed(packet(104)) == packet(104)
    assert guard.actual_start == 104
    sparse = mod.TimestampGuard(114, 130, earliest_start=109)
    sparse.feed(packet(111))  # Camera returned a keyframe three seconds before resume.
    assert sparse.actual_start == 111
    for target, earliest, returned in [(105, 100, 99), (109, 100, 103), (105, 105, 104), (105, 100, 900)]:
        with pytest.raises(mod.RecordingError, match="time_mismatch"):
            mod.TimestampGuard(target, 110, earliest_start=earliest).feed(packet(returned))


def test_multipart_split_and_coalesced_frames(component):
    mod = component("recording_stream")
    body = b"synthetic"
    frame = mod.BOUNDARY + b"Content-Type: video/mp2t\r\nContent-Length: 9\r\n\r\n" + body
    parser = mod.MultipartReader()
    assert parser.feed(frame[:12]) == []
    assert [data for _, data in parser.feed(frame[12:] + frame)] == [body, body]
    with pytest.raises(mod.RecordingError, match="headers"):
        mod.MultipartReader().feed(mod.BOUNDARY + b"Content-Length: -1\r\n\r\n")


class FakeSocket:
    def __init__(self, module, *, acknowledge=True):
        self.module = module
        self.acknowledge = acknowledge
        self.messages = asyncio.Queue()
        self.sent = []
        self.handshake = iter([
            {"params": {"event_type": "websocket_authenticate", "realm": "synthetic", "nonce": "nonce", "qop": "auth"}},
            {"type": "response", "params": {"error_code": 0}},
        ])
        self.closed = False
    async def receive_json(self):
        return next(self.handshake)
    async def send_json(self, data):
        self.sent.append(data)
    async def send_str(self, text):
        message = json.loads(text.split("\r\n\r\n", 1)[1])
        self.sent.append(message)
        if message["type"] != "request":
            return
        if "stop" in message["params"] and not self.acknowledge:
            await self.messages.put(SimpleNamespace(type=aiohttp.WSMsgType.ERROR, data=None))
            return
        body = json.dumps({"type": "response", "seq": message["seq"], "params": {"error_code": 0, "session_id": "synthetic-session"}}).encode()
        data = self.module.BOUNDARY + f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body
        await self.messages.put(SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=data))
    def __aiter__(self):
        return self
    async def __anext__(self):
        return await self.messages.get()
    async def close(self):
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize("acknowledge", [True, False])
@pytest.mark.parametrize("speed", [1, 2, 4])
async def test_digest_start_and_matching_stop_ack(component, acknowledge, speed):
    mod = component("recording_stream")
    socket = FakeSocket(mod, acknowledge=acknowledge)
    session = SimpleNamespace(ws_connect=AsyncMock(return_value=socket))
    api = SimpleNamespace(_ip="unused.invalid", _username="synthetic", _password="synthetic",
                          get_client_id=AsyncMock(return_value=17), _get_session=lambda: session)
    stream = mod.CameraRecordingStream(api, 100, 110, speed=speed)
    await stream.start()
    assert socket.sent[1]["params"]["playback"]["client_id"] == 17
    assert socket.sent[1]["params"]["playback"]["scale"] == f"{speed}/1"
    assert "synthetic" not in socket.sent[0]["params"]["authenticate"]["response"]
    assert await stream.stop() is acknowledge
    assert socket.closed
    assert socket.sent[-1]["params"] == {"method": "do", "stop": "null"}


@pytest.mark.asyncio
async def test_malformed_start_response_does_not_prove_release(component):
    mod = component("recording_stream")
    socket = FakeSocket(mod)
    api = SimpleNamespace(_ip="unused.invalid", _username="synthetic", _password="synthetic",
                          get_client_id=AsyncMock(return_value=17),
                          _get_session=lambda: SimpleNamespace(ws_connect=AsyncMock(return_value=socket)))
    stream = mod.CameraRecordingStream(api, 100, 110)
    stream._command = AsyncMock(return_value={})
    try:
        with pytest.raises(mod.RecordingError):
            await stream.start()
        assert stream.start_sent, "A missing error_code is not an explicit refusal"
    finally:
        await stream.stop()


@pytest.mark.asyncio
async def test_backpressure_bounds_media_and_wakes_for_stop_ack(component):
    mod = component("recording_stream")
    socket = FakeSocket(mod)
    api = SimpleNamespace(_ip="unused.invalid", _username="synthetic", _password="synthetic",
                          get_client_id=AsyncMock(return_value=17),
                          _get_session=lambda: SimpleNamespace(ws_connect=AsyncMock(return_value=socket)))
    stream = mod.CameraRecordingStream(api, 100, 110)
    await stream.start()
    data = mod.BOUNDARY + b"Content-Type: video/mp2t\r\nContent-Length: 188\r\n\r\n" + packet(100)
    for _ in range(10):
        await socket.messages.put(SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=data))
    await asyncio.sleep(0)
    try:
        assert not stream.reader.done()
        assert stream._media.qsize() == 8
        assert stream._error is None
        assert not socket.messages.empty(), "Producer must stop reading until consumer catches up"
    finally:
        confirmed = await stream.stop()
    assert confirmed


@pytest.mark.parametrize("speed", [True, 0, -1, 8, 16, 1.5, "4", None])
def test_unsupported_native_speed_rejected_before_connection(component, speed):
    with pytest.raises(ValueError):
        component("recording_stream").CameraRecordingStream(None, 100, 110, speed=speed)


@pytest.mark.asyncio
async def test_fast_relay_is_paced_in_playback_time(component, monkeypatch):
    mod = component("recording_stream")
    stream = mod.CameraRecordingStream(None, 100, 200, speed=4)
    stream.reader = SimpleNamespace(done=lambda: False)
    stream._media.put_nowait(({}, packet(100)))
    stream._media.put_nowait(({}, packet(140)))
    stream._media.put_nowait(({}, packet(160) + packet(1000)))
    sleeps = []
    async def sleep(delay):
        sleeps.append(delay)
    monkeypatch.setattr(mod.asyncio, "sleep", sleep)
    chunks = stream.chunks()
    await anext(chunks)
    await anext(chunks)
    await anext(chunks)
    await chunks.aclose()
    assert sleeps[0] == 0
    assert 5.5 < sleeps[1] <= 6  # 40s recorded / 4, minus four seconds of buffer.
    assert 20.5 < sleeps[2] <= 21  # Pace only to this clip's end, never across a gap.


@pytest.mark.asyncio
async def test_foreign_session_cannot_replace_our_stop_target(component):
    mod = component("recording_stream")
    socket = FakeSocket(mod)
    api = SimpleNamespace(_ip="unused.invalid", _username="synthetic", _password="synthetic",
                          get_client_id=AsyncMock(return_value=17),
                          _get_session=lambda: SimpleNamespace(ws_connect=AsyncMock(return_value=socket)))
    stream = mod.CameraRecordingStream(api, 100, 110)
    await stream.start()
    foreign = json.dumps({"type": "response", "seq": 999,
                          "params": {"error_code": 0, "session_id": "foreign"}})
    await socket.messages.put(SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=foreign))
    data = mod.BOUNDARY + b"Content-Type: video/mp2t\r\nContent-Length: 188\r\nX-Session-Id: foreign\r\n\r\n" + packet(100)
    await socket.messages.put(SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=data))
    await asyncio.sleep(0)
    try:
        assert stream.session_id == "synthetic-session"
        with pytest.raises(mod.RecordingError, match="stream_session_mismatch"):
            await anext(stream.chunks())
    finally:
        confirmed = await stream.stop()
    assert confirmed


@pytest.mark.asyncio
async def test_boolean_stop_code_is_not_acknowledgement(component):
    mod = component("recording_stream")
    socket = FakeSocket(mod)
    api = SimpleNamespace(_ip="unused.invalid", _username="synthetic", _password="synthetic",
                          get_client_id=AsyncMock(return_value=17),
                          _get_session=lambda: SimpleNamespace(ws_connect=AsyncMock(return_value=socket)))
    stream = mod.CameraRecordingStream(api, 100, 110)
    await stream.start()
    stream._command = AsyncMock(return_value={"error_code": False})
    assert not await stream.stop()


@pytest.mark.asyncio
async def test_real_loopback_websocket_media_and_cleanup(component):
    """Exercise aiohttp upgrade/receive over localhost, with synthetic TS only."""
    mod = component("recording_stream")
    seen = []
    def frame(kind, data):
        return mod.BOUNDARY + f"Content-Type: {kind}\r\nContent-Length: {len(data)}\r\nX-Data-Sequence: 1\r\n\r\n".encode() + data
    async def handler(request):
        ws = web.WebSocketResponse(protocols=(request.headers["Sec-WebSocket-Protocol"],))
        await ws.prepare(request)
        await ws.send_json({"params": {"event_type": "websocket_authenticate", "realm": "test", "nonce": "nonce", "qop": "auth"}})
        seen.append(await ws.receive_json())
        await ws.send_json({"type": "response", "params": {"error_code": 0}})
        async for incoming in ws:
            message = json.loads(incoming.data.split("\r\n\r\n", 1)[1])
            seen.append(message)
            if message["type"] != "request":
                continue
            response = json.dumps({"type": "response", "seq": message["seq"], "params": {"error_code": 0, "session_id": "loopback"}}).encode()
            encoded = frame("application/json", response)
            # Multipart split across WS messages, not merely TCP reads.
            await ws.send_bytes(encoded[:40])
            await ws.send_bytes(encoded[40:])
            if "playback" in message["params"]:
                await ws.send_bytes(frame("video/mp2t", packet(100) + packet()))
                await ws.ping(b"keepalive")
                await ws.send_bytes(frame("application/json", json.dumps({"type": "notification", "params": {"event_type": "stream_status"}}).encode()))
            else:
                break
        await ws.close()
        return ws
    app = web.Application()
    app.router.add_get("/stream", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        async with aiohttp.ClientSession() as session:
            class LocalSession:
                def ws_connect(self, _, **kwargs):
                    return session.ws_connect(f"http://127.0.0.1:{port}/stream", **kwargs)
            api = SimpleNamespace(_ip="unused.invalid", _username="synthetic", _password="synthetic",
                                  get_client_id=AsyncMock(return_value=17), _get_session=lambda: LocalSession())
            stream = mod.CameraRecordingStream(api, 100, 110)
            await stream.start()
            assert b"".join([chunk async for chunk in stream.chunks()]) == packet(100) + packet()
            assert await stream.stop()
            assert any(item["params"].get("event_type") == "stream_sequence" for item in seen)
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_identity_change_during_handshake_does_not_start_playback(component):
    mod = component('recording_stream')
    socket = FakeSocket(mod)
    api = SimpleNamespace(_ip='unused.invalid', _username='synthetic', _password='synthetic',
        _identity_valid=True, get_client_id=AsyncMock(return_value=17),
        _get_session=lambda: SimpleNamespace(ws_connect=AsyncMock(return_value=socket)))
    receive = socket.receive_json
    async def changed_identity():
        result = await receive()
        if result.get('type') == 'response':
            api._identity_valid = False
        return result
    socket.receive_json = changed_identity
    stream = mod.CameraRecordingStream(api, 100, 110)
    with pytest.raises(mod.RecordingError, match='camera_unavailable'):
        await stream.start()
    assert len(socket.sent) == 1  # Authentication only, no playback allocation.
    assert await stream.stop()
    assert socket.closed
