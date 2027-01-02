(() => {
  const note=document.getElementById('lookupNote');
  const form=note.closest('form'), button=form.querySelector('[type=submit]');
  const tr=(en,ar)=>document.documentElement.lang==='ar'?ar:en;
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    if(button.disabled)return;
    const data=new FormData(form);
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),15000);
    button.disabled=true;
    form.inert=true;
    note.textContent=tr('Checking booking…','جارٍ التحقق من الحجز…');
    try{
      const response=await fetch(form.action,{method:'POST',body:data,signal:controller.signal,mode:'same-origin',redirect:'error'});
      if(response.ok){
        const template=document.createElement('template');
        template.innerHTML=await response.text();
        const path=template.content.querySelector('section.receipt')?.dataset.statusUrl;
        if(!path||!/^\/(?:[^/]+\/)?receipt\/[0-9a-f]{32}$/.test(path))throw Error();
        location.replace(path);
        return;
      }
      if(response.status>=500)throw Error();
      if(form.elements.otp)form.elements.otp.value='';
      note.textContent=response.status===429?
        tr('Too many attempts. Wait before trying again.','محاولات كثيرة. انتظر قبل المحاولة مجدداً.'):
        tr('Check the reservation or group code and the original phone number.','تحقق من رمز الحجز أو المجموعة ورقم الهاتف المستخدم عند الحجز.')+
        (form.elements.otp?tr(' Enter a valid SMS code.',' أدخل رمز تحقق صالحاً.'):'');
    }catch{
      note.textContent=tr('Could not check your booking. Please try again.','تعذر التحقق من الحجز. أعد المحاولة.');
    }finally{
      clearTimeout(timer);
      form.inert=false;
      button.disabled=false;
    }
  });
})();
