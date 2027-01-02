(() => {
  const tr=(en,ar)=>document.documentElement.lang==='ar'?ar:en;
  for(const out of document.querySelectorAll('[data-transaction]')){
    const form=out.closest('form'), f=form.elements;
    const initial=out.hasAttribute('data-initial'), currency=out.dataset.currency;
    const amount=initial?f.deposit:f.payment_amount||f.refund_payment||f.correction_amount;
    const method=f.payment_method, refund=!!f.refund_payment, correction=!!f.correction_amount;
    const digits=currency==='LYD'?3:2, scale=10n**BigInt(digits);
    // Work in integer minor units so the preview agrees with the Decimal ledger.
    function units(value){
      const [whole,fraction='']=String(value||'0').split('.');
      return BigInt(whole)*scale+BigInt(fraction.padEnd(digits,'0').slice(0,digits));
    }
    const money=value=>String(value/scale)+'.'+String(value%scale).padStart(digits,'0')+' '+currency;
    const paid=units(out.dataset.paid), due=units(out.dataset.due), total=units(out.dataset.total);
    const moved=()=>['check_in','check_out','booking_date','session_type','room_unit_id'].some(name=>{
      const field=f.namedItem(name);
      if(!field)return false;
      const original=field.options?([...field.options].find(o=>o.defaultSelected)||field.options[0])?.value:field.defaultValue;
      return field.value!==original;
    });
    function preview(){
      amount.setCustomValidity('');
      out.textContent='';
      if(method)method.required=!amount.disabled&&Number(amount.value)>0;
      if(amount.disabled||!amount.value)return;
      const fail=message=>{amount.setCustomValidity(message);out.textContent=message};
      if(!/^\d+(?:\.\d+)?$/.test(amount.value)||amount.validity.stepMismatch||amount.validity.rangeUnderflow){
        return fail(tr('Check the amount and currency precision.','تحقق من المبلغ وعدد المنازل العشرية.'));
      }
      if(amount.validity.rangeOverflow)return fail(tr('Amount exceeds the available balance.','المبلغ يتجاوز الرصيد المتاح.'));
      const delta=units(amount.value);
      if(!delta)return;
      if(!correction&&!refund&&f.status?.value==='pending'){
        return fail(tr('Choose Confirmed to record a payment.','اختر حالة مؤكد لتسجيل دفعة.'));
      }
      if(initial){
        out.textContent=tr('Initial payment','دفعة أولى')+' · '+money(delta);
      }else if(refund){
        out.textContent=tr('Refund still owed','المتبقي للاسترداد')+' · '+money(due)+' → '+money(due-delta);
      }else if(correction){
        const option=f.correction_id.selectedOptions[0];
        if(!option?.dataset.limit)return fail(tr('Choose the original payment.','اختر الدفعة الأصلية.'));
        if(delta>units(option.dataset.limit))return fail(tr('Exceeds the available correction.','يتجاوز مبلغ التصحيح المتاح.'));
        out.textContent=tr('Original payment','الدفعة الأصلية')+' · '+money(units(option.dataset.original))+
          ' · '+tr('After corrections','بعد التصحيحات')+' '+money(units(option.dataset.remaining)-delta)+
          ' · '+tr('Balance due','الرصيد المتبقي')+' '+money(total-paid+delta);
      }else{
        if(moved())return fail(tr('Save the move first. Clear the new payment to continue.','احفظ التعديل أولاً. امسح الدفعة الجديدة للمتابعة.'));
        out.textContent=tr('Paid','المدفوع')+' · '+money(paid)+' → '+money(paid+delta)+
          ' · '+tr('Balance due','الرصيد المتبقي')+' '+money(total-paid-delta);
      }
      if(method&&!method.value)out.textContent+=' · '+tr('Select a method.','اختر طريقة الدفع.');
    }
    form.addEventListener('input',preview);
    form.addEventListener('change',preview);
    preview();
    const message=document.createElement('div');
    message.setAttribute('role','status');
    form.after(message);
    const show=text=>{message.className='alert alert-info my-2';message.textContent=text};
    let busy=false;
    async function submit(data,check){
      if(busy)return;
      busy=true;form.inert=true;
      show(check?tr('Checking transaction…','جارٍ التحقق من المعاملة…'):tr('Saving…','جارٍ الحفظ…'));
      const controller=new AbortController();
      const timer=setTimeout(()=>controller.abort(),20000);
      try{
        const path=new URL(form.action).pathname+(check?'/check':'');
        const response=await fetch(path,{method:'POST',body:data,headers:{Accept:'application/json'},
          signal:controller.signal,redirect:'error',mode:'same-origin',cache:'no-store'});
        const result=await response.json();
        if(result.state==='saved'&&response.ok){
          location.replace(result.url);
          return;
        }
        if(result.state==='missing'&&check){
          show(tr('No matching entry found. Review the draft before retrying.','لم يتم العثور على معاملة مطابقة. راجع البيانات قبل إعادة المحاولة.'));
          form.inert=false;
        }else if(result.state==='changed'||result.state==='conflict'){
          show(tr('Booking changed. This draft was not applied. Review the latest booking before entering another amount.',
            'تغيّر الحجز. لم تُطبّق المسودة. راجع الحجز الحالي قبل إدخال مبلغ آخر.'));
          if(result.state==='changed'){
            const grid=document.createElement('div');
            grid.className='row row-cols-2 my-2';
            for(const [label,values] of [[tr('Before','سابقاً'),out.dataset],[tr('Current','حالياً'),result]]){
              const col=document.createElement('div');
              const balance=values.balance||'—';
              col.textContent=label+' · '+currency+' · '+tr('Paid','المدفوع')+' '+values.paid+' · '+
                tr('Balance','المتبقي')+' '+(balance??'—')+' · '+tr('Refund due','المتبقي للاسترداد')+' '+(values.due??values.refund_due);
              grid.append(col);
            }
            message.append(grid);
          }
          const link=document.createElement('a');
          link.className='btn btn-outline-primary';
          link.href=result.url||location.pathname;
          link.target='_blank';link.rel='noopener';
          link.textContent=tr('Open current booking','فتح الحجز الحالي');
          message.append(link);
        }else if(!check&&[400,403,409,422].includes(response.status)){
          show(typeof result.detail==='string'?result.detail:tr('Review the amount, method and booking status.','راجع المبلغ وطريقة الدفع وحالة الحجز.'));
          form.inert=false;
        }else throw Error();
      }catch{
        show(tr('Save not confirmed. Check the transaction before retrying.','لم يتأكد الحفظ. تحقق من المعاملة قبل إعادة المحاولة.'));
        const button=document.createElement('button');
        button.type='button';button.className='btn btn-outline-primary mx-2';
        button.textContent=tr('Check transaction','تحقق من المعاملة');
        button.onclick=()=>submit(data,true);
        message.append(button);
      }finally{
        clearTimeout(timer);busy=false;
        message.scrollIntoView({block:'nearest'});
      }
    }
    form.addEventListener('submit',event=>{
      if(form.inert){event.preventDefault();return}
      if(amount.disabled||!Number(amount.value))return;
      event.preventDefault();
      preview();
      if(form.reportValidity())submit(new FormData(form),false);
    });
  }
})();
