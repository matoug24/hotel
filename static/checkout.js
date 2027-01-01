function connectCheckout(){
  const form=document.querySelector('#bookingForm'), summary=document.querySelector('#summary');
  if(!form||!summary)return;
  const f=form.elements, error=document.getElementById('bookingError'), submit=form.querySelector('[type=submit]');
  const price=document.getElementById('priceDisplay'), due=document.getElementById('minimumDue');
  const hall=!form.hasAttribute('data-dates');
  const tr=(en,ar)=>document.documentElement.lang==='ar'?ar:en;
  const money=n=>Number(n).toFixed(summary.dataset.currency==='LYD'?3:2)+' '+summary.dataset.currency;
  let request, timeout;
  const bar=document.createElement('div'),retry=document.createElement('button');
  bar.className='price-strip';bar.setAttribute('role','status');
  retry.type='button';retry.textContent=tr('Retry price','إعادة حساب السعر');retry.className='lookup';retry.hidden=true;
  retry.onclick=()=>update();submit.before(retry);
  const compact=matchMedia('(max-width:767px)');
  function placeBar(){if(compact.matches)summary.prepend(bar);else submit.before(bar)}
  compact.addEventListener('change',placeBar);placeBar();
  if(hall){
    const params=new URLSearchParams(location.search);
    function keepHall(){
      const session=form.dataset.session;
      params.set('booking_date',f.check_in.value.slice(0,10));
      if(session)params.set('session_type',session);
      params.set('guests',f.guests_count.value);
      for(const link of document.querySelectorAll('[data-search-back],a[href*="/space/"]')){
        const url=new URL(link.href);url.search=params.toString();link.href=url;
      }
    }
    f.check_in.addEventListener('input',keepHall);
    f.guests_count.addEventListener('input',keepHall);keepHall()
  }
  function party(){
    const n=Number(f.guests_count.value), units=Number(f.rooms_needed.value);
    const valid=n>=units && n<=units*Number(summary.dataset.capacity);
    f.guests_count.setCustomValidity(valid?'':tr('Check guest count and room capacity.','تحقق من عدد الضيوف والسعة.'));
    error.textContent=f.guests_count.validationMessage;
    return valid;
  }
  async function update(){
    clearTimeout(timeout);
    request?.abort();
    f.quote_token.value='';
    const controller=request=new AbortController();
    const data=new FormData();
    for(const key of ['room_id','check_in','check_out','rooms_needed','services','csrf_token']){
      for(const value of new FormData(form).getAll(key)) data.append(key,value);
    }
    document.querySelector('#selectedDates').textContent=[f.check_in.value,f.check_out.value].join(' – ').replaceAll('T',' ');
    document.querySelector('#nightCount').textContent='';
    bar.textContent=price.textContent='…';retry.hidden=true;
    submit.disabled=true;
    const hallPrice=document.getElementById('hallPrice');
    if(hallPrice)hallPrice.textContent='…';
    document.getElementById('payBy').textContent='…';
    if(due) due.textContent='…';
    const amounts=summary.querySelectorAll('[data-amount]');
    amounts.forEach(n=>n.parentElement.hidden=true);
    if(!party()||!f.check_in.value||!f.check_out.value)return;
    const deadline=setTimeout(()=>controller.abort(),10000);
    try {
      const response=await fetch(summary.dataset.quote,{method:'POST',body:data,signal:controller.signal});
      const q=await response.json();
      if(controller!==request)return;
      if(!response.ok||q.total==null||!q.quote_token){
        if(hall&&q.alternatives?.length){
          price.textContent=hallPrice.textContent='—';
          bar.textContent=error.textContent=q.error;
          retry.hidden=false;
          error.append(document.createElement('br'),tr('Same session on another date','نفس الفترة في تاريخ آخر'));
          for(const [a,b] of q.alternatives){
            const button=document.createElement('button');
            button.type='button';button.className='lookup m-1';button.textContent=a;
            button.onclick=()=>{
              f.check_in.value=a+f.check_in.value.slice(10);
              f.check_out.value=b+f.check_out.value.slice(10);
              document.getElementById('hallDate').textContent=a;
              f.check_in.dispatchEvent(new Event('input',{bubbles:true}));
            };
            error.append(button);
          }
          return;
        }
        if(q.alternatives?.length&&!hall){
          bar.textContent=error.textContent=q.error;retry.hidden=false;
          price.textContent='—';
          suggestDates(error,q.alternatives,f.check_in,f.check_out);
          return;
        }
        throw Error(q.error||tr('Check dates and quantity.','تحقق من التواريخ والعدد.'));
      }
      summary.dataset.mode=q.mode;
      const agreement=document.getElementById('agreeDeposit');
      agreement.hidden=document.getElementById('openDeposit').hidden=q.mode!=='any';
      document.getElementById('depositLine').hidden=q.mode==='any';
      for(const input of form.querySelectorAll('[name=services]:checked')){
        const service=q.services[input.value];
        input.nextElementSibling.textContent=service[document.documentElement.lang]+' · '+money(service.price);
      }
      document.getElementById('payBy').textContent=q.deadline;
      f.quote_token.value=q.quote_token;
      price.textContent=money(q.total);
      bar.textContent=tr('Total ','الإجمالي ')+money(q.total)+' · '+(q.mode==='any'?agreement.textContent:tr('Minimum ','الحد الأدنى ')+money(q.required))
        +(Number(q.extras)?' · '+tr('Includes extras ','يشمل إضافات ')+money(q.extras):'');
      if(!hall)bar.textContent+=' · '+f.guests_count.value+' '+tr('guests','ضيوف')+' · '+(q.nights||1)+' '+(q.nights?tr('nights','ليلة'):tr('day','يوم'))+' · '+f.rooms_needed.value+' / '+q.available+' '+tr('rooms available','غرف متاحة');
      if(due) due.textContent=q.mode==='any'?'':q.required;
      if(hallPrice) hallPrice.textContent=q.total;
      document.querySelector('#nightCount').textContent=hall?tr('1 session','فترة واحدة'):q.nights?q.nights+' '+tr(q.nights===1?'night':'nights','ليلة')+' · '+f.rooms_needed.value+' '+tr(f.rooms_needed.value==='1'?'room':'rooms','غرف'):tr('Day rental','حجز نهاري');
      q.discount=-Number(q.discount);
      q.balance=Number(q.total)-Number(q.required);
      amounts.forEach(node=>{
        const key=node.dataset.amount;
        node.parentElement.hidden=['balance','required'].includes(key)?summary.dataset.mode==='any':key!=='base'&&!Number(q[key]);
        node.textContent=node.parentElement.hidden?'':money(q[key]);
      });
      submit.disabled=false;
    }catch(e){
      if(controller!==request)return;
      price.textContent='—';
      if(hallPrice)hallPrice.textContent='—';
      f.quote_token.value='';
      error.textContent=e.name==='Error'?e.message:tr('Price unavailable. Retry to check your selection.','تعذر تحديث السعر. أعد المحاولة للتحقق من اختياراتك.');
      bar.textContent=error.textContent;retry.hidden=false;
    }finally{clearTimeout(deadline)}
  }
  form.addEventListener('input',e=>{
    if(!['check_in','check_out','rooms_needed','services','guests_count'].includes(e.target.name))return;
    submit.disabled=true;
    f.quote_token.value='';
    request?.abort();request=null;
    clearTimeout(timeout);timeout=setTimeout(update,180);
  });
  form.addEventListener('submit',e=>{
    if(submit.disabled||!f.quote_token.value||!party())e.preventDefault();
  });
  update();
}
connectCheckout();
document.addEventListener('checkout:render',connectCheckout);
