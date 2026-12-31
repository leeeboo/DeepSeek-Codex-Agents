// Runs only inside the pinned, disconnected Playwright container.
"use strict";
const fs = require("node:fs"), path = require("node:path");
const {spawnSync} = require("node:child_process");
const payload = JSON.parse(fs.readFileSync(0, "utf8"));
const dir = fs.mkdtempSync("/tmp/driver-");
const unpack = spawnSync("/usr/bin/tar", ["-xzf", "-", "-C", dir], {
  input: Buffer.from(payload.core, "base64")
});
if (unpack.status !== 0) process.exit(71);
const pw = require(dir + "/package");
const types = {".js":"text/javascript",".mjs":"text/javascript",".html":"text/html",
  ".css":"text/css",".json":"application/json",".txt":"text/plain",".svg":"image/svg+xml"};
const devices = {phone:[390,844], tablet:[820,1180], desktop:[1366,880]};
const origin = "https://isolated.invalid/";
async function exercise(browser, test) {
  const [width,height] = devices[test.device];
  const context = await browser.newContext({
    viewport:{width,height}, hasTouch:test.device!=="desktop", isMobile:test.device!=="desktop",
    serviceWorkers:"block", timezoneId:test.zone, locale:"en-US", acceptDownloads:true
  });
  const item = {id:test.id, passed:false, step:0};
  try {
    await context.route("**/*", route => {
      const url = new URL(route.request().url());
      const key = decodeURIComponent(url.pathname.slice(1));
      if (url.origin+"/"!==origin || !Object.hasOwn(payload.files,key)) return route.abort();
      return route.fulfill({status:200,contentType:types[path.extname(key)]||"text/plain",body:payload.files[key]});
    });
    const page = await context.newPage();
    page.setDefaultTimeout(2200);
    try {
      await page.goto(origin + payload.entry, {waitUntil:"domcontentloaded",timeout:4000});
      for (const step of test.steps) {
        item.step++;
        const el = page.locator(step.selector);
        if (step.op==="click") await el.click();
        else if(step.op==="tap") await el.tap();
        else if(step.op==="fill") await el.fill(step.value);
        else if(step.op==="press") await el.press(step.value);
        else if(step.op==="drag") await el.dragTo(page.locator(step.value));
        else if(step.op==="file") await el.setInputFiles({name:"input.txt",mimeType:"text/plain",buffer:Buffer.from(step.value)});
        else if(step.op==="drop") {
          const dt = await page.evaluateHandle(value=>{
            const data=new DataTransfer();
            data.items.add(new File([value],"input.txt",{type:"text/plain"}));
            return data;
          },step.value);
          for (const event of ["dragenter","dragover","drop"]) await el.dispatchEvent(event,{dataTransfer:dt});
          await dt.dispose();
        } else if(step.op==="download") {
          const [file]=await Promise.all([page.waitForEvent("download"),el.press(step.value)]);
          if (file.suggestedFilename()!==step.expected) throw Error("download");
          const where=await file.path();
          if(fs.statSync(where).size>65536 || fs.readFileSync(where,"utf8")!==step.content) throw Error("content");
        } else if(step.op==="expect") {
          await el.waitFor({state:"visible"});
          const until=Date.now()+1200;
          while((await el.innerText()).trim()!==step.value) {
            if(Date.now()>until) throw Error("text");
            await page.waitForTimeout(40);
          }
        } else throw Error("action");
      }
      item.passed=true;
    } catch { item.passed=false; }
    item.tree=(await page.locator("body").ariaSnapshot({timeout:1500})).slice(0,6000);
    const shot=await page.screenshot({type:"jpeg",quality:65,timeout:3000});
    if (shot.length>512*1024) throw Error("size");
    item.shot=shot.toString("base64");
    return item;
  } finally { await context.close(); }
}
(async()=>{
  const rows=[];
  for(const test of payload.cases) {
    const browser=await pw[test.engine].launch({headless:true,timeout:6000});
    try { rows.push(await exercise(browser,test)); }
    finally { await browser.close(); }
  }
  process.stdout.write(JSON.stringify(rows));
})().catch(()=>{process.exitCode=70;});
