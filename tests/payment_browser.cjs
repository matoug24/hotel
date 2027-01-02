// Run after tests/run.py with PAYMENT_FIXTURES=yes. Pass the fixture directory
// and the directory containing Bootstrap 5.3 LTR and RTL stylesheets.
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const [fixtures, css] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH,headless:true});
  try {
    const page = await browser.newPage({viewport:{width:320,height:780}});
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    let html,mode,posts,checks;


    await page.route("**/*",async route=>{
      const req=route.request(), url = new URL(req.url());
      if (url.pathname.startsWith("/static/")) {
        const filename = path.join(process.cwd(),url.pathname);
        if(fs.existsSync(filename)) return route.fulfill({path:filename});
      }
      if (/bootstrap(\.rtl)?\.min\.css$/.test(url.pathname)) {
        return route.fulfill({path:path.join(css,path.basename(url.pathname))});
      }
      if (url.hostname !== "localhost") return route.abort();
      const render=body=>route.fulfill({body,contentType:"text/html; charset=utf-8"});
      if(req.method()==="POST"){
        if(url.pathname.endsWith("/check")){
          checks++;
          assert.equal(req.postDataBuffer().toString().match(/name="transaction_key"\r\n\r\n(\w+)/)[1],posts.at(-1));
          return route.fulfill({json:mode==="missing"?{state:"missing"}:{state:"saved",url:"/saved"}});
        }
        posts.push(req.postDataBuffer().toString().match(/name="transaction_key"\r\n\r\n(\w+)/)[1]);
        if(mode==="stale")return route.fulfill({status:409,json:{state:"changed",paid:"55",balance:"45",refund_due:"0"}});
        return route.abort();
      }
      return render(html);
    });
    for(const [lang,width] of [["en",1366],["ar",360],["en",360],["ar",1366]]){
      await page.setViewportSize({width,height:800});
      const load=async kind=>{
        html=fs.readFileSync(path.join(fixtures,kind+"-"+lang+".html"),"utf8");
        posts=[]; checks=0;
        await page.goto("http://localhost/azure/admin/edit_booking/1");
        assert.deepEqual(errors,[]);
      };
      for(const kind of ["hotel","hall","debt","hall-refund","hotel-refund"]){
        await load(kind);
        const refund=kind.includes("refund");
        const input=page.locator('[name="'+(refund?"refund_payment":"payment_amount")+'"]');
        const form=input.locator("xpath=ancestor::form");
        const method=form.locator("[name=payment_method]");
        const preview=form.locator("[data-transaction]");
        const message=form.locator("xpath=following-sibling::*[1]");
        const send=async()=>form.evaluate(f=>f.requestSubmit());
        if(kind==="hotel"){
          const href=await page.locator("[data-recorded] a").getAttribute("href");
          assert.equal(await page.locator(href).count(),1);
          assert.equal(await method.evaluate(m=>m.required),false);
          const correction=page.locator("[name=correction_amount]");
          await correction.evaluate(e=>e.closest("details").open=true);
          await page.selectOption("[name=correction_id]",{index:1});
          await correction.fill("10");
          const text=await correction.locator("xpath=ancestor::form").locator("output").innerText();
          for(const value of ["40.","30.","70."]) assert.ok(text.includes(value),text);
        }
        for(const bad of ["0.1234","999999"]){
          await input.fill(bad);
          assert.equal(await input.evaluate(e=>e.checkValidity()),false);
        }
        await input.fill("5");
        assert.equal(await method.evaluate(e=>e.required&&!e.checkValidity()),true);
        await method.selectOption("bank");
        assert.match(await preview.innerText(),/→/);
        if(kind==="hotel"){
          const date=form.locator("[name=check_out]");
          const original=await date.inputValue();
          await date.fill("2035-04-03");
          assert.equal(await input.evaluate(e=>e.checkValidity()),false);
          await date.fill(original);
        }
        assert.ok(await form.evaluate(f=>f.checkValidity()),kind+" "+await preview.innerText());
        mode="missing";
        await send();
        await message.locator("button").click();
        await page.waitForFunction(()=>!document.querySelector("form[inert]"));
        assert.equal(checks,1);
        mode="saved";
        await send();
        await message.locator("button").click();
        await page.waitForURL("**/saved");
        assert.equal(checks,2);
        assert.equal(posts[0],posts[1]);
        await input.fill("5");
        await method.selectOption("cash");
        mode="stale";
        await send();
        await message.locator("a").waitFor();
        assert.equal(await message.locator(".row > div").count(),2);
        assert.equal(await input.inputValue(),"5");
        assert.ok(await form.evaluate(f=>f.inert));
        assert.deepEqual(errors,[]);
      }
      console.log(lang,width,"payment, debt, correction, refund and recovery passed");
    }
  } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
