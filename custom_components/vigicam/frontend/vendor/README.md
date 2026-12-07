# Bundled video decoder

`mpegts-1.8.0.js` is based on the browser distribution from
[mpegts.js 1.8.0](https://github.com/xqq/mpegts.js/tree/v1.8.0),
retrieved from `https://cdn.jsdelivr.net/npm/mpegts.js@1.8.0/dist/mpegts.js`.
It is served locally by HA; the card does not load a CDN at runtime.

Upstream SHA-256: `e998f7a6cec5fcab56ac14e8c22d61a42565c1ebf7174b3fda078343eda6cab0`

Patched SHA-256 (LF line endings): `86b12726d8d2e6e1cecb2ac0119edf033753fcfb92ab7ded2e18d809a95d5fe0`

Local changes are reproducible with `node patch-tail.cjs` followed by
`node patch-cleanup.cjs` against the pristine distribution.
When the card supplies `vigiClipDuration`, EOF flushes complete
pending H.264/HEVC PES packets, remuxes the final video sample and holds the last
frame to the validated clip duration. Upstream otherwise leaves the final
unbounded PES queued and uses the normal source frame duration for a sparse tail.
The option is used only for native fast playback, with workers disabled; normal
playback keeps upstream EOF behavior. The synthetic `tail.test.cjs` checks all eight
frames and the full four-second presentation duration without a camera.

`vigiKeyframeSafeCleanup` applies to all recording playback. It tracks video sync
points and rounds backward-buffer removal down to a known keyframe, with a small
rounding margin. Browser removal otherwise extends forward to the next keyframe
and can delete the current playback position with long GOPs. Missing sync points
defer eviction; retained sync-point metadata is pruned with the buffered range
and reset on flush. The existing 20/5-second cleanup thresholds remain in effect,
with additional retention when decoding requires an older keyframe.
`cleanup.test.cjs` reproduces the failure with synthetic 12-second GOPs and paced
delivery, and checks that cleanup runs without removing the current frame.

The upstream Apache-2.0 license is preserved in `LICENSE-mpegts.txt`.
Upstream copyright/license notices remain in the distribution. This library
transmuxes incoming MPEG-TS for Media Source Extensions. It does not guarantee
that a browser or phone can decode the camera's HEVC recording profile.
