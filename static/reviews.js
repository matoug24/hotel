(() => {
  const tr=(en,ar)=>document.documentElement.lang==='ar'?ar:en;
  const pending=new WeakSet();
  const summary=card=>[...card.querySelectorAll('[data-current]')].map(n=>n.textContent.trim()).join(' · ');

  async function request(url,options={}){
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),15000);
    try{
      const response=await fetch(url,{...options,mode:'same-origin',cache:'no-store',signal:controller.signal});
      return {response,body:await response.text()};
    }finally{clearTimeout(timeout)}
  }
  function tell(card,message){
    const note=card.querySelector('[data-review-note]');
    note.className='alert alert-info text-break';
    note.textContent=message;
    return note;
  }
  async function check(card,form,attempted){
    const {response,body}=await request(card.dataset.statusUrl);
    if(!response.ok)throw Error();
    const template=document.createElement('template');
    template.innerHTML=body;
    const fresh=template.content.querySelector('[data-review="'+card.dataset.review+'"]');
    if(!fresh||fresh.dataset.statusUrl!==card.dataset.statusUrl)throw Error();
    const draft=form.elements.explanation.value;
    const id=form.elements.decision_id.value;
    if(fresh.dataset.state!=='open'){
      const saved=fresh.dataset.decision===id;
      const note=tell(fresh,saved?tr('Your decision was saved.','تم حفظ قرارك.'):
        tr('Already resolved. Review the recorded decision.','تمت المراجعة مسبقاً. تحقق من القرار المسجّل.'));
      if(!saved&&draft){
        const copy=document.createElement('p');
        copy.textContent=tr('Unsent draft','مسودة لم تُرسل')+' · '+draft;
        note.append(copy);
      }
    }else{
      const next=fresh.querySelector('form');
      next.elements.explanation.value=draft;
      if(form.elements.stamp.value!==next.elements.stamp.value){
        const note=tell(fresh,tr('Booking changed. Check the new details before deciding.','تغير الحجز. راجع التفاصيل الجديدة قبل اتخاذ القرار.'));
        const previous=document.createElement('p');
        previous.textContent=tr('Previously','سابقاً')+' · '+summary(card);
        note.append(previous);
      }else{
        for(const name of ['transfer','portions','payment_method','payment_id']){
          const inputs=next.querySelectorAll('[name="'+name+'"]');
          form.querySelectorAll('[name="'+name+'"]').forEach((old,i)=>{
            if(inputs[i])inputs[i].value=old.value;
          });
        }
        next.elements.decision_id.value=id;
        tell(fresh,attempted?tr('Still open. Check the details before retrying.','الطلب ما زال مفتوحاً. راجع البيانات قبل إعادة المحاولة.'):
          tr('Request refreshed.','تم تحديث الطلب.'));
      }
    }
    card.replaceWith(fresh);
    fresh.scrollIntoView({block:'nearest'});
  }
  async function run(card,form,result){
    if(pending.has(card)||!card.isConnected)return;
    const data=new FormData(form);
    if(result==='declined'&&!data.get('explanation').trim()){
      tell(card,tr('Explain the decision to the guest.','وضّح السبب للضيف.'));
      form.elements.explanation.focus();
      return;
    }
    pending.add(card);
    form.inert=true;
    tell(card,tr('Checking request…','جارٍ التحقق من الطلب…'));
    try{
      if(result){
        card.dataset.attempted='1';
        data.set('result',result);
        try{
          const {response}=await request(form.action,{method:'POST',body:data,redirect:'manual'});
          if([400,422].includes(response.status)){
            form.inert=false;
            tell(card,tr('Check the payment details and guest message. The decision was not saved.',
              'راجع تفاصيل الدفع ورسالة الضيف. لم يُحفظ القرار.'));
            return;
          }
        }catch{
          // A disconnected client does not know whether the server committed.
        }
      }
      await check(card,form,!!card.dataset.attempted);
    }catch{
      const note=tell(card,tr('Status unknown. Check again before retrying.','الحالة غير معروفة. تحقق مجدداً قبل إعادة المحاولة.'));
      const retry=document.createElement('button');
      retry.type='button';
      retry.className='btn btn-outline-secondary mx-2';
      retry.textContent=tr('Check decision','تحقق من القرار');
      retry.onclick=()=>run(card,form);
      note.append(retry);
    }finally{pending.delete(card)}
  }
  document.addEventListener('submit',event=>{
    const form=event.target, card=form.closest('[data-review]');
    if(!card||!form.elements.decision_id)return;
    event.preventDefault();
    if(form.inert||!event.submitter?.value)return;
    run(card,form,event.submitter.value);
  },true);
  document.addEventListener('click',event=>{
    const button=event.target.closest('[data-review-check]');
    if(button)run(button.closest('[data-review]'),button.form);
  });
})();
