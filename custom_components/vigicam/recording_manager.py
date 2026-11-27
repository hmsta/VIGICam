"""Exclusive per-camera playback leases, including abandoned-browser cleanup."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import secrets
from time import monotonic

from .recording_catalog import RecordingCatalog, RecordingError, error_reason
from .recording_stream import CameraRecordingStream, PLAYBACK_SPEEDS

_LOGGER = logging.getLogger(__name__)


class RecordingManager:
    def __init__(self, api, *, stream_factory=CameraRecordingStream):
        self.api = api
        self.catalog = RecordingCatalog(api)
        self.stream_factory = stream_factory
        self.state = "idle"
        self.reason: str | None = None
        self.owner: tuple[str, str] | None = None
        self.lease: str | None = None
        self.stream = None
        self.deadline = 0.0
        self._watchdog: asyncio.Task | None = None
        self._cleanup: asyncio.Task | None = None
        self._runner: asyncio.Task | None = None
        self._transport_stop: asyncio.Task | None = None
        self._closed = False
        self.download = False
        self.release_confirmed: bool | None = None

    def status(self) -> dict:
        return {"state": self.state, "reason": self.reason,
                "release_confirmed": self.release_confirmed,
                "actual_start": self.stream.guard.actual_start if self.stream else None}

    def _check_owner(self, user: str, viewer: str, lease: str) -> None:
        if (self.owner != (user, viewer) or not isinstance(lease, str) or not lease.isascii()
                or not secrets.compare_digest(self.lease or "", lease)):
            raise RecordingError("not_playback_owner")

    async def reserve(self, user: str, viewer: str, start: int, end: int, *, earliest_start: int | None = None, speed: int = 1, download: bool = False) -> str:
        if type(speed) is not int or speed not in PLAYBACK_SPEEDS:
            raise ValueError("Unsupported playback speed")
        if download and speed != 1:
            raise ValueError("Downloads must preserve normal-speed video")
        # No awaits between admission checks and taking the SD lock.
        if self._closed or not getattr(self.api, "_identity_valid", True):
            raise RecordingError("camera_unavailable")
        if self.state != "idle" or self.api.sd_lock.locked():
            raise RecordingError("playback_busy")
        options = {"earliest_start": earliest_start} if earliest_start is not None else {}
        if speed != 1:
            options["speed"] = speed
        stream = self.stream_factory(self.api, start, end, **options)
        await self.api.sd_lock.acquire()
        self.state, self.reason = "reserved", None
        self.owner = (user, viewer)
        self.lease = secrets.token_urlsafe(32)
        self.stream = stream
        self.download = download
        self.release_confirmed = None
        self.deadline = monotonic() + 15  # Attach the media request promptly.
        self._cleanup = None
        self._transport_stop = None
        self._watchdog = asyncio.create_task(self._expire())
        return self.lease

    async def _expire(self) -> None:
        try:
            while monotonic() < self.deadline:
                await asyncio.sleep(min(5, self.deadline - monotonic()))
            self.reason = "viewer_expired"
            await self.release()
        except asyncio.CancelledError:
            pass

    def heartbeat(self, user: str, viewer: str, lease: str) -> dict:
        self._check_owner(user, viewer, lease)
        if self.state in ("starting", "playing", "draining", "buffered"):
            self.deadline = monotonic() + 45
        return self.status()

    async def chunks(self, user: str, viewer: str, lease: str):
        self._check_owner(user, viewer, lease)
        if self.state != "reserved":
            raise RecordingError("playback_already_attached")
        stream = self.stream
        self.state = "starting"
        self.deadline = monotonic() + 45
        self._runner = asyncio.current_task()
        completed = False
        try:
            if not getattr(self.api, "_identity_valid", True):
                raise RecordingError("camera_unavailable")
            await stream.start()
            if self.lease != lease or self.state != "starting":
                return
            self.state = "playing"
            async for chunk in stream.chunks():
                if not getattr(self.api, "_identity_valid", True):
                    raise RecordingError("camera_unavailable")
                if self.lease != lease or self.state != "playing":
                    return
                if self.download:
                    # An active transfer owns the lease without browser timers
                    # (mobile browsers throttle those in the background).
                    self.deadline = monotonic() + 45
                yield chunk
            if self.download and (stream.guard.last is None or stream.guard.last < stream.guard.end - 2):
                raise RecordingError("incomplete_download")
            completed = True
        except Exception as exc:
            if self.lease == lease:
                self.reason = error_reason(exc)
            raise
        finally:
            # An old HTTP writer can finalize after a replacement was admitted.
            if self.lease == lease:
                self._runner = None
                if completed and self.state == "playing" and not self.download:
                    # Fast replay can finish arriving before the browser has
                    # displayed its buffer. Release the physical channel now,
                    # but keep this viewer's lease until Pause/end/expiry.
                    self.state = "draining"
                    await self._stop_transport_once()
                    if self.lease == lease and self.state == "draining":
                        self.state = "buffered"
                else:
                    await self.release()

    async def _stop_transport_once(self) -> bool:
        if self._transport_stop is None:
            stream = self.stream
            async def stop():
                try:
                    async with asyncio.timeout(9):
                        confirmed = await stream.stop()
                except Exception:
                    confirmed = False
                self.release_confirmed = confirmed
                if not confirmed:
                    _LOGGER.warning("Camera playback stop was not confirmed; the camera will decide whether the next request can proceed")
                return confirmed
            self._transport_stop = asyncio.create_task(stop())
        return await asyncio.shield(self._transport_stop)

    async def stop(self, user: str, viewer: str, lease: str) -> dict:
        self._check_owner(user, viewer, lease)
        await self.release()
        return self.status()

    async def release(self) -> None:
        if self.state == "idle":
            return
        if self._cleanup is None:
            self.state = "stopping"
            self._cleanup = asyncio.create_task(self._release())
        # HTTP cancellation must not interrupt the stop/ack exchange.
        await asyncio.shield(self._cleanup)

    async def _release(self) -> None:
        watchdog, self._watchdog = self._watchdog, None
        if watchdog and watchdog is not asyncio.current_task():
            watchdog.cancel()
        runner, self._runner = self._runner, None
        if runner and runner is not asyncio.current_task():
            runner.cancel()
            # Do not await: its finally waits on this retained cleanup task.
        try:
            await self._stop_transport_once()
        finally:
            # This lock serializes our own work, not the camera's channel limit.
            # A lost acknowledgement must not permanently disable SD access.
            self.state = "idle"
            self.api.sd_lock.release()

    async def close(self) -> None:
        self._closed = True
        await self.catalog.close()
        if self.state != "idle":
            with suppress(asyncio.CancelledError):
                await self.release()
