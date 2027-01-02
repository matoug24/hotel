(() => {
  const button=document.querySelector('[data-copy-request]');
  if(!button)return;
  const tr=(en,ar)=>document.documentElement.lang==='ar'?ar:en;
  button.addEventListener('click',()=>{
    const fields=button.form.elements;
    const note=button.parentElement.querySelector('[data-copy-status]');
    const {arrival,departure,session}=button.dataset;
    if(session&&![...fields.session_type.options].some(o=>o.value===session&&!o.disabled)){
      note.textContent=tr('This session is no longer available.','هذه الفترة لم تعد متاحة.');
      return;
    }
    for(const [field,value] of [[fields.booking_date||fields.check_in,arrival],[fields.check_out,departure],[fields.session_type,session]]){
      if(!value)continue;
      field.value=value;
      field.dispatchEvent(new Event('input',{bubbles:true}));
      field.dispatchEvent(new Event('change',{bubbles:true}));
    }
    note.textContent=tr('Copied. Review and save the booking, then refresh the request for approval.','تم النسخ. راجع الحجز واحفظه ثم حدّث الطلب للموافقة.');
  });
})();
