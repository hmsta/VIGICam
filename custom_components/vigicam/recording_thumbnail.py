"""On-demand recording thumbnails; no ordinary playback session or disk cache."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
import hashlib
import json
import secrets
import ssl
from time import monotonic
from urllib.request import parse_http_list, parse_keqv_list

from .recording_catalog import RecordingError
from .recording_stream import MultipartReader, multipart

# The camera web client's recording labels and downloadPicWss mappings.
EVENT_LABELS = {1: "Continuous", 2: "Motion", 26: "Person", 27: "Vehicle",
                28: "Object detection", 73: "Queue detection", 74: "Queue detection"}
DOWNLOAD_TYPES = {26: 21, 27: 22, 28: 23, 73: 39, 74: 39}


def event_id(segment):
    return hashlib.sha256(f"{segment['start']}:{segment['end']}:{segment['event']}".encode()).hexdigest()[:24]


def event_metadata(segment):
    code = segment["event"]
    return {**segment, "id": event_id(segment),
            "label": EVENT_LABELS.get(code, "Other"),
            "category": {26: "person", 27: "vehicle"}.get(code, "other")}


class NativeThumbnailConnection:
    """One native multipart connection; one request through finished at a time."""
    def __init__(self, api):
        self.api = api
        self.reader = self.writer = None
        self.seq = 0
        self.parser = MultipartReader()
        self.idle_close = None

    async def close(self):
        self._close_now()

    def _close_now(self):
        if self.idle_close:
            self.idle_close.cancel()
            self.idle_close = None
        writer, self.writer = self.writer, None
        self.reader = None
        self.parser = MultipartReader()
        if writer:
            # abort avoids unbounded TLS shutdown on an unreachable camera.
            writer.transport.abort()

    async def _connect(self, authorization=""):
        # Local camera certificates are already unverified here. Avoid loading the
        # unused system trust store, which blocks Home Assistant's event loop.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        self.reader, self.writer = await asyncio.open_connection(
            self.api._ip, 8443, ssl=context, limit=64 * 1024)
        header = (f"POST /stream HTTP/1.1\r\nHost: {self.api._ip}:8443\r\n"
                  "Content-Length: 0\r\nConnection: close\r\n"
                  "Content-Type: multipart/mixed;boundary=--client-stream-boundary--\r\n")
        if authorization:
            header += f"Authorization: {authorization}\r\n"
        self.writer.write((header + "\r\n").encode())
        await self.writer.drain()
        return await self.reader.readuntil(b"\r\n\r\n")

    async def open(self):
        root = await self.api.get("user_management", "root")
        password = root.get("root", {}).get("passwd")
        if not isinstance(password, str) or not password:
            raise RecordingError("thumbnail_unsupported")
        header = await self._connect()
        if b" 401 " not in header.split(b"\r\n")[0]:
            raise RecordingError("thumbnail_auth_failed")
        challenge = next((line.split(":", 1)[1].strip()
                          for line in header.decode("latin1").split("\r\n")
                          if line.lower().startswith("www-authenticate:")), "")
        fields = parse_keqv_list(parse_http_list(challenge.removeprefix("Digest ")))
        realm, nonce = fields.get("realm", ""), fields.get("nonce", "")
        if not realm or not nonce or "auth" not in fields.get("qop", "auth").split(","):
            raise RecordingError("thumbnail_auth_failed")
        await self.close()
        md5 = lambda text: hashlib.md5(text.encode()).hexdigest()
        cnonce, nc = secrets.token_hex(8), "00000001"
        response = md5(f"{md5(self.api._username+':'+realm+':'+password)}:{nonce}:{nc}:{cnonce}:auth:{md5('POST:/stream')}")
        values = {"username": self.api._username, "realm": realm, "nonce": nonce,
                  "uri": "/stream", "response": response, "cnonce": cnonce}
        if fields.get("opaque"):
            values["opaque"] = fields["opaque"]
        auth = "Digest " + ", ".join(f"{key}={json.dumps(value)}" for key, value in values.items())
        header = await self._connect(auth + f", algorithm=MD5, qop=auth, nc={nc}")
        if b" 200 " not in header.split(b"\r\n")[0]:
            raise RecordingError("thumbnail_auth_failed")

    async def fetch(self, item):
        if self.idle_close:
            self.idle_close.cancel()
            self.idle_close = None
        try:
            async with asyncio.timeout(8):
                if not self.writer:
                    await self.open()
                if not getattr(self.api, "_identity_valid", True):
                    raise RecordingError("camera_unavailable")
                self.seq += 1
                self.writer.write(multipart({"type": "request", "seq": self.seq, "params": {
                    "method": "get", "download": {
                        "search_id": "download_" + secrets.token_hex(8), "channels": [0],
                        "start_time": str(item["time"]), "media_type": 1,
                        "file_id": item["file"], "event_type": [str(DOWNLOAD_TYPES.get(item["event"], item["event"]))],
                        "event_filter": 2,
                    }}}, {"X-Data-Window-Size": "50", "X-Key-Exchange": "1"}).encode())
                await self.writer.drain()
                session, image = None, None
                while raw := await self.reader.read(65536):
                    for headers, body in self.parser.feed(raw):
                        kind = headers.get("content-type", "")
                        if "json" in kind:
                            obj = json.loads(body)
                            params = obj.get("params", {})
                            if obj.get("type") == "response" and obj.get("seq") == self.seq:
                                code = params.get("error_code")
                                if type(code) is not int or code != 0:
                                    raise RecordingError("camera_playback_busy" if code in (-71102, -52405) else "thumbnail_unavailable")
                                session = str(params.get("session_id", ""))
                            elif obj.get("type") == "notification" and params.get("status") == "finished":
                                if image is None:
                                    raise RecordingError("thumbnail_unavailable")
                                self.idle_close = asyncio.get_running_loop().call_later(
                                    2, self._close_now)
                                return image
                        elif kind == "image/avc":
                            if (not session or headers.get("x-session-id") != session
                                    or headers.get("x-if-encrypt", "0") != "0"):
                                raise RecordingError("thumbnail_invalid")
                            offset = body.find(b"\x00\x00\x00\x01", 0, 64)
                            if offset < 0:
                                raise RecordingError("thumbnail_invalid")
                            image = body[offset:]
                raise RecordingError("thumbnail_unavailable")
        except BaseException:
            await self.close()
            raise


async def decode_thumbnail(binary, frame):
    process = await asyncio.create_subprocess_exec(
        binary, "-hide_banner", "-loglevel", "error", "-f", "h264", "-i", "pipe:0",
        "-frames:v", "1", "-vf", "scale=480:-2", "-f", "image2pipe", "-vcodec", "mjpeg",
        "pipe:1", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        async with asyncio.timeout(5):
            output, _ = await process.communicate(frame)
        if process.returncode or not output.startswith(b"\xff\xd8") or len(output) > 512 * 1024:
            raise RecordingError("thumbnail_decode_failed")
        return output
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


class ThumbnailService:
    def __init__(self, binary):
        self.binary = binary
        self.cache = OrderedDict()
        self.bytes = 0
        self.connections = {}
        self.metadata = {}
        self.jobs = {}
        self.priority = {}
        self.slots = asyncio.Semaphore(2)

    @asynccontextmanager
    async def playback_priority(self, camera):
        self.priority[camera] = self.priority.get(camera, 0) + 1
        try:
            await self.interrupt(camera)
            yield
        finally:
            self.priority[camera] -= 1
            if not self.priority[camera]:
                self.priority.pop(camera)

    async def interrupt(self, camera):
        task = self.jobs.get(camera)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        connection = self.connections.pop(camera, None)
        if connection:
            await connection.close()

    async def close_camera(self, camera):
        await self.interrupt(camera)
        self.metadata.pop(camera, None)
        for key in list(self.cache):
            if key[0] == camera:
                self.bytes -= len(self.cache.pop(key))

    async def get(self, camera, manager, catalogue, segment):
        if getattr(manager, "_closed", False) or not getattr(manager.api, "_identity_valid", True):
            raise RecordingError("camera_unavailable")
        key = (camera, event_id(segment))
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        if camera in self.priority or camera in self.jobs or manager.state != "idle" or manager.api.sd_lock.locked():
            raise RecordingError("thumbnail_busy")
        task = asyncio.create_task(self._load(camera, manager, catalogue, segment))
        self.jobs[camera] = task
        try:
            image = await task
            self.cache[key] = image
            self.bytes += len(image)
            while sum(k[0] == camera for k in self.cache) > 128:
                oldest = next(k for k in self.cache if k[0] == camera)
                self.bytes -= len(self.cache.pop(oldest))
            while self.bytes > 32 * 1024 * 1024:
                _, image_old = self.cache.popitem(last=False)
                self.bytes -= len(image_old)
            return image
        finally:
            if self.jobs.get(camera) is task:
                self.jobs.pop(camera, None)

    async def _load(self, camera, manager, catalogue, segment):
        async with self.slots:
            if getattr(manager, "_closed", False) or not getattr(manager.api, "_identity_valid", True):
                raise RecordingError("camera_unavailable")
            if camera in self.priority or manager.state != "idle" or manager.api.sd_lock.locked():
                raise RecordingError("thumbnail_busy")
            async with manager.api.sd_lock, asyncio.timeout(20):
                cached = self.metadata.get(camera)
                if not cached or cached[0] != catalogue["date"] or monotonic() - cached[1] > 60:
                    entries, seen = [], set()
                    for page in range(200):
                        result = await manager.api.sd_query("media", "get_media_list", {
                            "channel": [0], "media_type": [1], "all_event": 1,
                            "start_time": str(catalogue["start"]), "end_time": str(catalogue["end"]),
                            "event_type": list(range(1, 78)), "start_index": page * 50, "max_num": 50,
                        }, id_field="user_id")
                        media = result.get("media", {})
                        files = media.get("file_id", [])
                        if not isinstance(files, list) or len(files) > 50:
                            raise RecordingError("thumbnail_invalid")
                        for index, file in enumerate(files):
                            if file in seen:
                                raise RecordingError("catalogue_pagination_stalled")
                            seen.add(file)
                            entries.append({"file": str(file), "time": int(media["start_time"][index]),
                                            "event": int(media["event_type"][index])})
                        if len(files) < 50:
                            break
                    else:
                        raise RecordingError("catalogue_pagination_stalled")
                    self.metadata[camera] = (catalogue["date"], monotonic(), entries)
                else:
                    entries = cached[2]
                item = next((item for item in entries if segment["start"] <= item["time"] < segment["end"]), None)
                if not item:
                    raise RecordingError("thumbnail_unavailable")
                connection = self.connections.setdefault(camera, NativeThumbnailConnection(manager.api))
                frame = await connection.fetch(item)
            return await decode_thumbnail(self.binary(), frame)
