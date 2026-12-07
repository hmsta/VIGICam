/* Real browser decoding of synthetic video with 12-second keyframe intervals.
 * Pace delivery so source-buffer eviction happens while playback is active.
 */
const assert=require('node:assert/strict');
const fs=require('node:fs'),http=require('node:http'),path=require('node:path');
const {chromium}=require('playwright');
(async()=>{
  const source=fs.readFileSync(path.join(__dirname,'fixtures/synthetic-long-gop.ts'));
  const vendor=fs.readFileSync(path.join(__dirname,'../../custom_components/vigicam/frontend/vendor/mpegts-1.8.0.js'));
  const html=`<video muted></video><script src="/decoder.js"></script><script>
    window.errors=[];window.removals=[];window.gaps=[];window.done=false;
    const video=document.querySelector('video'),remove=SourceBuffer.prototype.remove;
    SourceBuffer.prototype.remove=function(start,end){
      removals.push({start,end,time:video.currentTime});
      this.addEventListener('updateend',()=>{
        const time=video.currentTime;
        if(time>1 && !video.ended && !Array.from({length:this.buffered.length},(_,i)=>[this.buffered.start(i),this.buffered.end(i)]).some(([a,b])=>a<=time&&time<=b))
          gaps.push({time,buffer:Array.from({length:this.buffered.length},(_,i)=>[this.buffered.start(i),this.buffered.end(i)])});
      },{once:true});
      return remove.call(this,start,end);
    };
    const player=mpegts.createPlayer({type:'mpegts',isLive:true,hasAudio:false,url:'/video.ts'},
      {enableWorker:false,enableStashBuffer:false,lazyLoad:false,autoCleanupSourceBuffer:true,
       autoCleanupMaxBackwardDuration:20,autoCleanupMinBackwardDuration:5,
       vigiKeyframeSafeCleanup:${process.env.VIGI_TEST_OLD_CLEANUP !== '1'},vigiClipDuration:()=>36});
    player.on(mpegts.Events.ERROR,(...e)=>errors.push(e));
    video.addEventListener('ended',()=>{window.result={time:video.currentTime,frames:video.getVideoPlaybackQuality().totalVideoFrames};done=true;});
    player.attachMediaElement(video);player.load();video.playbackRate=4;player.play();
  </script>`;
  const server=http.createServer((req,res)=>{
    res.setHeader('Content-Type',req.url==='/decoder.js'?'text/javascript':req.url==='/video.ts'?'video/mp2t':'text/html');
    if(req.url!=='/video.ts'){res.end(req.url==='/decoder.js'?vendor:html);return;}
    const step=Math.ceil(source.length/80);let offset=0;
    const timer=setInterval(()=>{const next=Math.min(offset+step,source.length);res.write(source.subarray(offset,next));offset=next;if(offset===source.length){clearInterval(timer);res.end();}},75);
    res.on('close',()=>clearInterval(timer));
  });
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHANNEL?{channel:process.env.PLAYWRIGHT_CHANNEL}:{})});
  try{
    const page=await browser.newPage();
    await page.route('**/*',r=>new URL(r.request().url()).hostname==='127.0.0.1'?r.continue():r.abort());
    await page.goto('http://127.0.0.1:'+server.address().port+'/');
    await page.waitForFunction(()=>done||gaps.length,{},{timeout:18000});
    const state=await page.evaluate(()=>({done,result:window.result,errors,removals,gaps}));
    assert.deepEqual(state.errors,[]);
    assert(state.removals.length>0,'Test must exercise buffer removal');
    assert.deepEqual(state.gaps,[],'Cleanup must retain the current decoding keyframe');
    assert(state.done,'Recording must reach its end');
    assert(Math.abs(state.result.time-36)<0.1);
    assert(state.result.frames>=350,'Cleanup must not skip the remaining recording');
    console.log('PASS: long-GOP recording finishes with bounded, keyframe-safe buffer cleanup');
  }finally{await browser.close();await new Promise(r=>server.close(r));}
})().catch(e=>{console.error(e);process.exitCode=1;});
