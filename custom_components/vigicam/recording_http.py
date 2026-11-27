"""Authenticated HA endpoints; credentials and camera URLs never reach the card."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from datetime import date
from pathlib import Path

from aiohttp import web
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.helpers import entity_registry as er

from .api import VIGIAuthError, VIGIError
from .const import DOMAIN
from .recording_catalog import RecordingError, error_reason
from .recording_manager import RecordingManager
from .recording_thumbnail import ThumbnailService, event_id, event_metadata

DATA_KEY = f"{DOMAIN}_recordings"
OPTION = "enable_recordings"
NO_CACHE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def can_view(hass, user, entry_id: str) -> bool:
    if not user:
        return False
    if user.is_admin:
        return True
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry_id)
    return any(entity.domain == "camera" and entity.disabled_by is None
               and user.permissions.check_entity(entity.entity_id, POLICY_READ) for entity in entities)


class RecordingViews(HomeAssistantView):
    url = "/api/vigicam/recordings"
    name = "api:vigicam:recordings"
    extra_urls = ["/api/vigicam/recordings/{entry_id}"]

    def __init__(self, hass, registry):
        self.hass, self.registry = hass, registry

    def _manager(self, request, entry_id):
        if not can_view(self.hass, request.get("hass_user"), entry_id):
            raise web.HTTPForbidden()
        manager = self.registry.managers.get(entry_id)
        if manager is None or entry_id not in self.registry.enabled:
            raise web.HTTPNotFound()
        return manager

    async def get(self, request, entry_id=None):
        if entry_id is None:
            cameras = []
            for eid, data in self.hass.data.get(DOMAIN, {}).items():
                if not can_view(self.hass, request.get("hass_user"), eid):
                    continue
                entry = self.hass.config_entries.async_get_entry(eid)
                cameras.append({"id": eid, "name": entry.title if entry else data["camera_name"],
                                "enabled": eid in self.registry.enabled,
                                "online": data["coordinator"].last_update_success})
            return self.json({"cameras": cameras, "timezone": self.hass.config.time_zone}, headers=NO_CACHE)
        manager = self._manager(request, entry_id)
        try:
            day = date.fromisoformat(request.query["date"])
            catalogue = await manager.catalog.get(day, self.hass.config.time_zone,
                                                  refresh=request.query.get("refresh") == "1")
            return self.json({**catalogue, "segments": [event_metadata(s) for s in catalogue["segments"]]}, headers=NO_CACHE)
        except (KeyError, ValueError):
            return self.json({"error": "invalid_date"}, 400, headers=NO_CACHE)
        except (VIGIError, VIGIAuthError, TimeoutError) as exc:
            return self._error(exc)

    def _error(self, exc):
        reason = error_reason(exc)
        return self.json({"error": reason}, 409 if "busy" in reason else 503,
                         headers=NO_CACHE)

    async def post(self, request, entry_id=None):
        manager = self._manager(request, entry_id)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError
            viewer = body["viewer"]
            if not isinstance(viewer, str) or not 16 <= len(viewer) <= 100:
                raise ValueError
            user = request["hass_user"].id
            action = body["action"]
            if action in ("start", "download"):
                start = body["start"]
                speed = body.get("speed", 1)
                if type(start) is not int or type(speed) is not int or speed not in (1, 2, 4):
                    raise ValueError
                if action == "download" and speed != 1:
                    raise ValueError
                day = date.fromisoformat(body["date"])
                thumbnails = getattr(self.registry, "thumbnails", None)
                async with thumbnails.playback_priority(entry_id) if thumbnails else nullcontext():
                    catalogue = await manager.catalog.get(day, self.hass.config.time_zone)
                    matches = [s for s in catalogue["segments"] if s["start"] <= start < s["end"]]
                    if not matches or not catalogue["start"] <= start < catalogue["end"]:
                        raise RecordingError("no_recording")
                    if action == "download":
                        # Export exactly one indexed segment, including its beginning,
                        # even when the playhead is in the middle. Never trust a client end.
                        segment = min(matches, key=lambda s: (s["start"], s["end"]))
                        start = max(segment["start"], catalogue["start"])
                        end = min(segment["end"], catalogue["end"])
                        lease = await manager.reserve(user, viewer, start, end, earliest_start=start, download=True)
                        return self.json({"lease": lease, "start": start, "end": end,
                                          "filename": f"vigi-{start}-{end}.ts"}, headers=NO_CACHE)
                    end = min(max(s["end"] for s in matches), catalogue["end"])
                    earliest_start = max(start - max(5, 2 * speed), min(s["start"] for s in matches))
                    lease = await manager.reserve(user, viewer, start, end, earliest_start=earliest_start, speed=speed)
                    return self.json({"lease": lease, "end": end, "speed": speed, "state": "reserved"}, headers=NO_CACHE)
            lease = body["lease"]
            if not isinstance(lease, str) or len(lease) > 100:
                raise ValueError
            if action == "heartbeat":
                result = manager.heartbeat(user, viewer, lease)
            elif action == "stop":
                result = await manager.stop(user, viewer, lease)
            else:
                raise ValueError
            return self.json(result, headers=NO_CACHE)
        except (KeyError, TypeError, ValueError):
            return self.json({"error": "invalid_request"}, 400, headers=NO_CACHE)
        except (VIGIError, VIGIAuthError, TimeoutError) as exc:
            return self._error(exc)


class RecordingStreamView(RecordingViews):
    url = "/api/vigicam/recordings/{entry_id}/stream"
    name = "api:vigicam:recordings:stream"
    extra_urls = []
    post = None
    download = False

    async def get(self, request, entry_id):
        manager = self._manager(request, entry_id)
        lease = request.headers.get("X-VIGI-Lease", "")
        try:
            manager._check_owner(request["hass_user"].id, request.headers.get("X-VIGI-Viewer", ""), lease)
        except RecordingError as exc:
            return self._error(exc)
        if manager.download != self.download:
            return self.json({"error": "invalid_request"}, 400, headers=NO_CACHE)
        headers = {**NO_CACHE, "Content-Type": "video/mp2t", "X-Accel-Buffering": "no"}
        if self.download:
            guard = manager.stream.guard
            headers["Content-Disposition"] = f'attachment; filename="vigi-{guard.start}-{guard.end}.ts"'
        response = web.StreamResponse(headers=headers)
        iterator = manager.chunks(request["hass_user"].id, request.headers.get("X-VIGI-Viewer", ""),
                                  lease)
        try:
            first = await anext(iterator)
            await response.prepare(request)
            async with asyncio.timeout(10):
                await response.write(first)
            async for chunk in iterator:
                async with asyncio.timeout(10):
                    await response.write(chunk)
            if self.download and (manager.state != "idle" or manager.reason):
                raise RecordingError(manager.reason or "incomplete_download")
            await response.write_eof()
        except (VIGIError, VIGIAuthError, TimeoutError) as exc:
            if not response.prepared:
                return self._error(exc)
            # After headers, the owner heartbeat carries the specific failure.
            response.force_close()
            if self.download and request.transport:
                # Do not finish HTTP framing: fetch must reject a partial file.
                request.transport.close()
        except StopAsyncIteration:
            if not response.prepared:
                return self.json({"error": "no_recording"}, 404, headers=NO_CACHE)
        except asyncio.CancelledError:
            if self.download:
                if request.transport:
                    request.transport.close()
                raise
            if (response.prepared and manager.lease == lease
                    and manager.state in ("stopping", "idle")):
                # The manager interrupts the HTTP writer on explicit stop.
                # Complete chunked framing so a normal stop isn't a broken
                # transfer/early-EOF error in the browser's decoder.
                try:
                    async with asyncio.timeout(2):
                        await response.write_eof()
                except (ConnectionError, TimeoutError):
                    response.force_close()
            else:
                raise
        except ConnectionError:
            raise
        finally:
            await iterator.aclose()
        return response


class RecordingDownloadView(RecordingStreamView):
    url = "/api/vigicam/recordings/{entry_id}/download"
    name = "api:vigicam:recordings:download"
    download = True


class RecordingThumbnailView(RecordingViews):
    url = "/api/vigicam/recordings/{entry_id}/thumbnail"
    name = "api:vigicam:recordings:thumbnail"
    extra_urls = []
    post = None

    async def get(self, request, entry_id):
        manager = self._manager(request, entry_id)
        try:
            day = date.fromisoformat(request.query["date"])
            identifier = request.query["event"]
            if len(identifier) != 24 or any(c not in "0123456789abcdef" for c in identifier):
                raise ValueError
            catalogue = await manager.catalog.get(day, self.hass.config.time_zone)
            segment = next((s for s in catalogue["segments"] if event_id(s) == identifier), None)
            if not segment:
                raise web.HTTPNotFound()
            image = await self.registry.thumbnails.get(entry_id, manager, catalogue, segment)
            return web.Response(body=image, content_type="image/jpeg", headers=NO_CACHE)
        except (KeyError, TypeError, ValueError):
            return self.json({"error": "invalid_request"}, 400, headers=NO_CACHE)
        except asyncio.CancelledError:
            return self.json({"error": "thumbnail_busy"}, 409, headers=NO_CACHE)
        except (VIGIError, VIGIAuthError, TimeoutError, OSError) as exc:
            return self._error(exc)


class RecordingRegistry:
    def __init__(self, hass):
        self.hass = hass
        self.managers: dict[str, RecordingManager] = {}
        self.enabled: set[str] = set()
        self.identities: dict[str, str] = {}
        self.client_ids: dict[str, int] = {}
        self.client_id_errors: dict[str, VIGIError] = {}
        self.lock = asyncio.Lock()
        self.registered = False
        self._detaching: dict[str, asyncio.Task] = {}
        self._closing = False
        def ffmpeg_binary():
            from homeassistant.components.ffmpeg import get_ffmpeg_manager
            return get_ffmpeg_manager(hass).binary
        self.thumbnails = ThumbnailService(ffmpeg_binary)

    async def attach(self, entry, api, info):
        async with self.lock:
            if self._closing:
                raise RecordingError("camera_unavailable")
            if not self.registered:
                await self.hass.http.async_register_static_paths([
                    StaticPathConfig("/vigicam-recordings", str(Path(__file__).parent / "frontend"), False)
                ])
                self.hass.http.register_view(RecordingViews(self.hass, self))
                self.hass.http.register_view(RecordingStreamView(self.hass, self))
                self.hass.http.register_view(RecordingDownloadView(self.hass, self))
                self.hass.http.register_view(RecordingThumbnailView(self.hass, self))
                self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self._shutdown)
                self.registered = True
            identity = str(info.get("mac") or api._ip).replace(":", "").replace("-", "").lower()
            if identity in self.identities.values():
                raise RecordingError("duplicate_physical_camera")
            api._client_id = self.client_ids.get(identity, api._client_id)
            api._client_id_error = self.client_id_errors.get(identity, getattr(api, "_client_id_error", None))
            manager = RecordingManager(api)
            self.managers[entry.entry_id] = manager
            self.identities[entry.entry_id] = identity
            if entry.options.get(OPTION, False):
                self.enabled.add(entry.entry_id)

    async def detach(self, entry_id):
        self.enabled.discard(entry_id)
        if entry_id not in self._detaching:
            if entry_id not in self.managers:
                return
            self._detaching[entry_id] = asyncio.create_task(self._detach(entry_id))
        await asyncio.shield(self._detaching[entry_id])

    async def _detach(self, entry_id):
        # Keep the physical identity occupied throughout cleanup. Different
        # cameras still close concurrently; only this camera is reserved.
        manager = self.managers.get(entry_id)
        if manager:
            identity = self.identities[entry_id]
            try:
                await self.thumbnails.close_camera(entry_id)
                await manager.close()
            finally:
                if manager.api._client_id is not None:
                    self.client_ids[identity] = manager.api._client_id
                else:
                    self.client_ids.pop(identity, None)
                if failure := getattr(manager.api, "_client_id_error", None):
                    self.client_id_errors[identity] = failure
                else:
                    self.client_id_errors.pop(identity, None)
                self.managers.pop(entry_id, None)
                self.identities.pop(entry_id, None)
                self._detaching.pop(entry_id, None)

    async def _shutdown(self, _event):
        self._closing = True
        await asyncio.gather(*(self.detach(eid) for eid in list(self.managers)))


async def async_attach_recordings(hass, entry, api, info):
    if DATA_KEY not in hass.data:
        hass.data[DATA_KEY] = RecordingRegistry(hass)
    await hass.data[DATA_KEY].attach(entry, api, info)
