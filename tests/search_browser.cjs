// Run after tests/run.py with SEARCH_FIXTURES=yes. Pass the fixture directory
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
    let load,slowPrice,slowCalendar,gap,dayVisit,quotedUnits;
    const wait = ms=>new Promise(resolve=>setTimeout(resolve,ms));
    // Exercise actual timeouts with accelerated timers.
    await page.addInitScript(()=>{
      const later=window.setTimeout;
      window.setTimeout=(fn,ms,...args)=>later(fn,ms===10000?350:ms,...args);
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
      if(url.pathname.endsWith("/calendar_events")){
        if(slowCalendar){slowCalendar=false;await wait(800);return route.abort()}
        const start=url.searchParams.get("stay_start");
        dayVisit=url.searchParams.has("day_visit");
        if(!start)return route.fulfill({json:[]});
        const date=n=>new Date(Date.parse(start)+n*86400000).toISOString().slice(0,10);
        return route.fulfill({json:{events:[{start:date(1),title:gap?"0":"2"}],last_departure:date(gap?1:10)}});
      }
      if(url.pathname.endsWith("/calculate_price")){
        if(slowPrice){slowPrice=false;await wait(800);return route.abort()}
        const data=req.postDataBuffer().toString();
        quotedUnits=Number(data.match(/name="rooms_needed"\r\n\r\n(\d+)/)[1]);
        return route.fulfill({json:{quote_token:"fresh",mode:"any",total:100*quotedUnits,base:100*quotedUnits,
          required:0.001,adjustment:0,discount:0,extras:0,available:2,nights:2,deadline:"18:00",services:{}}});
      }
      if(url.pathname.includes("/book/"))return render(load("checkout"));
      if(url.pathname.includes("/space/")){
        slowCalendar=slowPrice=true;
        return render(load("detail"));
      }
      if(url.pathname.includes("/search"))return render(load("results"));
      return route.abort();
    });
    let count=0;
    for(const width of [360,1366])for(const slug of ["datehall","dateinn"])for(const lang of ["ar","en"]){
      await page.setViewportSize({width,height:820});
      for(let theme=1;theme<=10;theme++){
        load=kind=>fs.readFileSync(path.join(fixtures,[slug,theme,lang,kind].join("-")+".html"),"utf8");
        const hall=slug==="datehall";
        gap=slowCalendar=slowPrice=dayVisit=false;
        await page.goto("http://localhost/"+slug+(hall?"/search_hall":"/search"));
        const guests=page.locator("#searchForm [name=guests]");
        const matches=page.locator("#searchMatches");
        await guests.fill("2");
        assert(await matches.isHidden());
        assert(await page.isVisible("#staleResults"));
        await guests.fill("3");
        assert(await matches.isVisible());
        if(hall){
          const session=page.locator("#searchForm select");
          const initial=await session.inputValue();
          await session.selectOption(initial==="Morning"?"Evening":"Morning");
          assert(await matches.isHidden());
          await session.selectOption(initial);
        }
        await page.click("#searchMatches h3 a");
        const action=page.locator("#searchForm .action");
        const retry=page.locator(".space-price button");
        await retry.waitFor();
        assert(await action.isDisabled());
        assert.equal(await guests.inputValue(),"3");
        await page.locator('[data-picker] > button').first().click();
        await retry.click();
        await page.locator("#searchForm .action:enabled").waitFor();
        assert.equal(quotedUnits,hall?1:2);
        await guests.fill("1");
        assert(await action.isDisabled());
        await guests.fill("3");
        if(!hall){
          const mode=page.locator(".stay-mode select");
          await mode.selectOption("day");
          await page.locator("#searchForm .action:enabled").waitFor();
          assert(dayVisit);
          const arrival=await page.inputValue("[name=check_in]");
          assert.equal(arrival,await page.inputValue("[name=check_out]"));
          gap=true;
          await mode.selectOption("night");
          const start=arrival.slice(0,8)+"10";
          await page.fill("[name=check_in]",start);
          const date=n=>start.slice(0,8)+n;
          await page.locator('[data-picker] [data-date="'+date(12)+'"]:disabled').waitFor();
          assert(await page.isEnabled('[data-picker] [data-date="'+date(11)+'"]'));
          gap=false;
          await page.fill("[name=check_in]",arrival);
          await page.fill("[name=check_out]",new Date(Date.parse(arrival)+172800000).toISOString().slice(0,10));
        }
        await page.locator("#searchForm .action:enabled").waitFor();
        assert.equal(quotedUnits,hall?1:2);
        await action.click();
        if(hall)await page.click("#searchMatches .listings a.action");
        await page.locator("#bookingForm [type=submit]:enabled").waitFor();
        assert.equal(await page.inputValue("[name=guests_count]"),"3");
        assert.equal(await page.inputValue("[name=rooms_needed]"),hall?"1":"2");
        assert.deepEqual(errors,[]);
        count++;
      }
      console.log(width,slug,lang,count);
    }
    console.log(count,"search journeys passed");
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
