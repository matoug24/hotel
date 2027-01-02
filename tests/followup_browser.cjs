// Run after tests/run.py with RECEIPT_FIXTURES=yes. Pass the fixture directory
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
    let html,lookup,locked,attempt,ids,received,suspended;

    const wait = ms=>new Promise(resolve=>setTimeout(resolve,ms));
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
      if(url.pathname.endsWith("/manage")){
        if(req.method()==="GET")return render(lookup);
        if(!attempt++)return route.fulfill({status:404,json:{}});
        return render(html);
      }
      if(url.pathname.endsWith("/request")){
        const data=req.postDataBuffer().toString();
        ids.push(data.match(/name="submission"\r\n\r\n([0-9a-f]{32})/)[1]);
        if(ids.length===2)received=ids[1];
        await wait(80);
        return route.abort();
      }
      if(url.pathname.includes("/receipt/")){
        if(suspended)return render(locked);
        return render(received?html.replace('<div class="heading">','<p data-received="'+received+'">Received</p><div class="heading">'):html);
      }
      return route.abort();
    });
    let count=0;
    for(const width of [360,1366])for(const slug of ["proofinn","proofhall"])for(const lang of ["en","ar"]){
      await page.setViewportSize({width,height:830});
      for(let i=1;i<=10;i++){
        const read=suffix=>fs.readFileSync(path.join(fixtures,slug+"-"+i+"-"+lang+suffix+".html"),"utf8");
        html=read("");lookup=read("-lookup");locked=read("-locked");
        ids=[];attempt=0;received="";suspended=false;
        await page.goto("http://localhost/"+slug+"/manage");
        await page.fill("[name=booking_code]","TEST");
        await page.fill("[name=guest_phone]","0911111111");
        await page.click("form [type=submit]");
        await page.locator("form [type=submit]:enabled").waitFor();
        assert.equal(await page.inputValue("[name=booking_code]"),"TEST");
        assert.equal(await page.inputValue("[name=guest_phone]"),"0911111111");
        await page.click("form [type=submit]");
        await page.locator("section.receipt").waitFor();
        await page.evaluate(()=>document.querySelectorAll(".receipt details").forEach(d=>d.open=true));
        const cancel=page.locator('[data-draft$="-cancel"]').first();
        const change=page.locator('[data-draft$="-change"]').first();
        assert(!(await cancel.evaluate(f=>f.checkValidity())));
        if(slug==="proofinn"){
          assert.equal(await page.locator("[data-guest-request]").count(),4);
          assert.equal(await page.locator('[data-booking]:last-of-type [data-guest-request]').count(),0);
        }
        const date=await change.locator("[name=arrival]").getAttribute("min");
        await change.locator("[name=arrival]").fill(date);
        if(slug==="proofhall")await change.locator("select").selectOption("Evening");
        else await change.locator("[name=departure]").fill(new Date(Date.parse(date)+86400000).toISOString().slice(0,10));
        await change.locator("[name=details]").fill("Guest note");
        const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-window.innerWidth);
        assert(overflow<=1,[width,slug,i,lang,overflow].join("/"));
        await change.locator("[type=submit]").click();
        await page.locator('[data-retry]').waitFor();
        assert.equal(await change.locator("[name=details]").inputValue(),"Guest note");
        assert.equal(await change.locator("[name=arrival]").inputValue(),date);
        if(slug==="proofhall")assert.equal(await change.locator('select').inputValue(),"Evening");
        await change.locator("[type=submit]").click();
        await page.locator("[data-received]").waitFor();
        assert.equal(ids.length,2);
        assert.equal(ids[0],ids[1]);
        suspended=true;
        await page.click("[data-refresh]");
        await page.locator("[data-guest-request]").first().waitFor({state:"detached"});
        assert.equal(await page.locator("[data-proof]").count(),0);
        assert.deepEqual(errors,[]);
        count++;
      }
      console.log(width,slug,lang,count);
    }
    console.log(count,"follow-up journeys passed");
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
