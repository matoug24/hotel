(() => {
  const tr=(en,ar)=>document.documentElement.lang==='ar'?ar:en;
  let until=0;
  function connect(){
    const button=document.getElementById('sendOtp');
    if(!button)return;
    const {guest_phone:phone,otp,csrf_token:csrf}=button.form.elements;
    const message=document.getElementById('otpMsg');
    const label=button.textContent;
    let sending=false,version=0,timer;
    function refresh(){
      clearTimeout(timer);
      if(!button.isConnected)return;
      const seconds=Math.ceil((until-Date.now())/1000);
      button.disabled=sending||seconds>0;
      button.textContent=sending?tr('Sending…','جارٍ الإرسال…'):seconds>0?
        tr('Send again in '+seconds+'s','أعد الإرسال بعد '+seconds+' ثانية'):label;
      if(seconds>0)timer=setTimeout(refresh,1000);
    }
    phone.addEventListener('input',()=>{
      version++;
      otp.value='';
      message.textContent='';
    });
    button.onclick=async()=>{
      if(button.disabled)return;
      const current=version;
      const data=new FormData();
      data.append('guest_phone',phone.value);
      data.append('csrf_token',csrf.value);
      data.append('purpose',button.dataset.purpose);
      sending=true;
      refresh();
      message.textContent='';
      const controller=new AbortController();
      const timeout=setTimeout(()=>controller.abort(),15000);
      try{
        const r=await fetch(button.dataset.url,{method:'POST',body:data,signal:controller.signal});
        if(r.status===429){
          message.textContent=tr('SMS limit reached (4 per hour). Try again later.','بلغت حد الرسائل (٤ في الساعة). حاول لاحقاً.');
          return;
        }
        if(!r.ok)throw Error();
        const result=await r.json();
        until=Date.now()+60000;
        if(current!==version)return;
        otp.value='';
        const masked=document.createElement('bdi');
        masked.dir='ltr';
        masked.textContent=result.masked;
        message.replaceChildren(tr('SMS sent to ','تم إرسال الرمز إلى '),masked,' · ',result.message);
        otp.focus();
      }catch{
        if(current===version)message.textContent=tr('Check the number and try again.','تحقق من الرقم وحاول مجدداً.');
      }finally{
        clearTimeout(timeout);
        sending=false;
        refresh();
      }
    };
    refresh();
  }
  connect();
  document.addEventListener('checkout:render',connect);
})();
