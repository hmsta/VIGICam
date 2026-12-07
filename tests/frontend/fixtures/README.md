# Synthetic decoder fixture

`synthetic-tail.ts` contains eight generated gray 128×72 frames at 2 fps.
It contains no camera footage. Generated locally with PyAV 19/libx264, yuv420p,
no B frames, GOP 2, ultrafast/zerolatency, MPEG-TS `omit_video_pes_length=1`.
The zero-length final video PES exercises the decoder's end-of-stream flush.

`synthetic-long-gop.ts` is 36 seconds of generated 160×90 test patterns at 10 fps,
with 12-second keyframe intervals. It contains no camera footage. Regenerate with:

```sh
ffmpeg -f lavfi -i testsrc2=size=160x90:rate=10:duration=36 -c:v libx264 -preset ultrafast -crf 30 -g 120 -keyint_min 120 -sc_threshold 0 -bf 0 -an -f mpegts synthetic-long-gop.ts
```

The browser cleanup test feeds this gradually while playing, exercising eviction
after 20 seconds. `VIGI_TEST_OLD_CLEANUP=1` disables the fix to reproduce the failure.
