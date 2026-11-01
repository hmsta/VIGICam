/* Reproducible, opt-in EOF fix for the pinned mpegts.js 1.8.0 distribution.
 * Run with Node beside the pristine distribution. Upstream license unchanged.
 */
const fs = require('node:fs');
const path = require('node:path');
const file = path.join(__dirname, 'mpegts-1.8.0.js');
let source = fs.readFileSync(file, 'utf8');
const patches = [
  ['_onIOComplete=function(e){var t=e+1;', `_onIOComplete=function(e){
    if(this._config.vigiClipDuration && this._demuxer && this._remuxer){
      var vigiDemux=this._demuxer;
      if(vigiDemux.pmt_ && vigiDemux.pes_slice_queues_){
        for(var vigiPid of [vigiDemux.pmt_.common_pids.h264,vigiDemux.pmt_.common_pids.h265]){
          var vigiQueue=vigiDemux.pes_slice_queues_[vigiPid];
          if(vigiQueue && vigiQueue.total_length && (vigiQueue.expected_length===0 || vigiQueue.expected_length===vigiQueue.total_length))
            vigiDemux.emitPESSlices(vigiQueue,{pid:vigiPid,stream_type:vigiDemux.pmt_.pid_stream_type[vigiPid]});
        }
        if(vigiDemux.video_track_ && vigiDemux.video_track_.samples.length)
          this._remuxer._remuxVideo(vigiDemux.video_track_,true);
      }
    }
    var t=e+1;`],
  ['if(b){var L=new Oe.d(A,R,T,u.dts,!0);', `
    if(t && y===r.length-1 && l==null && this._config.vigiClipDuration){
      var vigiEnd=this._config.vigiClipDuration()*1000;
      if(Number.isFinite(vigiEnd) && vigiEnd>A)T=Math.max(T,vigiEnd-A);
    }
    if(b){var L=new Oe.d(A,R,T,u.dts,!0);`],
];
if (source.includes('vigiClipDuration')) throw new Error('Already patched');
for (const [before, after] of patches) {
  if (source.split(before).length !== 2) throw new Error('Unexpected upstream source');
  source = source.replace(before, after.replace(/\s+/g, ' '));
}
fs.writeFileSync(file, source);
