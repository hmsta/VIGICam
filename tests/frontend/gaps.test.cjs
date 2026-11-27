/* Synchronized gap skipping, tested with fake camera controls only. */
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {createPreviewServer}=require('./serve.cjs');
(async()=>{
  const server=createPreviewServer();await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHANNEL?{channel:process.env.PLAYWRIGHT_CHANNEL}:{})});
  const tests=[
    ['playback controls sit below video with no redundant Stop button',async page=>{
      assert.equal(await page.getByRole('button',{name:'Stop',exact:true}).count(),0);
      const play=await page.getByRole('button',{name:'▶ Play',exact:true}).boundingBox();
      const grid=await page.locator('.grid').boundingBox(), coverage=await page.locator('.timeline-title').boundingBox();
      const speed=await page.getByLabel('Playback speed',{exact:true}).boundingBox();
      assert(play.y>=grid.y+grid.height && play.y+play.height<=coverage.y);
      assert(speed.x>play.x+play.width && Math.abs(speed.y-play.y)<10);
    }],
    ['native speed restarts after stop and carries into following clips',async page=>{
      await page.getByLabel('Playback speed',{exact:true}).selectOption('2');
      await page.evaluate(async()=>{await card.play();await settle();});
      await page.evaluate(async()=>{await card.setPlaybackSpeed(4);await settle();});
      const controls=await page.evaluate(()=>calls.filter(c=>['start','stop'].includes(c.body?.action)).map(c=>({action:c.body.action,speed:c.body.speed})));
      assert.deepEqual(controls,[{action:'start',speed:2},{action:'stop',speed:undefined},{action:'start',speed:4}]);
      await page.evaluate(async()=>{card.finishCamera('camera-0');await settle();});
      assert.equal(await page.evaluate(()=>card.tiles.get('camera-1').video.playbackRate),1);
      assert.equal(await page.evaluate(()=>card.players.get('camera-1').speed),4);
      await page.getByRole('button',{name:'Ⅱ Pause',exact:true}).click();
      await page.waitForFunction(()=>card.players.size===0 && card.stopping.size===0);
      await page.reload();await page.getByText('34 recording segments',{exact:false}).waitFor();
      assert.equal(await page.getByLabel('Playback speed',{exact:true}).inputValue(),'4');
    }],
    ['native media time maps to recording time without multiplying browser rate',async page=>{
      const result=await page.evaluate(async()=>{
        await card.setPlaybackSpeed(4);await card.play();await settle();
        const item=card.players.get('camera-0');item.actual=base+100;
        Object.defineProperty(item.tile.video,'currentTime',{configurable:true,value:2});
        card.updateTime('camera-0');
        return {epoch:card.epoch,rate:item.tile.video.playbackRate,stamp:item.tile.stamp.textContent};
      });
      assert.equal(result.epoch,baseValue+108);assert.equal(result.rate,1);
    }],
    ['rapid speed changes wait for release and Pause cancels restart',async page=>{
      const result=await page.evaluate(async()=>{
        await card.play();await settle();
        const original=card._hass.callApi;let release;
        card._hass.callApi=async(m,p,b)=>{if(b?.action==='stop')await new Promise(r=>release=r);return original(m,p,b);};
        const first=card.setPlaybackSpeed(4),second=card.setPlaybackSpeed(2);
        while(!release)await Promise.resolve();
        const before=starts().length,pause=card.pause();release();
        await Promise.all([first,second,pause]);await settle();
        return {before,after:starts().length,playing:card.playing,speed:card.playbackSpeed};
      });
      assert.deepEqual(result,{before:1,after:1,playing:false,speed:2});
    }],
    ['unconfirmed camera stop does not block a speed change',async page=>{
      const result=await page.evaluate(async()=>{
        await card.play();await settle();
        const original=card._hass.callApi;
        card._hass.callApi=async(m,p,b)=>b?.action==='stop'?{state:'idle',reason:null,release_confirmed:false}:original(m,p,b);
        await card.setPlaybackSpeed(4);await settle();
        return {starts:starts().length,failed:card.failedCameras.has('camera-0'),speed:card.players.get('camera-0')?.speed};
      });
      assert.equal(result.starts,2);
      assert.equal(result.speed,4);
      assert.equal(result.failed,false);
    }],
    ['ten-second events are substantial blocks on desktop and phone',async page=>{
      await page.evaluate(async()=>{card.windowHours=0;await card.seek(base+100);});
      const first=page.locator('.clip').first();
      await first.scrollIntoViewIfNeeded();
      let box=await first.boundingBox();assert(box.width>=60&&box.width<=85);assert.equal(box.height,40);
      assert.equal(await page.locator('.overview-event').count(),4);
      await page.screenshot({path:path.resolve(__dirname,'../../tmp/recordings-short-events-desktop.png'),fullPage:true});
      await page.setViewportSize({width:390,height:844});
      await page.waitForFunction(()=>Math.abs(card.timelineBounds[1]-card.timelineBounds[0]-card.detailDuration())<1);
      box=await first.boundingBox();assert(box.width>=60&&box.width<=85);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      await page.screenshot({path:path.resolve(__dirname,'../../tmp/recordings-short-events-mobile.png'),fullPage:true});
    }],
    ['shared gaps snap forward without autoplay',async page=>{
      const result=await page.evaluate(async()=>{await card.seek(base+115);return {epoch:card.epoch,starts:starts(),labels:[...card.tiles.values()].map(t=>t.status.textContent)};});
      assert.equal(result.epoch,baseValue+120);assert.deepEqual(result.starts,[]);
      assert(result.labels[0].startsWith('Next recording'));assert.equal(result.labels[1],'Ready · press Play');
    }],
    ['camera with footage keeps its time while another waits',async page=>{
      const result=await page.evaluate(async()=>{await card.seek(base+102);await card.play();await settle();return {epoch:card.epoch,starts:starts(),waiting:card.tiles.get('camera-1').status.textContent};});
      assert.equal(result.epoch,baseValue+102);assert.deepEqual(result.starts,[{id:'camera-0',start:baseValue+102}]);
      assert(result.waiting.startsWith('Next recording'));
    }],
    ['completion skips only a shared gap and never loops at the end',async page=>{
      const result=await page.evaluate(async()=>{
        await card.seek(base+102);await card.play();await settle();
        card.finishCamera('camera-0');await settle();
        const second={epoch:card.epoch,active:[...card.players.keys()]};
        card.finishCamera('camera-1');await settle();
        const third={epoch:card.epoch,active:[...card.players.keys()]};
        card.finishCamera('camera-0');card.finishCamera('camera-1');await settle();
        return {second,third,playing:card.playing,starts:starts()};
      });
      assert.deepEqual(result.second,{epoch:baseValue+120,active:['camera-1']});
      assert.deepEqual(result.third,{epoch:baseValue+200,active:['camera-0','camera-1']});
      assert.equal(result.playing,false);assert.equal(result.starts.length,4);
    }],
    ['joining camera does not restart an existing stream',async page=>{
      const result=await page.evaluate(async()=>{
        card.catalogues.get('camera-0').segments=[{start:base+100,end:base+140,event:26}];
        await card.seek(base+102);await card.play();await settle();const owner=card.players.get('camera-0');
        card.epoch=base+120;card.schedulePlayback();await settle();
        return {same:card.players.get('camera-0')===owner,starts:starts()};
      });
      assert(result.same);assert.deepEqual(result.starts,[{id:'camera-0',start:baseValue+102},{id:'camera-1',start:baseValue+120}]);
    }],
    ['manual stop during pending cleanup cancels automatic continuation',async page=>{
      const result=await page.evaluate(async()=>{
        await card.seek(base+102);await card.play();await settle();
        const original=card._hass.callApi;let release;
        card._hass.callApi=async(m,p,b)=>{if(b?.action==='stop') await new Promise(r=>release=r);return original(m,p,b);};
        card.finishCamera('camera-0');const stopping=card.stop();
        while(!release) await Promise.resolve();release();await stopping;await settle();
        return {playing:card.playing,starts:starts()};
      });
      assert.equal(result.playing,false);assert.equal(result.starts.length,1);
    }],
    ['uncertain camera stop allows the next event request',async page=>{
      const result=await page.evaluate(async()=>{
        await card.select(['camera-0']);await card.seek(base+102);await card.play();await settle();
        const original=card._hass.callApi;
        card._hass.callApi=async(m,p,b)=>b?.action==='stop'?{state:'idle',reason:null,release_confirmed:false}:original(m,p,b);
        card.finishCamera('camera-0');await settle();return {starts:starts(),playing:card.playing,label:card.tiles.get('camera-0').status.textContent};
      });
      assert.equal(result.starts.length,2);assert.equal(result.playing,true);assert.doesNotMatch(result.label,/blocked/);
    }],
    ['turning skip gaps off preserves an exact empty timestamp',async page=>{
      await page.getByLabel('Skip gaps',{exact:true}).uncheck();
      const result=await page.evaluate(async()=>{await card.seek(base+115);await card.play();await settle();return {epoch:card.epoch,starts:starts(),playing:card.playing};});
      assert.equal(result.epoch,baseValue+115);assert.deepEqual(result.starts,[]);assert.equal(result.playing,false);
    }],
    ['small events have expanded hit areas and finer time windows',async page=>{
      await page.evaluate(async()=>{await card.seek(base+100);card.windowHours=1;card.renderTimeline();});
      const clip=page.locator('.clip').first();await clip.scrollIntoViewIfNeeded();const box=await clip.boundingBox();
      await page.mouse.click(box.x-5,box.y+box.height/2);
      await page.waitForFunction(()=>card.epoch===base+100);
      assert.equal(await page.getByLabel('Timeline window').locator('option').filter({hasText:'1 minute'}).count(),1);
    }],
  ];
  const baseValue=1793466000;let failed=0;
  try {
    for(const[name,run]of tests){
      const context=await browser.newContext();const page=await context.newPage(),errors=[];
      page.on('pageerror',e=>errors.push(e.message));
      await page.route('**/*',r=>new URL(r.request().url()).hostname==='127.0.0.1'?r.continue():r.abort());
      try{
        await page.goto(`http://127.0.0.1:${server.address().port}/?fakeplayer`);
        await page.getByText('51 recording segments',{exact:false}).waitFor();
        await page.evaluate(async base=>{
          window.base=base;await card.select(['camera-0','camera-1']);clearInterval(card.timer);clearInterval(card.heartbeatTimer);
          const segments=[[[100,110],[200,210]],[[120,130],[200,210]]];
          for(let i=0;i<2;i++)card.catalogues.set(`camera-${i}`,{start:base,end:base+86400,segments:segments[i].map(([s,e])=>({start:base+s,end:base+e,event:26}))});
          const original=card._hass.callApi;
          card._hass.callApi=async(m,p,b)=>{const result=await original(m,p,b);if(b?.action==='start'){const id=p.split('/')[2];result.end=Math.max(...card.catalogues.get(id).segments.filter(s=>s.start<=b.start&&b.start<s.end).map(s=>s.end));}return result;};
          window.starts=()=>calls.filter(c=>c.body?.action==='start').map(c=>({id:c.path.split('/')[2],start:c.body.start}));
          window.settle=async()=>{for(let n=0;n<12;n++){await Promise.all([card.playSetup,card.timelineWork,...card.stopping.values()]);await new Promise(r=>setTimeout(r,0));}};
          await card.seek(base+100);calls.length=0;
        },baseValue);
        await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
        await run(page);assert.deepEqual(errors,[]);console.log(`PASS: ${name}`);
      }catch(error){failed++;console.error(`FAIL: ${name}\n${error.stack}`);}
      finally{await page.evaluate(()=>card.stop()).catch(()=>{});await context.close();}
    }
  }finally{await browser.close();await new Promise(r=>server.close(r));}
  if(failed)process.exitCode=1;
})().catch(e=>{console.error(e);process.exitCode=1;});
