// Keep the exact submitted fields in this page only. Checking never resubmits a reservation.
(() => {
  const tr=(en,ar)=>document.documentElement.lang==='ar'?ar:en;
  const main=document.querySelector('#main');
  let busy=false;
  main.addEventListener('submit',async event=>{
    const form=event.target;
    if(event.defaultPrevented||!form.matches('#bookingForm,[data-requote]'))return;
    if(event.submitter?.name==='edit_selection'&&!busy)return; // Native POST, no OTP needed.
    event.preventDefault();
    if(busy)return;
    busy=true;
    const fields=new FormData(form);
    const notice=document.createElement('div'), message=document.createElement('p');
    const check=document.createElement('button'), follow=document.createElement('a');
    notice.className='alert alert-info mt-3';
    message.setAttribute('role','status');
    check.type='button';check.className='lookup me-2 mb-2';
    check.textContent=tr('Check reservation','تحقق من الحجز');
    follow.href=new URL('../manage',form.action);
    follow.textContent=tr('My booking','حجزي');
    check.hidden=follow.hidden=true;
    notice.append(message,check,follow);
    form.inert=true;
    form.after(notice);
    async function send(checking){
      check.disabled=true;
      message.textContent=checking?tr('Checking your reservation…','جارٍ التحقق من الحجز…'):tr('Reserving…','جارٍ الحجز…');
      const controller=new AbortController();
      const timer=setTimeout(()=>controller.abort(),20000);
      try{
        const url=checking?new URL('check',form.action):form.action;
        const response=await fetch(url,{method:'POST',body:fields,signal:controller.signal,redirect:'error'});
        const html=await response.text();
        const page=new DOMParser().parseFromString(html,'text/html');
        const receipt=page.querySelector('section.receipt')?.dataset.statusUrl;
        if(response.ok&&receipt&&/^\/(?:[^/]+\/)?receipt\/[0-9a-f]{32}$/.test(receipt)){
          location.replace(receipt);
          return;
        }
        const next=page.querySelector('main#main');
        if(!checking&&response.status===409&&next?.querySelector('#bookingForm,[data-requote]')){
          document.querySelector('dialog.date-dialog')?.remove();
          main.replaceChildren(...next.childNodes);
          busy=false;
          document.dispatchEvent(new Event('checkout:render'));
          main.tabIndex=-1;main.focus();main.scrollIntoView();
          return;
        }
        if(!checking&&[400,403,422,429].includes(response.status)){
          message.textContent=response.status===429?tr('Too many requests. Wait before trying again.','طلبات كثيرة. انتظر قبل المحاولة مجدداً.'):
            response.status===403&&form.elements.otp?tr('Check your SMS code or request another.','تحقق من رمز الرسالة أو اطلب رمزاً جديداً.'):
            tr('Check your details. Refresh the page if your session expired.','تحقق من بياناتك وحدّث الصفحة إذا انتهت الجلسة.');
          busy=false;form.inert=false;
          form.addEventListener('submit',()=>notice.remove(),{once:true});
          return;
        }
      }catch{
        // A lost response is not evidence that the server rejected the booking.
      }finally{
        clearTimeout(timer);
        fields.delete('otp');
        fields.delete('quote_token');
      }
      message.textContent=tr('We couldn’t confirm the result. Check again before booking again, or use My booking.','لم نتمكن من تأكيد النتيجة. تحقق مجدداً قبل إجراء حجز آخر أو استخدم حجزي.');
      check.hidden=follow.hidden=check.disabled=false;
      check.focus();
    }
    check.onclick=()=>send(true);
    await send(false);
  });
  window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()});
})();
