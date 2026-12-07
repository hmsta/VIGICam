/* Opt-in keyframe-aware buffer eviction for pinned mpegts.js 1.8.0.
 * Apply after patch-tail.cjs. SourceBuffer removal can extend to the next
 * keyframe, so a plain time cutoff may delete the frame currently playing.
 */
const fs = require('node:fs');
const path = require('node:path');
const file = path.join(__dirname, 'mpegts-1.8.0.js');
let source = fs.readFileSync(file, 'utf8').replace(/\r\n/g, '\n');
const patches = [
  ['appendMediaSegment=function(e){var t=e;', `appendMediaSegment=function(e){var t=e;
    if(this._config.vigiKeyframeSafeCleanup && t.type==="video"){
      var vigiPoints=this._vigiSyncPoints || (this._vigiSyncPoints=[]);
      for(var vigiPoint of (t.info && t.info.syncPoints || [])){
        var vigiTime=vigiPoint.pts/1000;
        if(Number.isFinite(vigiTime) && !vigiPoints.includes(vigiTime))vigiPoints.push(vigiTime);
      }
      var vigiBuffer=this._sourceBuffers.video;
      if(vigiBuffer && vigiBuffer.buffered.length){
        var vigiStart=vigiBuffer.buffered.start(0);
        this._vigiSyncPoints=vigiPoints.filter(function(p){return p>=vigiStart-.001;});
      }
    }`],
  ['a=!0;var d=e-this._config.autoCleanupMinBackwardDuration;this._pendingRemoveRanges[t].push({start:o,end:d})', `
    var d=e-this._config.autoCleanupMinBackwardDuration;
    if(this._config.vigiKeyframeSafeCleanup && t==="video"){
      var vigiEnd=o;
      for(var vigiPoint of (this._vigiSyncPoints || []))
        if(vigiPoint<=d && vigiPoint-.001>vigiEnd)vigiEnd=vigiPoint-.001;
      if(vigiEnd<=o)continue;
      d=vigiEnd;
    }
    a=!0;this._pendingRemoveRanges[t].push({start:o,end:d})`],
  ['e.prototype.flush=function(){for(var e in this._sourceBuffers)',
   'e.prototype.flush=function(){this._vigiSyncPoints=[];for(var e in this._sourceBuffers)'],
];
if (source.includes('vigiKeyframeSafeCleanup')) throw new Error('Already patched');
for (const [before, after] of patches) {
  if (source.split(before).length !== 2) throw new Error('Unexpected upstream source');
  source = source.replace(before, after.replace(/\s+/g, ' '));
}
fs.writeFileSync(file, source);
