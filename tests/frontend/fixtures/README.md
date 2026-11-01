# Synthetic decoder fixture

`synthetic-tail.ts` contains eight generated gray 128×72 frames at 2 fps.
It contains no camera footage. Generated locally with PyAV 19/libx264, yuv420p,
no B frames, GOP 2, ultrafast/zerolatency, MPEG-TS `omit_video_pes_length=1`.
The zero-length final video PES exercises the decoder's end-of-stream flush.
