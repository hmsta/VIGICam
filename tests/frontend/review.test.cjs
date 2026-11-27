/* Alternative UI regression tests. Synthetic metadata/frames only. */
const assert=require("node:assert/strict");
const {chromium}=require("playwright");
const {createPreviewServer}=require("./serve.cjs");
(async()=>{
 const server=createPreviewServer();await new Promise(r=>server.listen(0,"127.0.0.1",r));
 const browser=await chromium.launch({headless:true,channel:process.env.PLAYWRIGHT_CHANNEL||"chrome"});
 const tests=[
 ["opens on one camera, latest preview, no autoplay",async p=>{
   assert.equal(await p.evaluate(()=>card.selected.length),1);
   assert.equal(await p.evaluate(()=>card.playing),false);
   await p.waitForFunction(()=>!card.tiles.get("camera-0").preview.hidden);
   assert.equal(await p.evaluate(()=>card.epoch),await p.evaluate(()=>card.events().at(-1).start));
   assert.equal(await p.getByRole("button",{name:"Grid / Focus",exact:true}).count(),0);
 }],
 ["desktop player and event sidebar share one row",async p=>{
   const grid=await p.locator(".review-main").boundingBox(),panel=await p.locator(".event-panel").boundingBox();
   assert(panel.x>=grid.x+grid.width-1);assert(Math.abs(panel.y-grid.y)<2);
   assert(await p.evaluate(()=>card.timelineDetails.open));
   assert.equal(await p.evaluate(()=>card.shadowRoot.querySelector(".overview-toggle").open),false);
 }],
 ["click starts an event and labels it selected",async p=>{
   const button=p.locator(".event-card").first();
   await button.click();
   await p.waitForFunction(()=>card.players.size===1);
   assert.equal(await p.evaluate(()=>card.epoch),await p.evaluate(()=>card.events()[0].start));
   assert.equal(await button.getAttribute("aria-current"),"true");
 }],
 ["filters change sequence while comparison still follows common time",async p=>{
   const result=await p.evaluate(async()=>{
     await card.select(["camera-0","camera-1"]);
     await card.filterEvents("vehicle");
     const events=card.events();await card.openEvent(events[0]);
     await card.playSetup;
     const requests=card.events().every(e=>e.types.includes("vehicle"));
     const epoch=card.epoch;
     await card.stepEvent(1);
     return {requests,epoch,next:card.epoch,expected:events.find(e=>e.start>epoch).start,selected:card.selected.length};
   });
   assert(result.requests);assert.equal(result.next,result.expected);assert.equal(result.selected,2);
 }],
 ["focus changes without replacing players; reopening remembers only main",async p=>{
   await p.evaluate(async()=>{await card.select(["camera-0","camera-1"]);await card.openEvent(card.events()[1]);});
   const result=await p.evaluate(()=>{
     const players=[...card.players.values()];card.focusCamera("camera-1");
     return {same:players.every(x=>[...card.players.values()].includes(x)),main:card.mainCamera};
   });
   assert(result.same);assert.equal(result.main,"camera-1");
   await p.evaluate(()=>card.stop());await p.reload();await p.waitForFunction(()=>card?.ready&&!card.loading);
   assert.deepEqual(await p.evaluate(()=>card.selected),["camera-1"]);
 }],
 ["manual browsing stops event-list following",async p=>{
   await p.locator(".event-list").hover();await p.mouse.wheel(0,-200);
   await p.waitForFunction(()=>!card.followEvent);
   await p.getByRole("button",{name:"Show current event",exact:true}).click();
   assert.equal(await p.evaluate(()=>card.followEvent),true);
 }],
 ["no matches provides a clear empty state and disables Play",async p=>{
   await p.evaluate(()=>card.filterEvents("other"));
   await p.getByText("No events match this day and filter.",{exact:true}).waitFor();
   assert(await p.getByRole("button",{name:"▶ Play",exact:true}).isDisabled());
 }],
 ["failed previews leave usable events and playback",async p=>{
   await p.evaluate(()=>{
     card.cancelThumbnails(true);card.thumbnailProvider=async()=>{throw new Error("offline");};
     card.renderEvents(true);card.pumpThumbnails();
   });
   await p.getByText("Preview unavailable",{exact:true}).first().waitFor();
   await p.evaluate(()=>card.openEvent(card.events().at(-1)));
   await p.waitForFunction(()=>card.players.size===1);
 }],
 ["unavailable camera is reported without hiding another camera's events",async p=>{
   await p.evaluate(async()=>{
     const api=card._hass.callApi;
     card._hass.callApi=async(m,path,b)=>{
       if(m==="GET"&&path.startsWith("vigicam/recordings/camera-1?"))throw {body:{error:"camera_unavailable"}};
       return api(m,path,b);
     };
     await card.select(["camera-0","camera-1"]);
   });
   assert((await p.locator(".review-status").innerText()).includes("Camera unavailable"));
   assert(await p.locator(".event-card").count()>0);
 }],
 ["mobile stacks events and collapses timeline without overflow",async p=>{
   await p.setViewportSize({width:390,height:844});
   await p.waitForFunction(()=>card.narrow);
   const main=await p.locator(".review-main").boundingBox(),panel=await p.locator(".event-panel").boundingBox();
   assert(panel.y>=main.y+main.height-1);
   assert.equal(await p.evaluate(()=>card.timelineDetails.open),false);
   assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
   await p.screenshot({path:"tmp/review-mobile.png",fullPage:true});
 }],
 ["event list stays bounded for thousands of recordings",async p=>{
   await p.evaluate(()=>{
     const data=card.catalogues.get("camera-0"),start=data.start;
     data.segments=Array.from({length:2000},(_,i)=>({start:start+i*30,end:start+i*30+10,event:26}));
     card.chooseLatest();card.renderEvents(true);
   });
   assert.equal(await p.locator(".event-card").count(),100);
   await p.getByRole("button",{name:"↑ Earlier events",exact:true}).click();
   assert.equal(await p.locator(".event-card").count(),100);
 }],
 ];
 let failed=0;
 try{
  for(const [name,test]of tests){
   const context=await browser.newContext({viewport:{width:1440,height:1000}});
   const p=await context.newPage(),errors=[];p.on("pageerror",e=>errors.push(e.message));
   try{
    await p.goto("http://127.0.0.1:"+server.address().port+"/review?fakeplayer");
    await p.waitForFunction(()=>window.card?.ready&&!card.loading&&card.events().length>0);
    await test(p);assert.deepEqual(errors,[]);
    if(name.startsWith("desktop"))await p.screenshot({path:"tmp/review-desktop.png",fullPage:true});
    console.log("PASS:",name);
   }catch(e){failed++;console.error("FAIL:",name,e.stack);}
   finally{await p.evaluate(()=>card.stop()).catch(()=>{});await context.close();}
  }
 }finally{await browser.close();await new Promise(r=>server.close(r));}
 if(failed)process.exitCode=1;
})().catch(e=>{console.error(e);process.exitCode=1;});
