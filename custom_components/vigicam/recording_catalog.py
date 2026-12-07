"""On-demand SD metadata. No periodic polling, media downloads or disk cache."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from time import monotonic
from urllib.parse import unquote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .api import VIGICamera, VIGIError


class RecordingError(VIGIError):
    """A stable, credential-free error suitable for the viewer."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def error_reason(error: Exception) -> str:
    if hasattr(error, "reason"):
        return error.reason
    return {
        -71101: "camera_client_limit", -71102: "camera_playback_busy",
        -71103: "camera_client_invalid", -71104: "no_recording",
        -71105: "recording_search_failed", -52405: "camera_playback_busy",
    }.get(getattr(error, "code", None), "camera_unavailable")


@dataclass(frozen=True, order=True)
class Segment:
    start: int
    end: int
    event: int


def playback_earliest_start(segments: list[dict], start: int, speed: int = 1) -> int:
    """Allow keyframe lead-in only through verified continuous recording coverage."""
    lower = start - max(5, 2 * speed)
    earliest = start
    for segment in sorted(segments, key=lambda s: s["start"], reverse=True):
        if segment["start"] <= earliest <= segment["end"]:
            earliest = max(lower, segment["start"])
            if earliest == lower:
                break
    return earliest


def day_bounds(day: date, timezone: str) -> tuple[int, int]:
    zone = ZoneInfo(timezone)
    try:
        return (
            int(datetime.combine(day, time(), zone).timestamp()),
            int(datetime.combine(day + timedelta(days=1), time(), zone).timestamp()),
        )
    except (OverflowError, OSError) as exc:
        raise ValueError("Unsupported recording date") from exc


def parse_segments(value: object) -> list[Segment]:
    """Unwrap only known result/index containers; malformed data is not 'empty'."""
    result: list[Segment] = []

    def visit(node: object, depth: int = 0) -> None:
        if depth > 8:
            raise RecordingError("invalid_catalogue")
        if isinstance(node, list):
            for item in node:
                visit(item, depth + 1)
        elif isinstance(node, dict):
            if "startTime" in node or "endTime" in node:
                try:
                    if any(type(node.get(k)) not in (int, str) for k in ("startTime", "endTime", "vedio_type")):
                        raise ValueError
                    start, end, event = (int(node[k]) for k in ("startTime", "endTime", "vedio_type"))
                    if not 0 < start < end < 2**40:
                        raise ValueError
                except (KeyError, TypeError, ValueError) as exc:
                    raise RecordingError("invalid_catalogue") from exc
                result.append(Segment(start, end, event))
            else:
                for key, child in node.items():
                    if key.startswith(("search_video_results", "index")):
                        visit(child, depth + 1)
                    else:
                        raise RecordingError("invalid_catalogue")
        else:
            raise RecordingError("invalid_catalogue")

    visit(value)
    return result


class RecordingCatalog:
    """A bounded cache per physical camera; concurrent identical reads coalesce."""

    def __init__(self, api: VIGICamera, *, ttl: float = 60):
        self.api = api
        self.ttl = ttl
        self._cache: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()
        self._pending: dict[tuple, asyncio.Task] = {}
        self._closed = False

    async def get(self, day: date, timezone: str, *, refresh: bool = False) -> dict:
        if self._closed or not getattr(self.api, "_identity_valid", True):
            raise RecordingError("camera_unavailable")
        key = (day, timezone)
        cached = self._cache.get(key)
        if cached and (self.api.sd_lock.locked() or (not refresh and monotonic() - cached[0] < self.ttl)):
            self._cache.move_to_end(key)
            return {**cached[1], "stale": monotonic() - cached[0] >= self.ttl}
        if key not in self._pending:
            if self.api.sd_lock.locked():
                raise RecordingError("playback_busy")
            # Keep outstanding distinct queries bounded too.
            if len(self._pending) >= 2:
                raise RecordingError("catalogue_busy")
            task = asyncio.create_task(self._load(day, timezone))
            self._pending[key] = task

            def finished(done: asyncio.Task) -> None:
                self._pending.pop(key, None)
                if not done.cancelled() and done.exception() is None and not self._closed:
                    self._cache[key] = (monotonic(), done.result())
                    while len(self._cache) > 8:
                        self._cache.popitem(last=False)

            task.add_done_callback(finished)
        return await asyncio.shield(self._pending[key])

    async def _load(self, day: date, timezone: str) -> dict:
        start, end = day_bounds(day, timezone)
        async with asyncio.timeout(45), self.api.sd_lock:
            clock = await self.api.get("system", ["basic", "clock_status"])
            try:
                camera_zone = ZoneInfo(unquote(clock["basic"]["zone_id"]))
            except (KeyError, TypeError, ZoneInfoNotFoundError) as exc:
                # Guessing the camera timezone can omit clips around midnight.
                raise RecordingError("camera_timezone_unknown") from exc
            first = datetime.fromtimestamp(start, camera_zone).date()
            last = datetime.fromtimestamp(end - 1, camera_zone).date()
            segments: set[Segment] = set()
            camera_day = first
            while camera_day <= last:
                seen_pages: set[tuple] = set()
                for page in range(200):
                    response = await self.api.sd_query("playback", "search_video_utility", {
                        "date": camera_day.strftime("%Y%m%d"),
                        "start_index": page * 50, "end_index": page * 50 + 49,
                        "channel": 0, "all_event": 1,
                    }, id_field="id")
                    payload = response.get("playback", {})
                    if "search_video_results" not in payload:
                        raise RecordingError("invalid_catalogue")
                    rows = parse_segments(payload["search_video_results"])
                    fingerprint = tuple(rows)
                    if rows and fingerprint in seen_pages:
                        raise RecordingError("catalogue_pagination_stalled")
                    seen_pages.add(fingerprint)
                    segments.update(s for s in rows if s.start < end and s.end > start)
                    if len(rows) < 50:
                        break
                else:
                    raise RecordingError("catalogue_too_large")
                camera_day += timedelta(days=1)
        return {"date": day.isoformat(), "timezone": timezone, "start": start, "end": end,
                "segments": [asdict(s) for s in sorted(segments)], "stale": False}

    async def close(self) -> None:
        self._closed = True
        self._cache.clear()
        tasks = list(self._pending.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
