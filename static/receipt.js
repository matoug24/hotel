(() => {
  'use strict';
  let root = document.querySelector('section.receipt');
  if (!root || document.body.hasAttribute('data-preview')) return;
  const ar = document.documentElement.lang === 'ar';
  const tr = (en, arabic) => ar ? arabic : en;
  const url = root.dataset.statusUrl;
  const currency = root.dataset.currency;
  const digits = currency === 'LYD' ? 3 : 2;
  const states = new WeakMap();
  let checking = null, uploading = false, deferred = false;
  const status = text => { root.querySelector('[data-update]').textContent = text; };
  const note = (form, text) => { form.querySelector('[data-file-note]').textContent = text; };
  const field = form => form.querySelector('.proof-field');
  const controls = form => [...form.querySelectorAll('[name=room_ids]')];
  const selected = form => controls(form).filter(c => c.checked);
  const state = form => states.get(field(form));
  const randomId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2,'0')).join('');
  const invalid = tr('Choose a readable JPEG, PNG or WebP photo or screenshot.',
                     'اختر صورة واضحة أو لقطة شاشة بصيغة JPEG أو PNG أو WebP.');
  const uncertain = tr('Upload not confirmed. Check status before retrying. Do not transfer money again.',
                       'لم نتأكد من وصول الإيصال. حدّث الحالة قبل إعادة المحاولة ولا تحوّل المال مجدداً.');
  const retry = tr('No matching upload found. You can retry sending this image.',
                   'لم يظهر الإيصال المرسل. يمكنك إعادة إرسال الصورة.');
  const confirmed = tr('Receipt delivered. See the latest booking status below.',
                       'تم استلام الإيصال. راجع آخر حالة للحجز أدناه.');

  function groupTotal(form) {
    const out = form.querySelector('.selection-total');
    if (!out) return;
    const rows = selected(form);
    const scale = 10 ** digits;
    const total = rows.reduce((n,c) => n + Math.round(Number(c.dataset.balance)*scale), 0);
    const first = rows.map(c => c.dataset.deadline).filter(Boolean).sort()[0];
    out.textContent = [
      tr('Rooms selected','الغرف المحددة') + ' ' + rows.length,
      tr('Outstanding balance','إجمالي المتبقي') + ' ' + (total/scale).toFixed(digits) + ' ' + currency,
      first && tr('Earliest deadline in Tripoli','أقرب مهلة بتوقيت طرابلس') + ' ' + first
    ].filter(Boolean).join(' · ');
  }
  function enable(form) {
    const s = state(form);
    const ready = s?.file && !s.unsure && (!s.preview || form.querySelector('[data-legible]').checked);
    form.querySelector('button[type=submit],button:not([type])').disabled =
      uploading || !!checking || !ready || (controls(form).length > 0 && selected(form).length < 2);
  }
  const requestNote=(form,text)=>{form.querySelector('[data-request-note]').textContent=text;};
  const sent=tr('Request received. Review the latest status below.','تم استلام الطلب. راجع الحالة أدناه.');
  function sync() {
    for(const form of root.querySelectorAll('[data-guest-request]')){
      form.querySelector('[type=submit]').disabled=uploading||!!checking||!!form.dataset.uncertain;
    }
    for (const form of root.querySelectorAll('[data-proof]')) {
      groupTotal(form);
      enable(form);
    }
  }
  function free(s) {
    if (s?.preview) URL.revokeObjectURL(s.preview);
  }
  async function choose(form) {
    const box = field(form);
    free(states.get(box));
    const s = {id: randomId()};
    states.set(box,s);
    const input = box.querySelector('[name=proof]');
    const file = input.files[0];
    box.querySelector('[data-resize]').hidden = true;
    box.querySelector('[data-preview-box]').hidden = true;
    box.querySelector('[data-legible]').checked = false;
    enable(form);
    note(form,'');
    if (!file) return;
    if (!['image/jpeg','image/png','image/webp'].includes(file.type)) return note(form,invalid);
    if (file.size > 24*1024*1024) return note(form,tr('Choose a smaller photo or take a screenshot. This file exceeds 24 MB.',
      'اختر صورة أصغر أو التقط لقطة شاشة. حجم الملف يتجاوز 24 ميغابايت.'));
    const src = URL.createObjectURL(file);
    const img = new Image();
    try {
      img.src = src;
      await img.decode();
      if (states.get(box) !== s) return;
      const current = box.closest('form');
      const pixels = img.naturalWidth * img.naturalHeight;
      if (pixels > 40000000) {
        note(current,tr('Crop the receipt or take a screenshot. This photo exceeds 40 megapixels.',
          'قص صورة الإيصال أو التقط لقطة شاشة. دقة الصورة تتجاوز 40 ميغابكسل.'));
      } else if (file.size > 5*1024*1024 || pixels > 15000000) {
        note(current, file.size > 5*1024*1024
          ? tr('Over 5 MB. Resize here or choose a smaller image.','الحجم أكبر من 5 ميغابايت. صغّر الصورة هنا أو اختر صورة أصغر.')
          : tr('Over 15 megapixels. Resize here or choose a smaller image.','الدقة أعلى من 15 ميغابكسل. صغّر الصورة هنا أو اختر صورة أصغر.'));
        box.querySelector('[data-resize]').hidden = false;
      } else {
        s.file = file;
        enable(current);
      }
    } catch {
      if (states.get(box) === s) box.querySelector('[data-file-note]').textContent = invalid;
    } finally { URL.revokeObjectURL(src); }
  }

  async function resize(button) {
    const box = button.closest('.proof-field');
    const s = states.get(box);
    const file = box.querySelector('[name=proof]').files[0];
    if (!file || !s || button.disabled) return;
    button.disabled = true;
    const src = URL.createObjectURL(file);
    try {
      const img = new Image();
      img.src = src;
      await img.decode();
      const canvas = document.createElement('canvas');
      const scale = Math.min(1,1800/Math.max(img.naturalWidth,img.naturalHeight));
      canvas.width = Math.max(1, Math.round(img.naturalWidth*scale));
      canvas.height = Math.max(1, Math.round(img.naturalHeight*scale));
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#fff';
      ctx.fillRect(0,0,canvas.width,canvas.height);
      ctx.drawImage(img,0,0,canvas.width,canvas.height);
      const blob = await new Promise(resolve => canvas.toBlob(resolve,'image/jpeg',0.93));
      if (states.get(box) !== s) return;
      if (!blob || blob.size > 5*1024*1024) throw new Error();
      s.file = blob;
      s.preview = URL.createObjectURL(blob);
      box.querySelector('[data-receipt-preview]').src = s.preview;
      box.querySelector('[data-enlarge]').href = s.preview;
      box.querySelector('[data-preview-box]').hidden = false;
      button.hidden = true;
      note(box.closest('form'),tr('Review the resized copy before sending. Your original is unchanged.',
                                 'راجع النسخة المصغرة قبل إرسالها. صورتك الأصلية لم تتغير.'));
    } catch {
      if (states.get(box) === s) box.querySelector('[data-file-note]').textContent =
        tr('Could not resize. Choose a smaller screenshot.','تعذر التصغير. اختر لقطة شاشة أصغر.');
    } finally {
      URL.revokeObjectURL(src);
      button.disabled = false;
    }
  }

  // Reuse live file controls. Browsers do not allow restoring a file from its name.
  function render(html) {
    const template = document.createElement('template');
    template.innerHTML = html;
    const fresh = template.content.querySelector('section.receipt');
    if (!fresh || fresh.dataset.statusUrl !== url) throw new Error();
    const received = new Set([...fresh.querySelectorAll('[data-upload]')].map(n => n.dataset.upload));
    const drafts = [...root.querySelectorAll('[data-draft],[data-proof]')];
    const active = document.activeElement;
    let focus, message = '';
    for (const old of drafts) {
      const next = old.dataset.proof ? fresh.querySelector('[data-proof="'+old.dataset.proof+'"]')
        : fresh.querySelector('[data-draft="'+old.dataset.draft+'"]');
      if(old.hasAttribute('data-guest-request')){
        const id=old.elements.submission.value;
        if([...fresh.querySelectorAll('[data-received]')].some(n=>n.dataset.received===id)){
          message=sent;
          continue;
        }
        const inputs=[...old.querySelectorAll('[name=arrival],[name=departure],[name=session],[name=details]')];
        const draft=inputs.map(n=>n.value).filter(Boolean).join(' · ');
        if(!next){
          if(draft){
            const copy=document.createElement('p');
            copy.dataset.unsent='';
            copy.textContent=tr('Unsent draft','مسودة لم ترسل')+' · '+old.closest('[data-booking]').dataset.booking+' · '+draft;
            fresh.querySelector('.status-tools').after(copy);
          }
          if(old.dataset.uncertain||draft||old.elements.reviewed?.checked)
            message=tr('Reservation updated. Review its status before continuing.','تغيّرت حالة الحجز. راجعها قبل المتابعة.');
          continue;
        }
        if(old.closest('details').open)next.closest('details').open=true;
        let changed=old.elements.revision.value!==next.elements.revision.value;
        for(const input of inputs){
          const other=next.elements.namedItem(input.name);
          if(!other){changed=true;continue}
          other.value=input.value;
          if(other.value!==input.value)changed=true;
        }
        if(!changed){
          next.elements.submission.value=id;
          if(old.elements.reviewed)next.elements.reviewed.checked=old.elements.reviewed.checked;
          if(old.dataset.uncertain){
            next.dataset.retry='1';
            requestNote(next,tr('No matching request found. You can retry.','لم يظهر طلب مطابق. يمكنك إعادة المحاولة.'));
          }
        }else{
          requestNote(next,tr('Details changed. Review the reservation again.','تغيرت التفاصيل. راجع الحجز مجدداً.'));
        }
        if(old.contains(active))focus=next.elements.namedItem(active.name);
        continue;
      }
      const s = state(old);
      const text = old.elements.namedItem('details');
      if (s && received.has(s.id)) {
        free(s);
        message = confirmed;
        continue;
      }
      if (!next) {
        free(s);
        if (text?.value) {
          const draft = document.createElement('p');
          draft.textContent = tr('Unsent draft','مسودة لم ترسل') + ' · ' + text.value;
          draft.dataset.unsent = '';
          fresh.querySelector('.status-tools').after(draft);
        }
        if (s || text?.value) message = tr('The reservation changed. Review its status before continuing.',
                                           'تغيّرت حالة الحجز. راجعها قبل المتابعة.');
        continue;
      }
      if (old.closest('details')?.open) next.closest('details').open = true;
      if (text) next.elements.details.value = text.value;
      if (old.contains(active)) focus = next.elements.namedItem(active.name);
      if (!old.dataset.proof) continue;
      const ids = selected(old).map(c => c.value);
      for (const c of controls(next)) c.checked = ids.includes(c.value);
      field(next).replaceWith(field(old));
      if (s?.unsure) {
        s.unsure = false;
        note(next,retry);
      }
      if (ids.length !== selected(next).length) {
        for (const c of controls(next)) c.checked = false;
        if (s) s.id = randomId();
        note(next,tr('Available rooms changed. Select the rooms again.','تغيّرت الغرف المتاحة. أعد تحديد الغرف.'));
      }
    }
    for (const draft of root.querySelectorAll('[data-unsent]')) fresh.querySelector('.status-tools').after(draft);
    root.replaceWith(fresh);
    root = fresh;
    sync();
    if (focus?.focus) focus.focus({preventScroll:true});
    document.dispatchEvent(new Event('receipt-updated'));
    status(message || tr('Status checked.','تم تحديث الحالة.'));
  }

  async function request(path, options, ms) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(),ms);
    try {
      const response = await fetch(path,{...options,signal:controller.signal,cache:'no-store',mode:'same-origin'});
      const body = await response.text();
      return {response,body};
    } finally { clearTimeout(timer); }
  }
  function refresh() {
    if (uploading) { deferred = true; return; }
    if (checking) return checking;
    status(tr('Checking status…','جارٍ تحديث الحالة…'));
    checking = request(url,{},15000).then(({response,body}) => {
      if (!response.ok) throw new Error();
      render(body);
    }).catch(() => {
      status(tr('Could not check status. Last known details are shown. Try again or open My booking.',
                'تعذر تحديث الحالة. تظهر آخر بيانات متاحة. حاول مجدداً أو افتح حجزي.'));
    }).finally(() => { checking = null; sync(); });
    sync();
    return checking;
  }
  async function sendGuestRequest(form){
    if(uploading||checking||form.dataset.uncertain||!form.isConnected)return;
    const data=new FormData(form);
    const id=data.get('submission');
    const fieldset=form.querySelector('fieldset');
    uploading=true;
    fieldset.disabled=true;
    sync();
    requestNote(form,tr('Sending request…','جارٍ إرسال الطلب…'));
    try{
      const {response,body}=await request(form.action,{method:'POST',body:data},20000);
      if(response.ok&&body.includes('data-received="'+id+'"')){
        render(body);
      }else if(response.status===400||response.status===422){
        requestNote(form,tr('Check your dates and session or describe the change in Notes.','تحقق من التواريخ والفترة أو صف التعديل في الملاحظات.'));
      }else if(response.status===429){
        requestNote(form,tr('Too many requests. Try again later.','طلبات كثيرة. حاول لاحقاً.'));
      }else throw Error();
    }catch{
      form.dataset.uncertain='1';
      requestNote(form,tr('Delivery uncertain. Check reservation status before retrying.','لم نتأكد من وصول الطلب. تحقق من حالة الحجز قبل إعادة المحاولة.'));
      deferred=true;
    }finally{
      uploading=false;
      fieldset.disabled=!!form.dataset.uncertain;
      sync();
      if(deferred){deferred=false;await refresh()}
    }
  }
  document.addEventListener('input',event=>{
    const form=event.target.closest('[data-guest-request]');
    if(form?.dataset.retry){
      form.elements.submission.value=randomId();
      delete form.dataset.retry;
      requestNote(form,'');
    }
  });
  async function send(form) {
    if (uploading || checking || !form.isConnected) return;
    const s = state(form);
    if (!s?.file || s.unsure || (s.preview && !form.querySelector('[data-legible]').checked)) return;
    if (controls(form).length && selected(form).length < 2) return;
    const data = new FormData(form);
    data.set('proof', s.file, s.preview ? 'receipt.jpg' : 'receipt.'+s.file.type.split('/')[1]);
    data.set('upload_id',s.id);
    uploading = true;
    form.setAttribute('aria-busy','true');
    for (const input of form.querySelectorAll('input')) input.disabled = true;
    sync();
    note(form,tr('Sending receipt…','جارٍ إرسال الإيصال…'));
    try {
      const {response,body} = await request(form.action,
        {method:'POST',body:data,headers:{Accept:'application/json'}},60000);
      if (response.ok && body.includes('data-upload="'+s.id+'"')) {
        render(body);
      } else if (response.status === 400 || response.status === 413 || response.status === 422) {
        let detail;
        try { detail = JSON.parse(body).detail; } catch {}
        note(form,typeof detail === 'string' ? detail : invalid);
      } else { throw new Error(); }
    } catch {
      s.unsure = true;
      note(form,uncertain);
      deferred = true;
    } finally {
      uploading = false;
      const current = root.querySelector('[data-proof="'+form.dataset.proof+'"]');
      if (current) {
        current.removeAttribute('aria-busy');
        for (const input of current.querySelectorAll('input')) input.disabled = false;
      }
      sync();
      if (deferred) { deferred = false; await refresh(); }
    }
  }
  document.addEventListener('change', e => {
    const form = e.target.closest('[data-proof]');
    if (!form) return;
    if (e.target.name === 'proof') choose(form);
    if (e.target.name === 'room_ids') {
      groupTotal(form);
      if (state(form)) state(form).id = randomId();
    }
    enable(form);
  });
  document.addEventListener('click', e => {
    const resizeButton = e.target.closest('[data-resize]');
    if (resizeButton) resize(resizeButton);
    if (e.target.closest('[data-refresh]')) {
      e.preventDefault();
      refresh();
    }
  });
  document.addEventListener('submit', e => {
    if(e.target.matches('[data-guest-request]')){
      e.preventDefault();
      sendGuestRequest(e.target);
      return;
    }
    if (!e.target.matches('[data-proof]')) return;
    e.preventDefault();
    send(e.target);
  });
  document.addEventListener('hold-ended',refresh);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refresh();
  });
  window.addEventListener('pageshow',e => { if (e.persisted) refresh(); });
  sync();
})();
