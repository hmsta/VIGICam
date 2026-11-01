/* Event-row dragging against the real card and synthetic recordings only. */
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const {createPreviewServer} = require('./serve.cjs');
(async()=>{
  const server=createPreviewServer();
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHANNEL?{channel:process.env.PLAYWRIGHT_CHANNEL}:{})});
  try {
    const page=await browser.newPage({viewport:{width:1400,height:1100}}), errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',r=>new URL(r.request().url()).hostname==='127.0.0.1'?r.continue():r.abort());
    await page.goto(`http://127.0.0.1:${server.address().port}/?fakeplayer`);
    await page.getByText('51 recording segments',{exact:false}).waitFor();
    await page.getByLabel('Skip gaps',{exact:true}).uncheck();
    await page.getByRole('button',{name:'Latest',exact:true}).click();
    await page.getByLabel('Timeline window').selectOption('0.25');
    assert.equal(await page.locator('input[type=range]').count(),0);
    const lane=page.locator('.track-lane').first();
    const box=await lane.boundingBox(), before=await page.evaluate(()=>card.epoch);
    await page.mouse.move(box.x+box.width/2,box.y+20);
    await page.mouse.down();
    await page.mouse.move(box.x+box.width/2-80,box.y+20,{steps:8});
    assert.equal(await page.evaluate(()=>card.epoch),before,'do not commit a seek during dragging');
    assert(await page.evaluate(()=>card.timelineDrag.epoch>card.epoch));
    assert.equal(await page.evaluate(()=>calls.filter(c=>c.method==='POST').length),0,'idle dragging opens no media');
    await page.mouse.up();
    await page.waitForFunction(before=>card.epoch>before,before);
    const after=await page.evaluate(()=>card.epoch);
    assert(Math.abs(after-(before+80/box.width*900))<2,'drag shifts time by the lane scale');
    assert.deepEqual(await page.locator('.playhead').evaluateAll(lines=>lines.map(line=>line.style.left)),['50%','50%','50%']);
    const clip=page.locator('.clip').first(), clipStart=Number(await clip.getAttribute('data-start'));
    await clip.click();
    await page.waitForFunction(epoch=>card.epoch===epoch,clipStart);
    await lane.focus(); await page.keyboard.press('ArrowRight');
    await page.waitForFunction(epoch=>card.epoch===epoch+5,clipStart);
    await page.keyboard.press('Home');
    await page.waitForFunction(()=>card.epoch===card.catalogues.get('camera-0').start);
    // Keep the center playhead at midnight; dragging beyond the day clamps.
    const edge=await lane.boundingBox();
    await page.mouse.move(edge.x+edge.width/2,edge.y+20); await page.mouse.down();
    await page.mouse.move(edge.x+edge.width/2+100,edge.y+20,{steps:5}); await page.mouse.up();
    assert.equal(await page.evaluate(()=>card.epoch),await page.evaluate(()=>card.catalogues.get('camera-0').start));
    await page.evaluate(async()=>{await card.select(['camera-0']);await card.seek(card.catalogues.get('camera-0').segments[0].start+20);await card.play();});
    await lane.scrollIntoViewIfNeeded();
    const playing=await lane.boundingBox(), starts=await page.evaluate(()=>calls.filter(c=>c.body?.action==='start').length);
    await page.mouse.move(playing.x+playing.width/2,playing.y+20); await page.mouse.down();
    await page.mouse.move(playing.x+playing.width/2-8,playing.y+20,{steps:4});
    assert.equal(await page.evaluate(()=>calls.filter(c=>c.body?.action==='start').length),starts);
    await page.mouse.up();
    await page.waitForFunction(starts=>calls.filter(c=>c.body?.action==='start').length===starts+1,starts);
    await page.evaluate(()=>card.stop());
    // Touch swipe uses the same row, without a separate slider.
    await page.setViewportSize({width:390,height:844});
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    await lane.scrollIntoViewIfNeeded();
    const mobile=await lane.boundingBox(), epoch=await page.evaluate(()=>card.epoch);
    const cdp=await page.context().newCDPSession(page);
    await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:mobile.x+mobile.width/2,y:mobile.y+20}]});
    await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:mobile.x+mobile.width/2-25,y:mobile.y+20}]});
    await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
    await page.waitForFunction(epoch=>card.epoch>epoch,epoch);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    assert.deepEqual(errors,[]);
    console.log('Timeline checks passed: mouse/touch drag, fixed shared playhead, event clicks, keyboard, day bounds, seek once on release.');
  } finally {await browser.close();await new Promise(resolve=>server.close(resolve));}
})().catch(e=>{console.error(e);process.exitCode=1;});
