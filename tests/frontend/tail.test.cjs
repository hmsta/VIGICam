/* Synthetic H.264 TS: eight gray frames at 2fps, zero-length video PES.
 * No cameras, credentials, recorded scenes, or external requests.
 */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const http=require('node:http');
const path=require('node:path');
const {chromium}=require('playwright');
(async()=>{
  const vendor=path.resolve(__dirname,'../../custom_components/vigicam/frontend/vendor/mpegts-1.8.0.js');
  const html=`<video muted></video><script src="/decoder.js"></script><script>
    window.done=false;window.errors=[];const video=document.querySelector('video');
    window.player=mpegts.createPlayer({type:'mpegts',isLive:true,hasAudio:false,url:'/video.ts'},
      {enableWorker:false,enableStashBuffer:false,vigiClipDuration:()=>4});
    player.on(mpegts.Events.ERROR,(...e)=>errors.push(e));
    video.onended=()=>{window.result={time:video.currentTime,frames:video.getVideoPlaybackQuality().totalVideoFrames};done=true;};
    player.attachMediaElement(video);player.load();player.play();
  </script>`;
  const server=http.createServer((req,res)=>{
    const file=req.url==='/decoder.js'?vendor:req.url==='/video.ts'?path.join(__dirname,'fixtures/synthetic-tail.ts'):null;
    res.setHeader('Content-Type',req.url==='/decoder.js'?'text/javascript':req.url==='/video.ts'?'video/mp2t':'text/html');
    res.end(file?fs.readFileSync(file):html);
  });
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHANNEL?{channel:process.env.PLAYWRIGHT_CHANNEL}:{})});
  try{
    const page=await browser.newPage();
    await page.route('**/*',r=>new URL(r.request().url()).hostname==='127.0.0.1'?r.continue():r.abort());
    await page.goto(`http://127.0.0.1:${server.address().port}/`);
    await page.waitForFunction(()=>done,{},{timeout:10000});
    const {result,errors}=await page.evaluate(()=>({result,errors}));
    assert.deepEqual(errors,[]);assert.equal(result.frames,8);assert(Math.abs(result.time-4)<0.1);
    console.log('PASS: final sparse PES/frame is decoded and held to clip end');
  }finally{await browser.close();await new Promise(r=>server.close(r));}
})().catch(e=>{console.error(e);process.exitCode=1;});
