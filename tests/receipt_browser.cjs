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
    let html, requests=0, posts=0, marker="", delay=0, fail=false, received=true;
    const ids=[];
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
      if (req.method()==="POST") {
        posts++;
        const data=req.postDataBuffer().toString("latin1");
        marker = data.match(/name="upload_id"\r\n\r\n([0-9a-f]{32})/)[1];
        ids.push(marker);
        if (!received) marker="";
        await wait(200);
        return route.abort();
      }
      if (url.pathname.includes("/receipt/")) {
        requests++;
        await wait(delay);
        if (fail) return route.abort();
        const body = marker ? html.replace('<div class="heading">','<p data-upload="'+marker+'">Proof received</p><div class="heading">') : html;
        return route.fulfill({body,contentType:"text/html; charset=utf-8"});
      }
      return route.abort();
    });
    const open = async (slug,theme,lang)=>{
      html=fs.readFileSync(path.join(fixtures,slug+"-"+theme+"-"+lang+".html"),"utf8");
      const address=html.match(/data-status-url="([^"]+)"/)[1];
      await page.goto("http://localhost"+address);
      await page.locator("section.receipt").waitFor();
      await page.evaluate(()=>document.querySelectorAll(".receipt details").forEach(d=>d.open=true));
    };
    let count=0;
    for (const slug of ["proofinn","proofhall"]) for(const lang of ["en","ar"]) {
      for(let i=1;i<=10;i++){
        await open(slug,i,lang);
        if(slug==="proofinn"){
          for(const box of await page.locator("[name=room_ids]").all()) await box.check();
          const total=await page.locator(".selection-total").innerText();
          assert.ok(total.includes("175.000") && total.includes("Tripoli") === (lang==="en"),total);
        }
        const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-window.innerWidth);
        assert.ok(overflow<=1,[slug,i,lang,overflow].join("/"));
        assert.equal(await page.locator("html").getAttribute("lang"),lang);
        count++;
      }
    }
    console.log(count+" narrow layouts passed");
    await open("proofhall",1,"en");
    const form = page.locator("[data-proof]").first();
    const file = form.locator("input[type=file]");
    const input=page.locator("input[name=details]").first();
    await input.fill("Keep this note");
    await file.setInputFiles({name:"bad.png",mimeType:"image/png",buffer:Buffer.from("bad")});
    await page.getByText(/Choose a readable JPEG/).first().waitFor();
    await file.evaluate(el=>{
      const canvas=document.createElement("canvas");
      canvas.width=4000;canvas.height=3800;
      canvas.getContext("2d").fillText("Receipt",100,100);
      return new Promise(resolve=>canvas.toBlob(blob=>{
        const dt=new DataTransfer();
        dt.items.add(new File([blob],"large.png",{type:"image/png"}));
        el.files=dt.files;el.dispatchEvent(new Event("change",{bubbles:true}));resolve();
      }));
    });
    await form.locator("[data-resize]").click();
    const send = form.locator("button[type=submit]");
    await form.locator("[data-receipt-preview]").waitFor();
    assert.equal(await send.isDisabled(),true);
    await form.locator("[data-legible]").check();
    assert.equal(await send.isEnabled(),true);
    const before=requests;
    delay=250;
    await page.evaluate(()=>{document.dispatchEvent(new Event("visibilitychange"));document.dispatchEvent(new Event("hold-ended"));});
    await page.getByText("Status checked.",{exact:true}).waitFor();
    assert.equal(requests,before+1);
    assert.equal(await input.inputValue(),"Keep this note");
    assert.equal(await send.isEnabled(),true);
    fail=true;
    await form.evaluate(f=>{f.requestSubmit();f.requestSubmit();});
    await page.getByText(/Could not check status/).waitFor();
    assert.equal(posts,1);
    assert.equal(await send.isDisabled(),true);
    fail=false;
    await page.locator("[data-refresh]").first().click();
    await page.locator("[data-upload]").waitFor();
    assert.equal(posts,1);
    marker="";
    received=false;
    await open("proofinn",3,"en");
    for (const box of await page.locator("[name=room_ids]").all()) await box.check();
    const image=await page.evaluate(()=>document.createElement("canvas").toDataURL().split(",")[1]);
    await file.setInputFiles({name:"receipt.png",mimeType:"image/png",buffer:Buffer.from(image,"base64")});
    const shared=form.locator("[type=submit]");
    await shared.click();
    await page.getByText(/No matching upload found/).waitFor();
    assert.equal(await shared.isEnabled(),true);
    assert.equal(await form.locator("[name=room_ids]:checked").count(),2);
    received=true;
    await shared.click();
    await page.locator("[data-upload]").waitFor();
    assert.equal(ids.length,3);
    assert.equal(ids[1],ids[2]);
    assert.deepEqual(errors,[]);
    console.log("Resize, draft retention, slow checks, double submit and lost response recovery passed");
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
