/* Fault injection against the real card; no camera or external requests. */
const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const {createPreviewServer} = require("./serve.cjs");

(async () => {
  const server = createPreviewServer();
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  const url = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({headless:true, ...(process.env.PLAYWRIGHT_CHANNEL ? {channel:process.env.PLAYWRIGHT_CHANNEL} : {})});
  const tests = [
    ["Pause releases immediately and resume requests the displayed position", async page => {
      const result = await page.evaluate(async () => {
        await card.play(); const item=card.players.get('camera-0'), start=card.epoch;
        item.actual=start;
        Object.defineProperty(item.tile.video,'currentTime',{configurable:true,value:7.75});
        await card.pause();
        const released=card.players.size===0 && item.player.destroyed;
        const pausedAt=card.epoch;
        await card.play();
        const request=calls.filter(c=>c.body?.action==='start').at(-1).body;
        const result={released,offset:pausedAt-start,requested:request.start-start,
          target:card.players.get('camera-0').start-start,
          retainedControls:calls.some(c=>['pause','resume'].includes(c.body?.action))};
        await card.stop(); return result;
      });
      assert.deepEqual(result,{released:true,offset:7.75,requested:7,target:7.75,retainedControls:false});
    }],
    ["malformed saved selections and groups recover safely", async page => {
      await page.evaluate(() => localStorage.setItem(card.storageKey, JSON.stringify({selected:"camera-0",groups:{broken:7}})));
      await page.reload();
      await page.getByText("51 recording segments", {exact:false}).waitFor();
      assert.equal(await page.evaluate(() => Array.isArray(card.selected) && !Object.hasOwn(card.groups,"broken")), true);
    }],
    ["decoder startup exception releases the lease and player", async page => {
      const result = await page.evaluate(async () => {
        window.failLoad = true;
        await card.play();
        return {active:card.players.size, destroyed:created[0].destroyed, stops:calls.filter(c=>c.body?.action === "stop").length};
      });
      assert.deepEqual(result, {active:0,destroyed:true,stops:1});
    }],
    ["late decoder error cannot stop a replacement player", async page => {
      const result = await page.evaluate(async () => {
        await card.play(); const old = created[0];
        await card.stop(); await card.play();
        old.handlers.error();
        return {active:card.players.size, replacementDestroyed:created[1].destroyed};
      });
      assert.deepEqual(result, {active:1,replacementDestroyed:false});
    }],
    ["Play waits for an outstanding camera stop", async page => {
      const starts = await page.evaluate(async () => {
        await card.play();
        const original = fakeHass.callApi;
        let release;
        fakeHass.callApi = async (method, path, body) => {
          if (body?.action === "stop") await new Promise(resolve => {release = resolve;});
          return original(method, path, body);
        };
        const stopping = card.stop();
        const playing = card.play();
        await new Promise(resolve => setTimeout(resolve, 0));
        const count = calls.filter(c=>c.body?.action === "start").length;
        fakeHass.callApi = original; release();
        await Promise.all([stopping,playing]);
        return count;
      });
      assert.equal(starts, 1, "must not acquire another lease while release is pending");
    }],
    ["late date load does not overwrite a newer seek", async page => {
      const result = await page.evaluate(async () => {
        const start = card.catalogues.get("camera-0").start, target = start + 100;
        let finish;
        card.refresh = async () => {
          await new Promise(resolve => {finish = resolve;});
          card.catalogues.set("camera-0", {start,end:start+86400,segments:[]});
        };
        const changing = card.changeDay(card.day);
        while (!finish) await Promise.resolve();
        await card.seek(target);
        finish(); await changing;
        return {epoch:card.epoch,target};
      });
      assert.equal(result.epoch, result.target);
    }],
  ];
  let failures = 0;
  try {
    for (const [name, run] of tests) {
      const context = await browser.newContext();
      const page = await context.newPage();
      const errors=[]; page.on("pageerror", error=>errors.push(error.message));
      await page.route("**/*",route=>new URL(route.request().url()).hostname === "127.0.0.1" ? route.continue() : route.abort());
      try {
        await page.goto(url+"/?fakeplayer");
        await page.getByText("51 recording segments",{exact:false}).waitFor();
        await page.evaluate(async () => {
          await card.select(["camera-0"]); card.jumpEvent(true);
          window.created=[];
          mpegts.createPlayer=()=>{
            const player={handlers:{},destroyed:false,on(event,handler){this.handlers[event]=handler;},
              attachMediaElement(){},load(){if(window.failLoad) throw new Error("Synthetic decoder failure");},
              play:()=>Promise.resolve(),unload(){},detachMediaElement(){},destroy(){this.destroyed=true;}};
            created.push(player); return player;
          };
        });
        await run(page); assert.deepEqual(errors, []); console.log(`PASS: ${name}`);
      } catch(error) {failures++; console.error(`FAIL: ${name}\n${error.message}`);}
      finally {await context.close();}
    }
  } finally {await browser.close(); await new Promise(resolve=>server.close(resolve));}
  if (failures) process.exitCode=1;
})().catch(error=>{console.error(error);process.exitCode=1;});
