# Experimental SD recordings viewer

This development branch contains an experimental implementation. The HA boundary
targets Core **2026.7.4**. Offline tests exercise actual Python modules with
synthetic responses, loopback sockets and the custom card in Chrome. A limited
physical-camera check on 2026-11-01 also verified listing, real 2560x1440 decoding,
natural completion of a 24-second clip, explicit stop, in-clip seek, paused-frame
zoom and competing-viewer rejection on a C340-W V2.20 / firmware 2.2.3 Build
20260616. Every tested session received a successful stop acknowledgement.
This used a local development harness (excluded from Git), with a simulated
HA boundary. Full HA setup, mobile decoding and long-running reliability remain
unverified.

## What is implemented

- Single-camera event review is the default. Today opens for the last main
  camera; saved comparison cameras are not restored. Camera selection, saved
  groups and synchronized multi-camera comparison remain available.
- The sidebar combines selected cameras' events chronologically, with genuine
  recording thumbnails, start times, durations and detection labels. Clicking
  an event starts playback at its timestamp. Person/Vehicle/Other and time-range
  filters govern event navigation and continuation.
- Playback controls sit beneath the videos. The draggable timeline remains
  available, with a collapsible day overview. Mobile stacks the event list
  beneath the player and collapses the detailed timeline initially.
- Preferences are scoped by HA user, browser and `view_id`. One camera is
  selected automatically; multiple cameras use a chooser unless configured.
- Recording searches only for selected cameras. Opening the card does not start
  video. The visible page refreshes metadata every minute, with manual refresh.
  The browser limits catalogue requests to two at a time.
- At most eight cached days per camera in memory, a 60-second TTL, and coalesced
  identical queries. During playback, existing cached coverage is available;
  a new uncached search reports busy. No persistent recording index.
- Camera-local day conversion, DST-aware resort day boundaries, bounded
  pagination, duplicate-page detection, raw event codes, and explicit errors
  instead of treating a failed query as an empty day.
- Manual playback, selected-camera timelines, next/latest event navigation,
  and a single draggable event timeline beneath a fixed center playhead. Dragging
  any camera row moves all rows together; seeking happens once on release, with
  playback resumed if it was running. Tap an event to select its start, or focus
  a row and use arrow keys (5 seconds, Shift for 1 minute) and Home/End. A thin
  camera-colored day overview navigates the detailed rows. The default **Fit
  short events** scale adapts to clip lengths and viewport width; typical short
  clips occupy about 72 pixels, with 40-pixel-high blocks and duration labels.
  Explicit 1-minute through 24-hour windows remain available.
- A single Play/Pause button sits below the videos, above Recording coverage.
  The adjacent speed selector offers native camera **1×, 2× and 4×** playback,
  saved across clips. The browser stays at 1× because the camera already scales
  video timestamps; recording time advances by the selected native multiplier.
  Speed changes complete bounded cleanup, then restart at
  the shared recording time with a fresh decoder and the same numeric client ID.
  Rapid changes coalesce through navigation cancellation; Pause cancels restart.
  Missing stop acknowledgements do not latch a block. Higher speeds show fewer frames.
  Physical Chrome checks on the lab camera played a 24-second clip in about
  13 seconds at 2× and 6 seconds at 4×, and verified return to normal playback.
  8× is deliberately unavailable: camera output decodes but browser timing is
  not yet qualified. A subsequent physical check played four recordings (84s
  total) at 4× in about 23s, skipping gaps and confirming every stop. Long
  recordings, other firmware and mobile remain unverified.
- **Skip gaps** is on by default and saved per viewer. Selecting an empty time
  snaps forward to the next recording across the selected cameras. Playback
  continues through subsequent clips and jumps only gaps shared by all cameras;
  cameras with footage continue while others wait or join at the common time.
  A joining camera does not restart streams already playing. Pause cancels
  queued continuation. A missing stop acknowledgement does not prevent the next
  event request; actual playback errors stop continuation for that camera. There is no wrap to the day's beginning. Turning the
  option off preserves exact empty-time selection and stops at a shared gap.
  Opening the card still never starts video; it positions on available footage
  (the latest event if there is no later footage). Exact frame synchronization
  is not implemented.
- Per-tile digital zoom (1–8×), pan, wheel/pinch gestures and keyboard controls.
  Pause captures one decoded frame in browser memory and releases the camera;
  it can still be zoomed. Resume reconnects at the saved displayed position,
  with a short buffering delay. No camera lease is intentionally retained while
  paused. The experimental 60-second pause grace period was withdrawn after
  a user-reported unconfirmed release during browser reload.
- Camera SD → bounded HA memory relay → authenticated browser player. No clip
  files, video downloads to HA storage, background video cache, or server-side
  transcode. The initial player is muted and requests video-only decoding;
  the TS relay does not filter audio packets.

## Downloading an event

Select an event on the timeline and use **Download** below that camera's video.
This pauses playback across the card, then exports the complete indexed segment
containing the selected time (bounded to the displayed day). The server chooses
the interval from its catalogue; client-supplied end times are not accepted.
An overlapping segment is chosen deterministically by earliest start, then end.
The file is MPEG-TS (`.ts`) with the recorded compressed video and any camera
audio packets. No resolution change, re-encoding, digital zoom or accelerated
playback is applied. A player supporting the recorded codecs is required;
vendor audio support is not guaranteed. This is a recording export, not a
byte-for-byte backup of the camera's SD filesystem.

The first version uses the verified normal-speed playback transport. Transfer
can take roughly the clip's duration. The camera's separate native `download`
command has not been qualified on this lab firmware and is not used yet.

Chrome with the File System Access API writes to a user-selected file using
bounded buffers. Other browsers accumulate at most **128 MiB** in browser RAM,
then offer **Save file**. Larger transfers in those browsers are cancelled with
an explicit message. Keep the card visible until the transfer finishes; Cancel,
changing the selected time/date/cameras, hiding the page and leaving the card
cancel the transfer and release the camera. HA never stores a clip on disk.
Only one download runs per card, sharing the existing exclusive per-camera gate
with playback and SD searches. The same numeric camera client ID is reused.

Download routes require HA authentication, camera read permission and the matching
viewer lease, all sent in headers. Transfer progress keeps the lease alive;
socket stalls and slow writers remain bounded. Natural completion releases the
camera immediately, without retaining a browser playback buffer lease. A timestamp
ending more than two seconds before the indexed end is rejected as incomplete
(the tolerance accommodates the camera's coarse timestamp markers). An incomplete
transfer terminates HTTP framing rather than offering a successful partial
download. A missing stop acknowledgement does not invalidate a complete file.
Browser code aborts incomplete file writes and only offers the Save link after
successful transfer and bounded local cleanup.

Synthetic Python/Chrome tests cover export bounds, authentication/ownership,
normal-speed selection, byte preservation, cancellation, partial transfers,
unconfirmed release, direct file writes and the fallback memory limit. A physical
Chrome check on 2026-11-01 exported a 16-second event from a mid-event selection:
5,604,280 bytes of MPEG-TS, independently decoded in RAM as 241 HEVC frames at
2560×1440 spanning 15.921 seconds. The competing viewer was rejected and the
camera acknowledged release. This test followed the bounded client-ID recovery
described below. Mobile saving, long transfers and exported audio remain unverified.

## Ownership and cleanup

Each physical camera has one manager, keyed by normalized MAC when available
(IP fallback). Duplicate entries cannot bypass that manager. Different cameras
may play simultaneously; another user/card/tab trying the same camera receives
busy. This does not control sessions opened outside this HA instance.

The camera's numeric client ID, its media session ID, the HA user and the
browser's playback lease are separate identifiers. Numeric client IDs are
allocated lazily and reused, including by the pre-existing event-image search.
There is no fallback to ID 1, rotation through guessed IDs, or retry loop on
capacity errors. An explicit `-71103` / `EIDINVALID` during a recording or event
image search permits one camera-issued replacement and one retry of that query.
The entire exchange holds the shared SD lock; reserved/active playback, downloads
and uncertain cleanup retain that lock and prevent recovery. Busy, capacity,
authentication and timeout failures do not trigger ID renewal. Media starts are
not automatically retried. A failed or cancelled replacement allocation or query
retry remains latched, preventing subsequent polls from allocating again. This
also blocks use of an unverified replacement ID for media. IDs and errors survive
config-entry reloads in memory; the lab journal additionally persists them to disk.
On 2026-11-01 this restored the lab camera from rejected ID 5 to camera-issued ID
10 and recovered all four catalogue entries, without a camera reboot.

Playback starts only after the owner attaches an authenticated media request.
Unattached leases expire after 15 seconds; attached viewers heartbeat every
10 seconds with a 45-second expiry. Page hiding/unmounting, Pause, navigation,
disconnects, startup failures and integration unload trigger bounded cleanup.
Cleanup is retained if its HTTP caller is cancelled. The WebSocket receiver
remains available for the stop acknowledgement while media is discarded.
When delivery finishes before the browser's buffer, the camera transport closes
after bounded cleanup, while the viewer lease remains held until playback ends,
Pause, expiry or unload. A second viewer cannot displace buffered playback.

Stop acknowledgement is diagnostic, not an admission requirement. After bounded
cleanup the local SD lock is released even if Wi-Fi drops the acknowledgement.
The next request reuses the existing client ID and the camera decides whether
its playback channel is available. An uncertain stop is logged and exposed as
`release_confirmed: false`; it never creates a permanent local block or survives
reload as an admission restriction. Recording searches can run again after cleanup.
An active viewer still owns its lease, and local SD operations remain serialized
to prevent overlapping requests and client-ID recovery races.

The code never allocates a new client ID to bypass a busy channel, guesses another
session ID, stops another user's session, reboots the camera, or sends reset
commands. Explicit invalid-client-ID responses retain their separate bounded
recovery logic. The numeric client-ID cache remains in memory across config-entry
reloads, but is not yet persisted across full HA process restarts.

## Time validation and media limits

The private transport uses TLS WebSocket port 8443, digest authentication,
multipart control messages, sequence acknowledgements and MPEG-TS media.
aiohttp handles the WebSocket upgrade, masking, fragmentation and ping/pong.
One receiver routes control responses separately from the bounded media queue.

Before relaying video, the adapter looks for the observed XFIT camera timestamp
in TS PID 0x1FFF. Missing timestamps, a different clip, backwards timestamps,
encrypted media or buffer overflow fail the playback. It stops at the indexed
interval's end. Seeking accepts at most five recording seconds (eight at 4×) of previous-keyframe preroll
(up to eight recording seconds at native 4x),
never before the server-validated recording segment. This camera returned one
second of preroll in the lab; the actual returned timestamp anchors playback.
Other timestamp conventions or larger preroll remain rejected for investigation.

The HA media queue holds eight parts of at most 512 KiB and backpressures the
socket when full. Stop wakes that wait to read its acknowledgement. Fast-mode
delivery is paced to approximately four playback seconds ahead, using camera
timestamps. Multipart buffering is limited to 1 MiB; pre-validation media is
limited to 1 MiB. The browser cleans up
old decoded buffers and stops if more than 30 seconds accumulates ahead of the
playhead. A slow connection produces an explicit failure, not a disk spool.

The lab firmware sometimes omits the initial fast-mode video PES presentation
timestamp. Its co-located PCR supplies the missing timestamp: the adapter reuses
five bytes of the adaptation field, preserving video bytes, packet length and
continuity. Existing timestamps and normal-speed packets are untouched. This
prevents an invalid initial timestamp from poisoning browser remux timing. The
correction relies on this firmware's PCR/video timing; other firmware needs
validation. Video is not transcoded.
The bundled decoder has a reproducible opt-in EOF patch for fast playback:
complete pending video PES packets and the final sparse frame are flushed, and
the final frame is held through the indexed clip end. Without it, short sparse
recordings can lose their final frames. See the vendor README and synthetic tail
test for the patch provenance and regression coverage.

mpegts.js 1.8.0 is bundled locally under its upstream license. HEVC support
depends on the browser, OS, hardware and recording profile. Chrome/Windows
decoding passed the limited camera checks above; the HA mobile app still needs
**actual decoding** tests. The mobile browser
layout test is not an Android/iOS video compatibility test.

## Installation for supervised HA testing

Installing the integration registers the bundled card automatically. It does not
create dashboards or start camera playback.

1. Install the reviewed integration in a test HA environment and restart HA.
2. In the camera integration's Configure dialog, enable **Recordings viewer
   (experimental, SD playback)** for the test camera. It defaults to off.
3. Refresh the dashboard/app frontend. The integration registers and versions
   `/vigicam-recordings/vigicam-recordings.js` automatically, reusing any manual
   entry for that path and removing duplicate entries. YAML resource lists remain
   untouched; the frontend module API loads the card in that mode.
4. Add the card:

```yaml
type: custom:vigicam-recordings-card
title: Resort recordings
view_id: resort
```

Choose cameras in the card and use **Save group** for groups such as Reception
or Pool area. Optional YAML `cameras` (list) and `groups` (name → list) use HA
config-entry IDs, not camera IPs or entity IDs. These seed browser defaults;
saved selections take precedence. Different `view_id` values have separate
saved preferences. Entity IDs in the existing live `picture-entity` cards do
not change.

HA authentication is required for all catalogue, control and media requests.
Non-admin users must have read access to an enabled camera entity belonging to
that entry. Admins can access an entry with its live entity disabled. The
backend also verifies the lease owner before stream attachment/stop/heartbeat.
Camera credentials, stok and media session IDs are never sent to the browser.
Responses use `no-store`; stream leases travel in headers rather than URLs.

The existing live stream is separate. This implementation does not forcibly
close HA live viewers. Whether live streams and playback can coexist reliably
on each firmware remains a required test.

## Other integration changes

Transient storage failures retain the last known SD presence and make the SD
entities unavailable. The old SD-missing Repairs heuristic and automatic
reload on SD transitions are removed. Existing instances of that repair are
cleared on setup. SD sensors remain registered through missing data so they
can recover without an integration reload.

The control API supports the observed `key_2`/`keyType` login variant while
preserving the older login form. Authentication refreshes are serialized.
Event-image queries and downloads share the SD operation gate. The older
event-image download protocol itself has not been rewritten; native recording
thumbnails are not implemented in this first pass.

## Validation and remaining work

Run `python -m pytest -q` after installing `tests/requirements.txt` in a virtual
environment. The frontend test instructions are in `tests/README.md`.
Generated screenshots stay under ignored `tmp/`; they contain synthetic data.

Offline lifecycle checks include delayed teardown and replacement playback,
reload during cleanup, malformed start/stop replies, bounded media backpressure,
foreign session headers and stale browser callbacks. Media failures discard
buffered video while retaining the control receiver for an acknowledged stop.
Only the matching start response can establish the session ID used for stop.

Before calling this production-ready, verify HA setup/unload/options and user
permissions in Core 2026.7.4; catalogue shapes/timezones on the actual firmware;
short/overlapping clips; timestamp alignment and seeks; real desktop/mobile
decoding; stop on every failure path; session reuse; and a second viewer getting
busy without harming the owner. Validate one camera before increasing the
selected-camera count. A 12-camera metadata view is not evidence of 12-stream
decode capacity.

Deferred: native recording thumbnails, audio, verified person/car event labels,
8×/higher native playback, precise frame synchronization, persistent safety journal, and manual
recovery/reboot UI. A missing recording thumbnail never triggers an extra
playback connection.

Automatic clip transitions and gap skipping have synthetic multi-camera browser
coverage plus a physical single-camera 4× run through four recordings. Real
multi-camera synchronization remains unverified.

API references used for the HA boundary:
[HA 2026.7.4 HTTP](https://github.com/home-assistant/core/blob/2026.7.4/homeassistant/components/http/__init__.py),
[authenticated views](https://github.com/home-assistant/core/blob/2026.7.4/homeassistant/helpers/http.py),
[entity permissions](https://github.com/home-assistant/core/blob/2026.7.4/homeassistant/auth/permissions/const.py),
[mpegts.js](https://github.com/xqq/mpegts.js/tree/v1.8.0).

## Event thumbnails and frontend structure

The public `vigicam-recordings.js` entry point registers the approved event-review
layout under the existing `custom:vigicam-recordings-card` type. Shared player
logic lives in `vigicam-player-base.js`. `vigicam-review.js` remains only a
compatibility alias for early review-card configurations; there is one default
card in the picker.

Catalogue responses add stable event IDs and normalized detection labels without
removing existing fields. The authenticated thumbnail endpoint resolves those
IDs against the server catalogue and enforces camera permissions. Native preview
requests use video-media metadata and camera-provided H.264 keyframes, decoded
by HA's FFmpeg dependency to JPEG in memory. This does not require an SD picture
partition or ordinary playback per thumbnail.

Preview work is sequential per camera and limited to two cameras concurrently.
Playback takes priority and cancels preview work. Images are cached in bounded
memory (128 per camera, 32 MiB overall); no video clips are stored on HA.
Missing previews do not hide events or prevent playback. Native Person/Vehicle
download codes are mapped separately from recording labels.

Physical checks verified thumbnails, resumed playback and a complete 15-second
export decoded as 149 frames. Sparse keyframes up to five recorded seconds
before the requested position (eight at 4x) are accepted only inside the
server-validated recording and remain hidden until the requested display time.
