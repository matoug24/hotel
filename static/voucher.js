// Receipt data remains in the current browser, including Arabic glyph shaping.
function bindVoucher() {
  const root = document.querySelector('section.receipt');
  const cards = [...root.querySelectorAll('[data-booking]')];
  const text = node => node.innerText.trim();
  const download = (blob, file) => {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = file;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 30000);
  };
  const title = root.dataset.property;
  const escapeCalendar = s => s.replace(/[\\;,]/g, '\\$&').replace(/\r?\n/g, '\\n');
  const calendarDate = date => date.toISOString().replace(/[-:]/g, '').split('.')[0] + 'Z';
  root.querySelectorAll('[data-calendar]').forEach(button => {
    button.onclick = () => {
      const b = button.closest('[data-booking]').dataset;
      const lines = ['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//LibyanBooking//Reservations//EN','BEGIN:VEVENT',
        'UID:'+b.booking+'@'+location.hostname, 'DTSTAMP:'+calendarDate(new Date()),
        'DTSTART:'+b.start, 'DTEND:'+b.end, 'SUMMARY:'+escapeCalendar(title+' · '+b.space),
        'LOCATION:'+escapeCalendar(root.dataset.address), 'STATUS:'+b.calendarStatus,'END:VEVENT','END:VCALENDAR',''];
      const folded = lines.map(line => {
        let result = '', count = 0;
        for (const char of line) {
          const size = new TextEncoder().encode(char).length;
          if (count + size > 74) { result += '\r\n '; count = 1; }
          count += size;
          result += char;
        }
        return result;
      });
      download(new Blob([folded.join('\r\n')], {type:'text/calendar;charset=utf-8'}),'reservation.ics');
    };
  });
  root.querySelector('[data-share]').onclick = async () => {
    // Deliberately omit the private receipt URL, reference, guest and payment details.
    const message = [title, root.dataset.address, ...cards.map(c => c.dataset.space+' · '+c.dataset.dates+' · '+c.dataset.status)].join('\n');
    try {
      if (navigator.share) return await navigator.share({text:message});
      await navigator.clipboard.writeText(message);
      root.querySelector('[data-feedback]').textContent = root.dataset.copied;
    } catch (e) {
      if (e.name !== 'AbortError') window.prompt(title,message);
    }
  };
  root.querySelector('[data-print]').onclick = () => window.print();
  const timer = root.querySelector('[data-countdown]');
  if (timer) {
    const end = Date.now() + Number(timer.dataset.countdown)*1000;
    const tick = () => {
      if (!root.isConnected) return;
      const left = Math.max(0,Math.ceil((end-Date.now())/1000));
      timer.textContent = left ? [Math.floor(left/3600), Math.floor(left/60)%60, left%60].map(n=>String(n).padStart(2,'0')).join(':') : timer.dataset.expired;
      if (left) setTimeout(tick,1000);
      else root.dispatchEvent(new Event('hold-ended', {bubbles:true}));
    };
    tick();
  }

  // One A4 image per booking. Canvas handles bidirectional text and local fonts.
  function voucher(card) {
    const canvas = document.createElement('canvas');
    canvas.width=1240; canvas.height=1754;
    const ctx=canvas.getContext('2d'), rtl=document.documentElement.dir==='rtl';
    const x=rtl?1150:90;
    ctx.direction=rtl?'rtl':'ltr';
    ctx.textAlign='start';
    ctx.fillStyle='#fff';
    ctx.fillRect(0,0,1240,1754);
    ctx.fillStyle='#143d40';
    ctx.fillRect(0,0,1240,300);
    ctx.fillStyle='#fff';
    ctx.font='bold 56px Arial';
    const logo=document.querySelector('.identity img');
    const hasLogo=logo?.complete && logo.naturalWidth;
    if(hasLogo){
      const scale=Math.min(154/logo.naturalWidth,110/logo.naturalHeight);
      ctx.drawImage(logo,rtl?90:996,72,logo.naturalWidth*scale,logo.naturalHeight*scale);
    }
    ctx.fillText(title,x,130,hasLogo?870:1060);
    ctx.font='34px Arial';
    ctx.fillText(root.dataset.address,x,210,1060);
    ctx.fillStyle='#143d40';
    ctx.font='bold 50px Arial';
    ctx.fillText(card.dataset.booking,x,420,1060);
    ctx.font='bold 34px Arial';
    ctx.fillText(card.dataset.status,x,488,1060);
    let y=572;
    const rows=card.querySelectorAll('dl > div');
    const step=Math.min(91,Math.floor(1000/rows.length));
    for (const row of rows) {
      ctx.fillStyle='#eaf1ef';
      ctx.fillRect(90,y,1060,2);
      ctx.fillStyle='#456466';
      ctx.font='30px Arial';
      ctx.fillText(text(row.querySelector('dt')),x,y+50,375);
      ctx.fillStyle='#102f32';
      ctx.font='bold 32px Arial';
      ctx.textAlign='end';
      ctx.fillText(text(row.querySelector('dd')),rtl?90:1150,y+50,655);
      ctx.textAlign='start';
      y+=step;
    }
    ctx.font='32px Arial';
    const deadline=card.querySelector('[data-room-due]')?null:root.querySelector('.deadline [data-due]');
    if (deadline && card.dataset.calendarStatus==='TENTATIVE') ctx.fillText(text(deadline).replace(/\n/g,' · '),x,y+54,1060);
    ctx.fillText(root.dataset.contact,x,1650,1060);
    return Uint8Array.from(atob(canvas.toDataURL('image/jpeg',.94).split(',')[1]), ch=>ch.charCodeAt(0));
  }
  function pdf() {
    const chunks=[], offsets=[0];
    let size=0;
    const add = data => {
      const bytes=typeof data==='string'?new TextEncoder().encode(data):data;
      chunks.push(bytes); size+=bytes.length;
    };
    const obj=(id,body)=>{offsets[id]=size;add(id+' 0 obj\n'+body+'\n')};
    add('%PDF-1.4\n');
    obj(1,'<< /Type /Catalog /Pages 2 0 R >>\nendobj');
    obj(2,'<< /Type /Pages /Count '+cards.length+' /Kids ['+cards.map((_,i)=>(3+i*3)+' 0 R').join(' ')+'] >>\nendobj');
    cards.forEach((card,i)=>{
      const id=3+i*3, image=voucher(card), draw='q 595 0 0 842 0 0 cm /V Do Q\n';
      obj(id,'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /XObject << /V '+(id+2)+' 0 R >> >> /Contents '+(id+1)+' 0 R >>\nendobj');
      obj(id+1,'<< /Length '+draw.length+' >>\nstream\n'+draw+'endstream\nendobj');
      obj(id+2,'<< /Type /XObject /Subtype /Image /Width 1240 /Height 1754 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length '+image.length+' >>\nstream');
      add(image); add('\nendstream\nendobj\n');
    });
    const start=size;
    add('xref\n0 '+offsets.length+'\n0000000000 65535 f \n');
    for (const offset of offsets.slice(1)) add(String(offset).padStart(10,'0')+' 00000 n \n');
    add('trailer\n<< /Size '+offsets.length+' /Root 1 0 R >>\nstartxref\n'+start+'\n%%EOF');
    return new Blob(chunks,{type:'application/pdf'});
  }
  root.querySelector('[data-pdf]').onclick=()=>download(pdf(),'reservation.pdf');
}
document.addEventListener('receipt-updated', bindVoucher);
bindVoucher();
