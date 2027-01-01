// Run after tests/run.py with CHECKOUT_FIXTURES=yes. Pass the fixture directory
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
    let html,review,stage,submits,checks,code,slow,unavailable,latest;
    const wait = ms=>new Promise(resolve=>setTimeout(resolve,ms));
    // Exercise actual timeout and resend handlers without waiting a minute per page.
    await page.addInitScript(()=>{
      const later=window.setTimeout,now=Date.now;
      Date.now=()=>now()+(window.elapsed||0);
      window.setTimeout=(fn,ms,...args)=>later(fn,ms===10000?160:ms===1000?100:ms,...args);
    });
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
      const render=(body,status=200)=>route.fulfill({body,status,contentType:"text/html; charset=utf-8"});
      if(url.pathname.endsWith("/calendar_events"))return route.fulfill({json:[]});
      if(url.pathname.endsWith("/calculate_price")){
        if(slow){slow=false;await wait(500);return route.abort()}
        if(unavailable){
          unavailable=false;
          return route.fulfill({status:409,json:{error:"Unavailable",alternatives:[["2027-07-11","2027-07-11"]]}});
        }
        const extra=req.postDataBuffer().toString().includes("coffee");
        return route.fulfill({json:{quote_token:"fresh",mode:"any",total:extra?108:100,base:100,required:0.001,
          adjustment:0,discount:0,extras:extra?8:0,available:1,nights:1,deadline:"18:00",
          services:{coffee:{en:"Coffee",ar:"قهوة",price:8}}}});
      }
      if(url.pathname.endsWith("/verify-phone")){
        if(!code++)return route.abort();
        return route.fulfill({json:{masked:"•••• 4567",message:"SMS"}});
      }
      if(url.pathname.endsWith("/book/confirm")){
        submits++;
        latest=req.postDataBuffer().toString();
        if(stage==="review")return render(review,409);
        return route.abort();
      }
      if(url.pathname.endsWith("/book/check")){
        checks++;
        const data=req.postDataBuffer().toString();
        const key=body=>body.match(/name="request_key"\r\n\r\n([a-f0-9]{32})/)[1];
        assert.equal(key(data),key(latest));
        assert(!data.includes('name="otp"'));
        if(checks===1)return route.fulfill({status:409,json:{}});
        return render('<section class="receipt" data-status-url="/site/receipt/'+"a".repeat(32)+'"></section>');
      }
      if(url.pathname.includes("/receipt/"))return render("<h1>Confirmed</h1>");
      return render(html);
    });
    let count=0;
    const ready=()=>page.locator('#bookingForm [type=submit]:enabled').waitFor();
    for(const width of [360,1366])for(const slug of ["stayinn","stayhall"])for(const lang of ["ar","en"]){
      await page.setViewportSize({width,height:820});
      for(let theme=1;theme<=10;theme++){
        const load=kind=>fs.readFileSync(path.join(fixtures,[slug,theme,lang,kind].join("-")+".html"),"utf8");
        html=load("form");review=load("review");
        slow=true;unavailable=false;code=submits=checks=0;stage="review";
        await page.goto("http://localhost/"+slug+"/book/1");
        const reserve=page.locator('#bookingForm [type=submit]');
        const retry=page.locator('#bookingForm button.lookup').last();
        await page.fill("#guest_name","Guest");
        await page.fill("#guest_phone","0911234567");
        await retry.waitFor();
        assert(await reserve.isDisabled());
        await retry.click();
        await ready();
        assert(!(await page.innerText(".price-strip")).includes("0.001"));
        assert((await page.innerText(".price-strip")).includes(lang==="en"?"Agree":"اتفق"));
        unavailable=slug==="stayhall";
        await page.check("[name=services]");
        assert(await reserve.isDisabled());
        if(slug==="stayhall"){
          const time=(await page.inputValue("[name=check_in]")).slice(10);
          await page.click("#bookingError button");
          assert.equal(await page.inputValue("[name=check_in]"),"2027-07-11"+time);
          assert.equal(await page.innerText("#hallDate"),"2027-07-11");
        }
        await ready();
        assert((await page.innerText("#priceDisplay")).includes("108"));
        assert.equal(await page.inputValue("#guest_name"),"Guest");
        assert(await page.isChecked("[name=services]"));
        await page.click("#sendOtp");
        await page.locator("#otpMsg:not(:empty)").waitFor();
        await page.click("#sendOtp");
        await page.locator("#otpMsg bdi").waitFor();
        assert.equal(await page.innerText("#otpMsg bdi"),"•••• 4567");
        assert(await page.isDisabled("#sendOtp"));
        await page.fill("[name=otp]","123456");
        await page.fill("#guest_phone","0911234568");
        assert.equal(await page.inputValue("[name=otp]"),"");
        assert.equal(await page.innerText("#otpMsg"),"");
        await page.fill("#guest_phone","0911234567");
        await page.evaluate(()=>window.elapsed=61000);
        await page.locator("#sendOtp:enabled").waitFor();
        await page.click("#sendOtp");
        await page.locator("#otpMsg bdi").waitFor();
        await page.fill("[name=otp]","123456");
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),[width,slug,lang,theme]);
        await reserve.click();
        await page.locator("#quoteDifference").waitFor();
        assert(await page.isVisible("[name=edit_selection]"));
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),[width,slug,lang,theme,"review"]);
        stage="lost";
        await page.fill("[name=otp]","123456");
        await page.click("[data-requote] button.action");
        const check=page.locator(".alert button.lookup");
        await check.click();
        await page.locator(".alert button.lookup:enabled").waitFor();
        assert((await page.getAttribute(".alert a","href")).endsWith("/manage"));
        await check.click();
        await page.getByText("Confirmed").waitFor();
        assert.equal(checks,2);
        assert.equal(submits,2);
        assert.deepEqual(errors,[]);
        count++;
      }
      console.log(width,slug,lang,count);
    }
    console.log(count,"checkout journeys passed");
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
