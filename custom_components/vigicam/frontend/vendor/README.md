# Bundled video decoder

`mpegts-1.8.0.js` is based on the browser distribution from
[mpegts.js 1.8.0](https://github.com/xqq/mpegts.js/tree/v1.8.0),
retrieved from `https://cdn.jsdelivr.net/npm/mpegts.js@1.8.0/dist/mpegts.js`.
It is served locally by HA; the card does not load a CDN at runtime.

Upstream SHA-256: `e998f7a6cec5fcab56ac14e8c22d61a42565c1ebf7174b3fda078343eda6cab0`

Patched SHA-256: `c867e7bc9628c85814f1e567d7ffaad072f9858765ab52b2f4d773c4094d57c1`

Local changes are reproducible with `node patch-tail.cjs` against the pristine
distribution. When the card supplies `vigiClipDuration`, EOF flushes complete
pending H.264/HEVC PES packets, remuxes the final video sample and holds the last
frame to the validated clip duration. Upstream otherwise leaves the final
unbounded PES queued and uses the normal source frame duration for a sparse tail.
The option is used only for native fast playback, with workers disabled; normal
playback follows upstream behavior. The synthetic `tail.test.cjs` checks all eight
frames and the full four-second presentation duration without a camera.

The upstream Apache-2.0 license is preserved in `LICENSE-mpegts.txt`.
Upstream copyright/license notices remain in the distribution. This library
transmuxes incoming MPEG-TS for Media Source Extensions. It does not guarantee
that a browser or phone can decode the camera's HEVC recording profile.
