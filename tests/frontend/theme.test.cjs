/* HA theme and Sections sizing checks using synthetic recordings only. */
const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const {createPreviewServer} = require("./serve.cjs");
(async () => {
  const server = createPreviewServer();
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  const browser = await chromium.launch({headless:true, channel:process.env.PLAYWRIGHT_CHANNEL || "chrome"});
  try {
    const page = await browser.newPage({viewport:{width:1500, height:1100}});
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(`http://127.0.0.1:${server.address().port}/review?fakeplayer`);
    await page.waitForFunction(() => window.card?.ready && !card.loading && card.events().length);
    const grid = await page.evaluate(() => card.getGridOptions());
    assert.equal(grid.columns, "full");
    assert.equal(grid.rows, "auto");
    for (const dark of [false, true]) {
      await page.evaluate(dark => {
        const values = dark ? {
          "primary-text-color":"#e1e1e1", "secondary-text-color":"#b3b3b3",
          "card-background-color":"#1c1c1c", "secondary-background-color":"#282828",
          "primary-background-color":"#111111", "divider-color":"#444444"
        } : {
          "primary-text-color":"#212121", "secondary-text-color":"#606060",
          "card-background-color":"#ffffff", "secondary-background-color":"#eeeeee",
          "primary-background-color":"#fafafa", "divider-color":"#dddddd"
        };
        for (const [name,value] of Object.entries(values)) document.documentElement.style.setProperty("--"+name,value);
        card.hass = {...fakeHass, themes:{darkMode:dark}};
      }, dark);
      // Verify actual rendered foreground/background pairs rather than CSS strings.
      const report = await page.evaluate(() => {
        const root = card.shadowRoot, canvas = document.createElement("canvas"), ctx = canvas.getContext("2d");
        const rgba = color => {
          ctx.clearRect(0,0,1,1); ctx.fillStyle=color;ctx.fillRect(0,0,1,1);
          return Array.from(ctx.getImageData(0,0,1,1).data);
        };
        const luminance = rgb => rgb.slice(0,3).map(v => v/255).map(v => v<=.04045?v/12.92:((v+.055)/1.055)**2.4)
          .reduce((sum,v,i) => sum+v*[.2126,.7152,.0722][i],0);
        const background = element => {
          for (let node=element; node; node=node.parentElement || node.getRootNode()?.host) {
            const value=rgba(getComputedStyle(node).backgroundColor);
            if(value[3]===255)return value;
          }
          return [255,255,255,255];
        };
        const selectors=[".review-brand",".event-heading strong",".event-count",".event-filters button",
          '.event-filters button[aria-pressed="true"]',".event-card[aria-current=true] .event-top strong",
          ".event-kind",".event-camera",".tile-head strong",".tile-footer small",".tile-footer button",
          ".speed-label",".time",".primary",".ticks",".event-art span"];
        return {background:getComputedStyle(root.querySelector("ha-card")).backgroundColor,
          scheme:getComputedStyle(root.querySelector('input[type=date]')).colorScheme,
          ratios:selectors.map(selector=>{
            const node=root.querySelector(selector);if(!node)throw new Error("Missing "+selector);
            const a=luminance(rgba(getComputedStyle(node).color)),b=luminance(background(node));
            return [selector,(Math.max(a,b)+.05)/(Math.min(a,b)+.05)];
          })};
      });
      assert.equal(report.background, dark?"rgb(28, 28, 28)":"rgb(255, 255, 255)");
      assert.equal(report.scheme, dark?"dark":"light");
      for (const [selector,ratio] of report.ratios) assert(ratio>=4.5,`${dark?"dark":"light"}: ${selector} contrast ${ratio}`);
      await page.screenshot({path:`tmp/review-theme-${dark?"dark":"light"}.png`, fullPage:true});
      console.log(`PASS: ${dark?"dark":"light"} HA theme has readable text, controls and calendar`);
    }
    await page.evaluate(() => card.style.setProperty("--ha-card-background", "#242424"));
    assert.equal(await page.locator("ha-card").evaluate(el=>getComputedStyle(el).backgroundColor), "rgb(36, 36, 36)");
    console.log("PASS: custom card-background overrides remain supported");
    await page.setViewportSize({width:390,height:844});
    await page.waitForFunction(()=>card.narrow);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    console.log("PASS: full-width card adapts to mobile without overflow");
    assert.deepEqual(errors,[]);
  } finally {
    await browser.close();
    await new Promise(resolve=>server.close(resolve));
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
