/* Export UI, authenticated transfer, cancellation and bounded browser memory. */
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const {createPreviewServer} = require('./serve.cjs');
(async()=>{
  const server=createPreviewServer(); await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHANNEL?{channel:process.env.PLAYWRIGHT_CHANNEL}:{})});
  const tests=[
    ['download uses an integer timestamp after a fractional pause',async page=>{
      const result=await page.evaluate(async()=>{
        card.epoch+=0.75; const expected=Math.floor(card.epoch);
        await card.downloadRecording('camera-0');
        return {expected,start:calls.find(c=>c.body?.action==='download').body.start};
      });
      assert.equal(result.start,result.expected);
    }],
    ['normal-speed export pauses playback and offers the original response as a file',async page=>{
      await page.evaluate(async()=>{await card.setPlaybackSpeed(4);await card.play();await card.playSetup;});
      await page.getByRole('button',{name:'Download selected recording from Reception'}).click();
      await page.waitForFunction(()=>!card.downloadJob && card.downloadUrl);
      const result=await page.evaluate(async()=>({bytes:[...new Uint8Array(await (await nativeFetch(card.downloadUrl)).arrayBuffer())],
        actions:calls.filter(c=>['stop','download'].includes(c.body?.action)).map(c=>c.body.action),
        request:window.mediaRequest,playing:card.playing,speed:card.playbackSpeed,
        filename:card.tiles.get('camera-0').saveLink.download}));
      assert.deepEqual(result.bytes,[0x47,1,2,3,4]);
      assert.deepEqual(result.actions,['stop','download','stop']);
      assert.equal(result.request.headers.Authorization,'Bearer synthetic-token');
      assert.equal(result.request.headers['X-VIGI-Lease'],'export-lease');
      assert.equal(result.playing,false); assert.equal(result.speed,4);
      assert.match(result.filename,/Reception-.*\.ts$/);
      const downloaded=page.waitForEvent('download');
      await page.getByRole('link',{name:'Save file'}).click();
      assert.equal((await downloaded).suggestedFilename(),result.filename);
    }],
    ['desktop writable closes after local cleanup completes',async page=>{
      await page.evaluate(()=>{
        window.writes=[];window.fileClosed=false;window.fileAborted=false;
        window.showSaveFilePicker=async()=>({createWritable:async()=>({write:async b=>writes.push(...b),close:async()=>{fileClosed=true;},abort:async()=>{fileAborted=true;}})});
      });
      await page.evaluate(()=>card.downloadRecording('camera-0'));
      assert.deepEqual(await page.evaluate(()=>({bytes:writes,closed:fileClosed,aborted:fileAborted,url:card.downloadUrl})),
        {bytes:[0x47,1,2,3,4],closed:true,aborted:false,url:null});
    }],
    ['picker cancellation allocates no camera session',async page=>{
      await page.evaluate(()=>{window.showSaveFilePicker=async()=>{throw new DOMException('Cancelled','AbortError');};});
      await page.evaluate(()=>card.downloadRecording('camera-0'));
      assert.equal(await page.evaluate(()=>calls.filter(c=>c.body?.action==='download').length),0);
      await page.getByText('Download cancelled',{exact:true}).waitFor();
    }],
    ['cancel during delayed reservation releases the eventual lease without fetching media',async page=>{
      await page.evaluate(()=>{
        const api=card._hass.callApi;
        card._hass.callApi=async(m,p,b)=>{if(b?.action==='download')await new Promise(r=>window.finishReservation=r);return api(m,p,b);};
        card.downloadRecording('camera-0');
      });
      await page.waitForFunction(()=>window.finishReservation);
      await page.getByRole('button',{name:'Download selected recording from Reception'}).click();
      await page.evaluate(async()=>{finishReservation();await card.downloadJob?.done;});
      assert.equal(await page.evaluate(()=>window.mediaRequest),undefined);
      assert.equal(await page.evaluate(()=>calls.filter(c=>c.body?.action==='stop').length),1);
      await page.getByText('Download cancelled',{exact:true}).waitFor();
    }],
    ['mid-transfer failure aborts a writable and never offers partial media',async page=>{
      await page.evaluate(()=>{
        window.fileClosed=false;window.fileAborted=false;
        window.showSaveFilePicker=async()=>({createWritable:async()=>({write:async()=>{},close:async()=>{fileClosed=true;},abort:async()=>{fileAborted=true;}})});
        window.fetch=async()=>({ok:true,body:{getReader:()=>({read:async()=>{throw new Error('Connection lost');},cancel:async()=>{},releaseLock(){}})}});
      });
      await page.evaluate(()=>card.downloadRecording('camera-0'));
      assert.deepEqual(await page.evaluate(()=>({closed:fileClosed,aborted:fileAborted,url:card.downloadUrl})),{closed:false,aborted:true,url:null});
      assert.equal(await page.evaluate(()=>calls.filter(c=>c.body?.action==='stop').length),1);
      await page.getByText('Connection lost',{exact:true}).waitFor();
    }],
    ['unconfirmed camera stop does not discard a complete recording',async page=>{
      await page.evaluate(()=>{const api=card._hass.callApi;card._hass.callApi=async(m,p,b)=>b?.action==='stop'?{state:'idle',reason:null,release_confirmed:false}:api(m,p,b);});
      await page.evaluate(()=>card.downloadRecording('camera-0'));
      assert.ok(await page.evaluate(()=>card.downloadUrl));
      await page.getByText('Recording ready',{exact:true}).waitFor();
    }],
    ['memory fallback stops at 128 MiB and releases the session',async page=>{
      await page.evaluate(()=>{
        const block=new Uint8Array(32*1024*1024);window.reads=0;
        window.fetch=async()=>({ok:true,body:{getReader:()=>({read:async()=>({done:++reads>5,value:block}),cancel:async()=>{},releaseLock(){}})}});
      });
      await page.evaluate(()=>card.downloadRecording('camera-0'));
      assert.equal(await page.evaluate(()=>card.downloadUrl),null);
      assert.equal(await page.evaluate(()=>reads),5);
      await page.getByText('This browser supports downloads up to 128 MiB.',{exact:false}).waitFor();
      assert.equal(await page.evaluate(()=>calls.filter(c=>c.body?.action==='stop').length),1);
    }],
    ['navigation cancels a transfer and blocks new playback until cleanup',async page=>{
      await page.evaluate(()=>{
        window.fetch=async(_,options)=>({ok:true,body:{getReader:()=>({read:()=>new Promise((_,reject)=>options.signal.addEventListener('abort',()=>reject(new DOMException('Cancelled','AbortError')))),cancel:async()=>{},releaseLock(){}})}});
        card.downloadRecording('camera-0');
      });
      await page.waitForFunction(()=>calls.some(c=>c.body?.action==='download'));
      await page.evaluate(async()=>{await card.play();await card.changeDay('2026-10-30');});
      assert.equal(await page.evaluate(()=>card.downloadJob),null);
      assert.equal(await page.evaluate(()=>calls.filter(c=>c.body?.action==='start').length),0);
      assert.equal(await page.evaluate(()=>calls.filter(c=>c.body?.action==='stop').length),1);
    }],
  ];
  try {
    for(const [name,test] of tests){
      const page=await browser.newPage({viewport:{width:1100,height:900}}), errors=[];
      page.on('pageerror',e=>errors.push(e.message));
      await page.goto(`http://127.0.0.1:${server.address().port}/?fakeplayer`);
      await page.waitForFunction(()=>window.card?.ready&&!card.loading);
      await page.evaluate(async()=>{
        window.showSaveFilePicker=undefined;window.nativeFetch=window.fetch;
        await card.select(['camera-0']);await card.seek(card.catalogues.get('camera-0').segments[0].start+15);
        calls.length=0;
        const api=card._hass.callApi;
        card._hass.callApi=async(m,p,b)=>{if(b?.action==='download'){calls.push({method:m,path:p,body:b});return {lease:'export-lease'};}return api(m,p,b);};
        window.fetch=async(url,options)=>{window.mediaRequest={url,headers:options.headers};return new Response(new Uint8Array([0x47,1,2,3,4]),{headers:{'Content-Type':'video/mp2t'}});};
      });
      try {await test(page);assert.deepEqual(errors,[]);console.log(`PASS: ${name}`);}
      finally {await page.close();}
    }
  } finally {await browser.close();await new Promise(r=>server.close(r));}
})().catch(error=>{console.error(error);process.exitCode=1;});
