function suggestDates(node, options, start, end){
  for(const [a,b] of options){
    const button=document.createElement('button');
    button.type='button';button.className='lookup';
    button.textContent=end&&a!==b?a+' – '+b:a;
    button.onclick=()=>{
      start.value=a;
      if(end)end.value=b;
      start.dispatchEvent(new Event('input',{bubbles:true}));
    };
    node.append(button);
  }
}

function connectDates(){
  const form=document.querySelector('form[data-dates]');
  if(!form)return;
  const cfg=document.body.dataset, fields=form.elements;
  const arrival=fields.booking_date||fields.check_in, departure=fields.check_out;
  const lang=document.documentElement.lang, tr=(en,ar)=>lang==='ar'?ar:en;
  const day=86400000, time=value=>Date.parse(value+'T00:00:00Z');
  const iso=ms=>new Date(ms).toISOString().substring(0,10);
  const limit=iso(time(cfg.today)+365*day), min=Number(cfg.minimum), max=Number(cfg.maximum);
  arrival.max=limit;
  const initial=new URLSearchParams(location.search);
  for(const input of [arrival,departure,fields.guests].filter(Boolean)){
    if(!input.value&&initial.has(input.name))input.value=initial.get(input.name);
  }
  if(fields.guests&&initial.has('guests'))fields.guests.value=initial.get('guests');
  if(fields.session_type&&initial.has('session_type')&&[...fields.session_type.options||[]].some(o=>o.value===initial.get('session_type')))fields.session_type.value=initial.get('session_type');
  let dayUse=false,loading=false,failed=false;
  const canVisit=departure&&cfg.dayUse==='1';
  if(canVisit){
    const wrap=document.createElement('label'), mode=document.createElement('select');
    wrap.className='stay-mode';
    wrap.append(tr('Visit type','نوع الزيارة'),mode);
    mode.add(new Option(tr('Overnight stay','مبيت'),'night'));
    mode.add(new Option(tr('Day visit · 10:00–18:00','زيارة نهارية · 10:00–18:00'),'day'));
    mode.value=arrival.value&&arrival.value===departure.value?'day':'night';
    if(form.id==='bookingForm')form.querySelector('#checkIn').closest('.row').before(wrap);
    else form.before(wrap);
    function switchMode(){
      dayUse=mode.value==='day';
      departure.closest('label,.col-md-6').hidden=dayUse;
      if(dayUse)departure.value=arrival.value;
      else if(arrival.value===departure.value)departure.value='';
    }
    switchMode();
    mode.onchange=()=>{switchMode();choosingEnd=false;arrival.dispatchEvent(new Event('input',{bubbles:true}));load(monthStart(arrival.value||cfg.today))};
  }
  function remember(){
    if(dayUse)departure.value=arrival.value;
    const q=new URLSearchParams();
    for(const input of [arrival,departure,fields.guests,fields.session_type].filter(Boolean))if(input.value)q.set(input.name,input.value);
    if(fields.guests_count)q.set('guests',fields.guests_count.value);
    for(const a of document.querySelectorAll('a[href*="/space/"],a[href*="/book/"]:not([href*="?"]):not([data-original]),[data-original],[data-search-back]')){
      const url=new URL(a.href);
      if(url.origin!==location.origin)continue;
      if(url.pathname.includes('/book/')){
        if(!departure)continue;
        a.dataset.original='1';
      }
      url.search=q.toString();a.href=url;
    }
  }
  form.addEventListener('input',remember);remember();
  const note=document.createElement('span');
  note.className='date-note';
  note.setAttribute('role','status');
  const opener=document.createElement('button');
  opener.type='button';opener.className='open-picker';
  opener.textContent=tr('Select on calendar','اختر من التقويم');
  const toolbar=document.createElement('div');
  toolbar.className='date-tools';
  toolbar.append(opener,note);
  if(form.id==='bookingForm')form.querySelector('#checkIn').closest('.row').after(toolbar);
  else form.after(toolbar);
  const modal=document.createElement('dialog');
  modal.className='date-dialog';modal.setAttribute('aria-label',tr('Choose dates','اختيار التواريخ'));
  const close=document.createElement('button');
  close.textContent=tr('Close','إغلاق')+' ×';
  close.onclick=()=>modal.close();
  const panel=document.createElement('div');
  modal.append(close,panel);document.body.append(modal);
  let month, events=new Map(), choosingEnd=false, request;
  const monthStart=value=>new Date(value+'T00:00Z').setUTCDate(1);
  const shift=n=>new Date(month).setUTCMonth(new Date(month).getUTCMonth()+n);
  const room=()=>form.dataset.room||fields.session_type?.selectedOptions?.[0]?.dataset.room||'';
  const panels=[...document.querySelectorAll('[data-picker]'),panel];
  function validate(){
    if(!departure)return;
    if(dayUse)departure.value=arrival.value;
    const length=(time(departure.value)-time(arrival.value))/day;
    departure.min=arrival.value?iso(time(arrival.value)+(dayUse?0:min)*day):cfg.today;
    if(arrival.value)departure.max=iso(time(arrival.value)+max*day);
    else departure.removeAttribute('max');
    const invalid=Number.isFinite(length)&&!(dayUse&&length===0)&&(length<min||length>max);
    const msg=invalid?tr('Choose a stay of','اختر إقامة لمدة')+' '+min+'–'+max+' '+tr('nights','ليلة'):'';
    departure.setCustomValidity(msg);
    note.textContent=msg||(!Number.isFinite(length)?'':length===0?tr('Day visit','زيارة نهارية'):length+' '+tr('nights','ليلة'));
  }
  function select(value){
    if(choosingEnd && departure && value>=arrival.value && (value!==arrival.value||dayUse)){
      departure.value=value;choosingEnd=false;
    }else{
      arrival.value=value;
      if(departure)departure.value='';
      choosingEnd=!!departure&&!dayUse;
    }
    for(const input of [arrival,departure].filter(Boolean)){
      input.dispatchEvent(new Event('input',{bubbles:true}));
    }
    validate();render();
    if(!choosingEnd){
      if(modal.open)modal.close();
      else if(form.id==='searchForm')form.scrollIntoView({block:'center'});
    }
  }
  function button(label,action,disabled=false){
    const b=document.createElement('button');
    b.type='button';b.textContent=label;b.disabled=disabled;b.onclick=action;return b;
  }
  function render(){
    const formatter=new Intl.DateTimeFormat(lang,{month:'long',year:'numeric',timeZone:'UTC',calendar:'gregory'});
    for(const box of panels){
      const header=document.createElement('div');
      header.className='month-nav';
      const prev=button('−',()=>load(shift(-1)),month<=monthStart(cfg.today));
      prev.setAttribute('aria-label',tr('Previous month','الشهر السابق'));
      const next=button('+',()=>load(shift(1)),shift(1)>time(limit)+(choosingEnd?max*day:0));
      prev.setAttribute('aria-label',tr('Previous month','الشهر السابق'));
      next.setAttribute('aria-label',tr('Next month','الشهر التالي'));
      header.append(prev,formatter.format(month),next);
      const grid=document.createElement('div');
      grid.className='month-grid';
      for(const label of tr(['Su','Mo','Tu','We','Th','Fr','Sa'],['أحد','إثن','ثلا','أرب','خمي','جمع','سبت'])){
        const s=document.createElement('span');s.textContent=label;grid.append(s);
      }
      for(let d=month;d<shift(1);d+=day){
        const date=iso(d), selected=date===arrival.value||date===departure?.value;
        const length=(d-time(arrival.value))/day;
        const ending=!dayUse&&choosingEnd && (length>0||(dayUse&&length===0));
        const busy=events.get(date)===0;
        // A sold-out night is still a valid checkout boundary.
        const blocked=date<cfg.today||(ending?((length<min&&length!==0)||length>max):date>limit||busy);
        const b=button(new Date(d).getUTCDate(),()=>select(date),blocked);
        b.dataset.date=date;
        if(busy&&!ending)b.textContent+=' ×';
        b.className=selected?'picked':date>arrival.value&&date<departure?.value?'inside':busy?'busy':events.has(date)?'free':'';
        b.setAttribute('aria-label',date+(ending&&!blocked?tr(' · checkout',' · مغادرة'):busy?tr(' · full night or session',' · ليلة أو فترة محجوزة'):''));
        b.setAttribute('aria-pressed',String(selected));
        if(d===month)b.style.gridColumnStart=String(new Date(d).getUTCDay()+1);
        grid.append(b);
      }
      next.setAttribute('aria-label',tr('Next month','الشهر التالي'));
      const hint=document.createElement('p');
      hint.textContent=choosingEnd?tr('Select departure','اختر المغادرة'):departure?tr('Select arrival','اختر الوصول'):tr('Select event date','اختر تاريخ المناسبة');
      const key=document.createElement('small');
      key.setAttribute('role','status');
      key.textContent=loading?tr('Loading availability…','جارٍ تحميل التوفر…'):failed?tr('Calendar unavailable. Try again or enter dates.','تعذر تحميل التقويم. أعد المحاولة أو أدخل التاريخ.'):events.size?tr('× Unavailable · Search confirms the full stay','× غير متاح · يؤكد البحث توفر المدة كاملة'):tr('Confirm availability with search','تحقق من التوفر عبر البحث');
      const focused=box.contains(document.activeElement)?document.activeElement.dataset.date:null;
      grid.onkeydown=e=>{
        const jump={ArrowLeft:lang==='ar'?1:-1,ArrowRight:lang==='ar'?-1:1,ArrowUp:-7,ArrowDown:7}[e.key];
        if(!jump||!e.target.dataset.date)return;
        e.preventDefault();
        let target=time(e.target.dataset.date)+jump*day;
        if(target<time(cfg.today)||target>time(limit)+max*day)return;
        const focusDay=()=>box.querySelector('[data-date="'+iso(target)+'"]')?.focus();
        if(monthStart(iso(target))!==month)load(monthStart(iso(target))).then(focusDay);else focusDay();
      };
      box.replaceChildren(header,hint,grid,key);
      if(failed)box.append(button(tr('Retry','إعادة المحاولة'),()=>load(month)));
      if(focused)box.querySelector('[data-date="'+focused+'"]')?.focus();
      if(choosingEnd)box.append(button(tr('Start again','اختيار جديد'),()=>{choosingEnd=false;render()}));
    }
  }
  async function load(value){
    loading=true;failed=false;month=value;events.clear();render();
    request?.abort();const active=request=new AbortController();
    const params=new URLSearchParams({start:iso(month),end:iso(shift(1))});
    if(dayUse)params.set('day_visit','true');
    if(room())params.set('room_id',room());
    try{
      const res=await fetch(cfg.root+'/api/calendar_events?'+params,{signal:active.signal});
      if(!res.ok)throw Error();
      const rows=await res.json();
      if(request!==active)return;
      events=new Map(rows.map(r=>[r.start,Number(r.title)]));render();
    }catch{if(request===active)failed=true}
    finally{if(request===active){loading=false;render()}}
  }
  opener.onclick=()=>{
    choosingEnd=!!(!dayUse&&departure&&arrival.value&&!departure.value);
    load(monthStart(arrival.value||cfg.today));modal.showModal();
  };
  fields.session_type?.addEventListener('change',()=>load(month));
  for(const input of [arrival,departure].filter(Boolean))input.addEventListener('input',()=>{validate();if(input===arrival&&departure&&!dayUse&&!departure.value)choosingEnd=!!arrival.value;if(input===departure&&departure.value)choosingEnd=false;if(input.value&&month!==monthStart(input.value))load(monthStart(input.value));else render()});
  validate();load(monthStart(arrival.value||cfg.today));
  if(!form.dataset.quote)return;
  const output=form.querySelector('output');
  let active, timeout;
  const submit=form.querySelector('.action');
  async function recalculate(){
    active=new AbortController();
    const {signal}=active;
    const units=departure?Math.ceil(Number(fields.guests.value)/Number(form.dataset.capacity)):1;
    const fd=new FormData();
    fd.set('room_id',room());
    fd.set('check_in',arrival.value);
    fd.set('check_out',departure?departure.value:'session');
    fd.set('rooms_needed',units);
    fd.set('csrf_token',form.dataset.token);
    try{
      const response=await fetch(form.dataset.quote,{method:'POST',body:fd,signal});
      const data=await response.json();
      if(signal.aborted)return;
      if(!response.ok){
        output.textContent=data.error||tr('Review your selection','راجع اختيارك');
        suggestDates(output,data.alternatives||[],arrival,departure);
        return;
      }
      output.textContent=tr('Total','الإجمالي')+' · '+data.total+' '+form.dataset.currency+
        (Number(data.discount)>0?' · '+tr('Saved','التوفير')+' '+data.discount:'');
      if(departure)output.textContent+=' · '+units+' '+tr('needed','مطلوب')+' / '+data.available+' '+tr('available','متاح');
      submit.disabled=false;
    }catch{
      if(signal.aborted)return;
      output.textContent=tr('Check price at the next step','تحقق من السعر في الخطوة التالية');
      submit.disabled=false;
    }
  }
  form.addEventListener('input',()=>{
    active?.abort();clearTimeout(timeout);
    output.textContent='';submit.disabled=false;
    if(!form.checkValidity())return;
    output.textContent='…';submit.disabled=true;
    timeout=setTimeout(recalculate,180);
  });

  if(arrival.value && arrival.validity.valid){
    load(monthStart(arrival.value));
    arrival.dispatchEvent(new Event('input',{bubbles:true}));
  }
}
connectDates();
document.addEventListener('checkout:render',connectDates);
