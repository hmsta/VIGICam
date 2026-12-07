"""Experimental VIGI SD stream transport. One socket, one receiver, bounded RAM.

The firmware protocol is private. A successful start is not proof that the
requested clip was returned: XFIT camera timestamps are checked before relay.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
from urllib.parse import quote

import aiohttp

from .recording_catalog import RecordingError

BOUNDARY = b"----device-stream-boundary--\r\n"
MAX_PART = 512 * 1024
PLAYBACK_SPEEDS = (1, 2, 4)
_LOGGER = logging.getLogger(__name__)


def repair_fast_timestamp(packet: bytes) -> bytes:
    """Supply a missing video PES timestamp from its co-located camera PCR.

    Native fast replay can omit PTS on the first frame at clip time zero. The
    browser remuxer otherwise initializes its timeline with NaN. This firmware
    sends PCR equal to video PTS (no reordered frames). Reuse five bytes of the
    PCR field for PTS, preserving packet length, payload and continuity counter.
    Other PES headers and all normal-speed media remain untouched.
    """
    if not packet[1] & 0x40 or (packet[3] >> 4) & 3 != 3:
        return packet
    length = packet[4]
    offset = 5 + length
    pes = packet[offset:]
    if (len(pes) < 9 or pes[:3] != b"\x00\x00\x01" or not 0xE0 <= pes[3] <= 0xEF
            or pes[7] & 0xC0 or pes[8] != 0):
        return packet
    if length < 7 or not packet[5] & 0x10:
        raise RecordingError("missing_fast_timestamp")
    pcr = packet[6:12]
    stamp = (pcr[0] << 25) | (pcr[1] << 17) | (pcr[2] << 9) | (pcr[3] << 1) | (pcr[4] >> 7)
    pts = bytes((0x21 | ((stamp >> 29) & 14), (stamp >> 22) & 255,
                 1 | ((stamp >> 14) & 254), (stamp >> 7) & 255, 1 | ((stamp << 1) & 254)))
    header = bytearray(pes[:9])
    size = int.from_bytes(header[4:6], "big")
    if size:
        if size > 65530:
            raise RecordingError("invalid_fast_timestamp")
        header[4:6] = (size + 5).to_bytes(2, "big")
    header[7] |= 0x80
    header[8] = 5
    adaptation = bytes((length - 5, packet[5] & ~0x10)) + packet[12:offset] + b"\xff"
    return packet[:4] + adaptation + header + pts + pes[9:]


def multipart(message: dict, headers: dict | None = None) -> str:
    body = json.dumps(message, separators=(",", ":"), ensure_ascii=True)
    fields = {"Content-Type": "application/json", "Content-Length": str(len(body.encode())),
              **(headers or {})}
    return "----client-stream-boundary--\r\n" + "".join(
        f"{key}: {value}\r\n" for key, value in fields.items()
    ) + "\r\n" + body


class MultipartReader:
    def __init__(self):
        self.buffer = bytearray()

    def feed(self, chunk: bytes) -> list[tuple[dict, bytes]]:
        self.buffer.extend(chunk)
        if len(self.buffer) > MAX_PART * 2:
            raise RecordingError("stream_buffer_limit")
        parts = []
        while self.buffer:
            if self.buffer.startswith(b"\r\n"):
                del self.buffer[:2]
            if len(self.buffer) < len(BOUNDARY):
                break
            if not self.buffer.startswith(BOUNDARY):
                raise RecordingError("invalid_stream_multipart")
            split = self.buffer.find(b"\r\n\r\n")
            if split > 8192:
                raise RecordingError("invalid_stream_headers")
            if split < 0:
                if len(self.buffer) > 8192:
                    raise RecordingError("invalid_stream_headers")
                break
            try:
                headers = dict(line.split(":", 1) for line in self.buffer[len(BOUNDARY):split].decode().split("\r\n"))
                headers = {k.lower().strip(): v.strip() for k, v in headers.items()}
                length = int(headers["content-length"])
                if not 0 <= length <= MAX_PART:
                    raise ValueError
            except (KeyError, ValueError, UnicodeError) as exc:
                raise RecordingError("invalid_stream_headers") from exc
            if len(self.buffer) < split + 4 + length:
                break
            parts.append((headers, bytes(self.buffer[split + 4:split + 4 + length])))
            del self.buffer[:split + 4 + length]
        return parts


class TimestampGuard:
    """Never label a skipped/unknown recording with the requested time."""

    def __init__(self, start: int, end: int, *, earliest_start: int | None = None, speed: int = 1):
        self.speed = speed
        self.start, self.end = start, end
        self.earliest_start = start if earliest_start is None else max(start - max(5, 2 * speed), earliest_start)
        self.actual_start: int | None = None
        self.observed_start: int | None = None
        self.last: int | None = None
        self.ended = False
        self.buffer = bytearray()
        self.pending = bytearray()

    def feed(self, data: bytes) -> bytes:
        self.buffer.extend(data)
        output = bytearray()
        while len(self.buffer) >= 188 and not self.ended:
            packet = bytes(self.buffer[:188])
            del self.buffer[:188]
            if packet[0] != 0x47:
                raise RecordingError("invalid_transport_stream")
            if self.speed > 1:
                packet = repair_fast_timestamp(packet)
            pid = ((packet[1] & 31) << 8) | packet[2]
            marker = packet.find(b"XFIT", 8) if pid == 0x1FFF else -1
            if marker >= 8:
                stamp = int.from_bytes(packet[marker - 4:marker], "big")
                if self.actual_start is None:
                    self.observed_start = stamp
                    # Seek may return a previous keyframe, but never precede
                    # the server-validated continuous coverage. Allow five recording seconds
                    # for sparse keyframes, or eight seconds at native 4x.
                    if not self.earliest_start <= stamp < min(self.start + 2, self.end):
                        _LOGGER.warning(
                            "Recording start timestamp mismatch: requested=%s returned=%s earliest=%s end=%s speed=%s",
                            self.start, stamp, self.earliest_start, self.end, self.speed,
                        )
                        raise RecordingError("recording_time_mismatch")
                    self.actual_start = stamp
                    output.extend(self.pending)
                    self.pending.clear()
                if self.last is not None and stamp < self.last:
                    _LOGGER.warning(
                        "Recording timestamp moved backwards: requested=%s previous=%s returned=%s end=%s speed=%s",
                        self.start, self.last, stamp, self.end, self.speed,
                    )
                    raise RecordingError("recording_time_mismatch")
                self.last = stamp
                if stamp >= self.end:
                    self.ended = True
                    break
            if self.actual_start is None:
                self.pending.extend(packet)
                if len(self.pending) > 1024 * 1024:
                    raise RecordingError("recording_timestamp_missing")
            else:
                output.extend(packet)
        if self.ended:
            self.buffer.clear()
        return bytes(output)


class CameraRecordingStream:
    def __init__(self, api, start: int, end: int, *, earliest_start: int | None = None, speed: int = 1):
        if type(speed) is not int or speed not in PLAYBACK_SPEEDS:
            raise ValueError("Unsupported playback speed")
        self.api = api
        self.speed = speed
        self.guard = TimestampGuard(start, end, earliest_start=earliest_start, speed=speed)
        self.ws = None
        self.reader: asyncio.Task | None = None
        self.session_id: str | None = None
        self.start_sent = False
        self._seq = 0
        self._start_seq: int | None = None
        self._waiters: dict[int, asyncio.Future] = {}
        self._media: asyncio.Queue = asyncio.Queue(maxsize=8)
        self._stopping = False
        self._finished = False
        self._error: Exception | None = None
        self._last_ack = 0.0
        self._discard_media = asyncio.Event()

    async def start(self) -> None:
        async with asyncio.timeout(15):
            uid = await self.api.get_client_id()
            protocol = quote(json.dumps({"Content-Type": "multipart/mixed;boundary=--client-stream-boundary--",
                                         "X-SECURE-HASH-1": ""}, separators=(",", ":")), safe="")
            # aiohttp validates upgrade/accept, handles fragmented WS messages and ping/pong.
            self.ws = await self.api._get_session().ws_connect(
                f"wss://{self.api._ip}:8443/stream", protocols=(protocol,),
                origin=f"https://{self.api._ip}", max_msg_size=MAX_PART * 2,
                timeout=aiohttp.ClientWSTimeout(ws_close=2),
            )
            challenge = await self.ws.receive_json()
            params = challenge.get("params", {})
            if (params.get("event_type") != "websocket_authenticate"
                    or params.get("qop") != "auth" or params.get("algorithm", "MD5") != "MD5"):
                raise RecordingError("unsupported_stream_auth")
            nonce, realm = params["nonce"], params["realm"]
            cnonce, nc = secrets.token_hex(8), "00000001"
            password = hashlib.sha256(self.api._password.encode()).hexdigest().upper()
            ha1 = hashlib.md5(f"{self.api._username}:{realm}:{password}".encode()).hexdigest()
            ha2 = hashlib.md5(b"GET:/stream").hexdigest()
            digest = hashlib.md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}".encode()).hexdigest()
            await self.ws.send_json({"type": "request", "seq": 0, "params": {"method": "do", "authenticate": {
                "username": self.api._username, "realm": realm, "nonce": nonce, "uri": "/stream",
                "algorithm": "MD5", "response": digest, "opaque": params.get("opaque", ""),
                "qop": "auth", "nc": nc, "cnonce": cnonce,
            }}})
            auth = await self.ws.receive_json()
            if auth.get("type") != "response" or auth.get("params", {}).get("error_code") != 0:
                raise RecordingError("stream_auth_failed")
            if not getattr(self.api, "_identity_valid", True):
                raise RecordingError("camera_unavailable")
            self.reader = asyncio.create_task(self._receive())
            self.start_sent = True  # Even a timeout while sending can leave a session allocated.
            result = await self._command({"method": "get", "playback": {
                "client_id": uid, "start_time": str(self.guard.start), "scale": f"{self.speed}/1",
                "channels": [0], "event_type": [1], "event_filter": 0,
            }})
            code = result.get("error_code")
            if type(code) is not int:
                raise RecordingError("invalid_stream_response")
            if code != 0:
                # Only explicit refusal proves this attempt did not allocate a stream.
                self.start_sent = False
                raise RecordingError("camera_playback_busy" if code in (-71102, -52405) else f"playback_error_{code}")
            if not self.session_id:
                raise RecordingError("missing_stream_session")

    async def _command(self, params: dict, headers: dict | None = None) -> dict:
        self._seq += 1
        seq = self._seq
        if "playback" in params:
            self._start_seq = seq
        future = asyncio.get_running_loop().create_future()
        self._waiters[seq] = future
        try:
            await self.ws.send_str(multipart({"type": "request", "seq": seq, "params": params}, headers))
            async with asyncio.timeout(6):
                return await future
        finally:
            self._waiters.pop(seq, None)

    def _media_error(self, reason: str) -> None:
        """Stop forwarding media without destroying the stop/ack receiver."""
        if self._error is None:
            self._error = RecordingError(reason)
        self._stopping = True
        self._discard_media.set()
        while not self._media.empty():
            self._media.get_nowait()
        self._media.put_nowait((None, b""))

    async def _receive(self) -> None:
        parser = MultipartReader()
        try:
            async for message in self.ws:
                if message.type not in (aiohttp.WSMsgType.BINARY, aiohttp.WSMsgType.TEXT):
                    if message.type == aiohttp.WSMsgType.ERROR:
                        raise RecordingError("stream_disconnected")
                    continue
                raw = message.data.encode() if isinstance(message.data, str) else message.data
                if raw.startswith(b"{") and not parser.buffer:
                    parts = [({"content-type": "application/json"}, raw)]
                else:
                    parts = parser.feed(raw)
                for headers, body in parts:
                    kind = headers.get("content-type", "").lower()
                    if "json" in kind:
                        obj = json.loads(body)
                        params = obj.get("params", {})
                        if (obj.get("type") == "response" and obj.get("seq") == self._start_seq
                                and type(params.get("error_code")) is int and params["error_code"] == 0):
                            session = params.get("session_id", headers.get("x-session-id"))
                            if (type(session) in (str, int) and 0 < len(str(session)) <= 128
                                    and str(session).isascii() and not any(c in str(session) for c in "\r\n")):
                                # Bind only the response to our start; unrelated
                                # notifications must never select a session to stop.
                                self.session_id = str(session)
                        if obj.get("type") == "response" and (future := self._waiters.get(obj.get("seq"))):
                            if not future.done():
                                future.set_result(params)
                        elif params.get("event_type") == "stream_status":
                            # Firmware status enums are not yet portable. Stop on notification;
                            # distinguish success via timestamps/decoder, never silently continue.
                            self._finished = True
                            if not self._media.full():
                                self._media.put_nowait((None, b""))
                    elif "mp2t" in kind:
                        if self._stopping:
                            continue
                        if headers.get("x-if-encrypt", "0") != "0":
                            self._media_error("encrypted_recording_unsupported")
                            continue
                        if self.session_id and headers.get("x-session-id", self.session_id) != self.session_id:
                            self._media_error("stream_session_mismatch")
                            continue
                        # Bound RAM and let TCP/firmware flow control slow fast
                        # replay. Stop must wake a blocked producer so its ACK
                        # can still be read after queued media is discarded.
                        if not self._media.full():
                            self._media.put_nowait((headers, body))
                        else:
                            put = asyncio.create_task(self._media.put((headers, body)))
                            discard = asyncio.create_task(self._discard_media.wait())
                            try:
                                await asyncio.wait((put, discard), return_when=asyncio.FIRST_COMPLETED)
                            finally:
                                for task in (put, discard):
                                    task.cancel()
                                await asyncio.gather(put, discard, return_exceptions=True)
        except Exception as exc:
            self._error = exc
        finally:
            if not self._media.full():
                self._media.put_nowait((None, b""))
            for future in self._waiters.values():
                if not future.done():
                    future.set_exception(RecordingError("stream_disconnected"))

    async def chunks(self):
        playback_clock = None
        while not self.guard.ended:
            if self._error:
                raise self._error
            if self._media.empty() and (self._finished or self.reader.done()):
                if self._error:
                    raise self._error
                if self.guard.actual_start is None:
                    raise RecordingError("recording_timestamp_missing")
                if not self._finished:
                    raise RecordingError("stream_disconnected")
                return
            try:
                async with asyncio.timeout(10):
                    headers, data = await self._media.get()
            except TimeoutError as exc:
                raise RecordingError("stream_stalled") from exc
            if headers is None:
                if self._error:
                    raise self._error
                if self.guard.actual_start is None:
                    raise RecordingError("recording_timestamp_missing")
                if not self._finished:
                    raise RecordingError("stream_disconnected")
                return
            if headers.get("x-session-id", self.session_id) != self.session_id:
                raise RecordingError("stream_session_mismatch")
            output = self.guard.feed(data)
            if output:
                now = asyncio.get_running_loop().time()
                if playback_clock is None:
                    playback_clock = now
                if self.speed > 1 and self.guard.last is not None:
                    # Camera fast mode can deliver an entire recording in a
                    # burst. Keep only four playback seconds ahead in the relay.
                    recorded_end = min(self.guard.last, self.guard.end)
                    due = playback_clock + (recorded_end - self.guard.actual_start) / self.speed - 4
                    await asyncio.sleep(max(0, due - now))
                yield output
            now = asyncio.get_running_loop().time()
            if now - self._last_ack >= 1 and "x-data-sequence" in headers:
                self._last_ack = now
                await self.ws.send_str(multipart({"type": "notification", "params": {"event_type": "stream_sequence"}}, {
                    "X-Session-Id": self.session_id or headers.get("x-session-id", ""),
                    "X-Data-Received": headers["x-data-sequence"],
                }))

    async def stop(self) -> bool:
        """Only an acknowledged stop (or no start sent) proves release."""
        self._stopping = True
        self._discard_media.set()
        confirmed = not self.start_sent
        try:
            if self.start_sent and self.session_id and self.reader and not self.reader.done():
                response = await self._command({"method": "do", "stop": "null"}, {"X-Session-Id": self.session_id})
                confirmed = type(response.get("error_code")) is int and response["error_code"] == 0
        except Exception:
            confirmed = False
        finally:
            if self.reader:
                self.reader.cancel()
                await asyncio.gather(self.reader, return_exceptions=True)
            if self.ws:
                await self.ws.close()
            while not self._media.empty():
                self._media.get_nowait()
            self.guard.buffer.clear()
            self.guard.pending.clear()
        return confirmed
