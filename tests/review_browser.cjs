// Run after tests/run.py with REVIEW_FIXTURES=yes. Pass the fixture directory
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
    let html,latest,fail,posts,decision;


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
        posts++;
        decision=req.postDataBuffer().toString().match(/name="decision_id"\r\n\r\n([a-f0-9]{32})/)[1];
        return route.abort();
      }
      if(req.isNavigationRequest())return render(html);
      if(url.pathname.endsWith("/desk")){
        if(fail)return route.abort();
        return render(latest);
      }
      return route.abort();
    });
    for(const width of [360,1366])for(const lang of ["en","ar"]){
      await page.setViewportSize({width,height:850});
      const fixture=name=>fs.readFileSync(path.join(fixtures,name+"-"+lang+".html"),"utf8");
      const open=async name=>{
        html=fixture(name);
        posts=0;fail=false;
        await page.goto("http://localhost/luna/admin/desk?case="+name);
      };
      for(const name of ["editor","hall"]){
        await open(name);
        const button=page.locator("[data-copy-request]");
        await button.click();
        const check=name==="editor"?["check_in","check_out"]:["booking_date","session_type"];
        for(const key of check){
          const field=key==="check_out"?"departure":key==="session_type"?"session":"arrival";
          assert.equal(await page.inputValue('[name="'+key+'"]'),await button.getAttribute("data-"+field));
        }
        assert.equal(posts,0);
      }
      await open("before");
      const accept=page.locator('[name=result][value=accepted]');
      const explanation=page.locator('[name=explanation]');
      assert(await accept.isDisabled());
      await explanation.fill("Draft");
      latest=fixture("ready");
      await page.click("[data-review-check]");
      await page.locator('[value=accepted]:enabled[name=result]').waitFor();
      assert.equal(await explanation.inputValue(),"Draft");
      assert(await page.locator("[data-review-note] p").count());
      fail=true;
      await accept.click();
      await page.locator("[data-review-note] button").waitFor();
      assert.equal(posts,1);
      fail=false;
      latest=fixture("resolved").replace(/data-decision="[a-f0-9]+"/,'data-decision="'+decision+'"');
      await page.click("[data-review-note] button");
      await page.locator('[data-state=accepted]').waitFor();
      assert.equal(posts,1);
      assert.match(await page.innerText("[data-review-note]"),/saved|تم حفظ/);
      await open("ready");
      latest=fixture("resolved");
      await explanation.fill("Other reviewer draft");
      await page.click("[data-review-check]");
      await page.locator('[data-state=accepted]').waitFor();
      assert((await page.innerText("[data-review-note]")).includes("Other reviewer draft"));
      await open("group");
      latest=html;
      await page.fill("[name=transfer]","100");
      await page.selectOption("[name=payment_method]","bank");
      for(const input of await page.locator("[name=portions]").all())await input.fill("50");
      await accept.click();
      await page.locator("[data-review-note]:not(:empty)").waitFor();
      await page.waitForFunction(()=>/Still open|ما زال/.test(document.querySelector("[data-review-note]").textContent));
      assert.equal(await page.inputValue("[name=transfer]"),"100");
      assert.equal(await page.inputValue("[name=payment_method]"),"bank");
      assert.equal(posts,1);
      await open("cancel");
      assert.match(await page.innerText("[data-review]"),/25\.000/);
      assert.deepEqual(errors,[]);
      console.log(width,lang,"editor, hall, stale and competing reviews, lost response, group retry and refunds passed");
    }
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
