const menu = document.querySelector('.menu');
const links = document.querySelector('#links');
function toggleMenu(open) {
  links.classList.toggle('expanded', open);
  menu.setAttribute('aria-expanded', String(open));
}
menu.addEventListener('click', () => toggleMenu(!links.classList.contains('expanded')));
links.addEventListener('click', () => toggleMenu(false));
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && links.classList.contains('expanded')) {
    toggleMenu(false);
    menu.focus();
  }
});
document.querySelectorAll('[data-slider]').forEach(slider => {
  const images = slider.querySelectorAll('img');
  let index = 0;
  slider.querySelectorAll('[data-step]').forEach(button => {
    button.onclick = () => {
      images[index].hidden = true;
      index = (index + Number(button.dataset.step) + images.length) % images.length;
      images[index].hidden = false;
      slider.querySelector('span').textContent = (index + 1) + ' / ' + images.length;
    };
  });
});
function swipe(node, move) {
  let start;
  node.addEventListener('touchstart',e=>start=e.touches.length===1?e.touches[0]:null,{passive:true});
  node.addEventListener('touchend',e=>{
    if(!start)return;
    const end=e.changedTouches[0], dx=end.clientX-start.clientX;
    if(Math.abs(dx)>55&&Math.abs(dx)>Math.abs(end.clientY-start.clientY))move(dx<0?1:-1);
    start=null;
  });
}
const gallery=document.querySelector('#gallery');
if(gallery){
  const thumbnails=[...gallery.querySelectorAll('[data-photo]')], masonry=gallery.querySelector('.masonry');
  const viewer=gallery.querySelector('.lightbox'), picture=viewer.querySelector('img'),zoom=gallery.querySelector('[data-zoom]');
  let current=0;
  const grid=()=>{viewer.hidden=zoom.hidden=true;masonry.hidden=false;gallery.scrollTop=0};
  function show(index){
    current=(index+thumbnails.length)%thumbnails.length;
    const selected=thumbnails[current];
    viewer.hidden=zoom.hidden=false;masonry.hidden=true;
    picture.classList.remove('zoomed');
    picture.src=selected.dataset.full;picture.alt=selected.querySelector('img').alt;
    viewer.querySelector('span').textContent=(current+1)+' / '+thumbnails.length+'  '+selected.dataset.caption;
    if(!gallery.open)gallery.showModal();
    gallery.scrollTop=0;
    zoom.focus({preventScroll:true});
  }
  gallery.querySelector('[data-grid]').onclick=grid;
  document.querySelectorAll('[data-open]').forEach(btn=>btn.onclick=()=>{grid();gallery.showModal()});
  document.querySelectorAll('[data-preview]').forEach(btn=>btn.onclick=()=>show(Number(btn.dataset.preview)));
  thumbnails.forEach((btn,i)=>btn.onclick=()=>show(i));
  zoom.onclick=picture.onclick=()=>picture.classList.toggle('zoomed');
  gallery.querySelectorAll('[data-shift]').forEach(btn=>btn.onclick=()=>show(current+Number(btn.dataset.shift)));
  gallery.onkeydown=e=>{
    if(!viewer.hidden&&['ArrowLeft','ArrowRight'].includes(e.key))show(current+(e.key==='ArrowRight'?1:-1));
  };
  swipe(viewer,n=>{if(!picture.classList.contains('zoomed'))show(current+n)});
}
const slides=[...document.querySelectorAll('[data-slide-url]')];
if(slides.length){
  const lead=document.querySelector('.lead-photo'), pause=document.querySelector('[data-pause]');
  let index=0, playing=!matchMedia('(prefers-reduced-motion: reduce)').matches;
  const move=n=>{
    slides[index].setAttribute('aria-pressed','false');
    index=(n+slides.length)%slides.length;
    const btn=slides[index];btn.setAttribute('aria-pressed','true');
    lead.srcset=btn.dataset.srcset;lead.src=btn.dataset.slideUrl;
    lead.style.objectPosition=btn.dataset.focus;
    const second=document.querySelector('.scenery .secondary');
    if(second)second.src=slides[(index+1)%slides.length].dataset.slideUrl;
    if(playing)lead.animate([{opacity:.5},{opacity:1}],{duration:550});
  };
  const play=on=>{playing=on;pause.textContent=on?'Ⅱ':'▶'};
  play(playing);
  pause.onclick=()=>play(!playing);
  slides.forEach((btn,i)=>btn.onclick=()=>{play(false);move(i)});
  document.querySelectorAll('[data-slide]').forEach(btn=>btn.onclick=()=>{play(false);move(index+Number(btn.dataset.slide))});
  swipe(document.querySelector('.cover'),n=>{play(false);move(index+n)});
  setInterval(()=>{if(playing&&!document.hidden&&!gallery?.open&&!document.querySelector('.cover:focus-within'))move(index+1)},7000);
}
const chat=document.querySelector('#whatsapp');
if(chat){
  const url=new URL(chat.href);
  const inline=document.querySelector('#search')?chat.cloneNode(true):null;
  if(inline){
    inline.removeAttribute('id');inline.className='inline-chat';
    document.querySelector('#searchForm').after(inline);
  }
  function updateChat(){
    const f=document.querySelector('#bookingForm,#searchForm')?.elements;
    const dates=document.querySelector('[data-dates][data-booking]')?.dataset;
    const msg=[chat.dataset.message,chat.dataset.space||f?.session_type?.selectedOptions?.[0]?.textContent||dates?.space,
      f?.booking_date?.value||f?.check_in?.value,f?.check_out?.value,dates?.dates,
      !f&&!dates?document.querySelector('.criteria')?.innerText:''].filter(Boolean);
    url.searchParams.set('text',msg.join(' · ').replaceAll('T00:00:00',''));
    chat.href=url.href;
    if(inline)inline.href=url.href;
  }
  updateChat();document.addEventListener('input',updateChat);
}
if(document.querySelector('.booking')){
  const detail=document.querySelector('#summary details');
  const narrow=matchMedia('(max-width:1050px)');
  if(detail){
    detail.open=!narrow.matches;
    narrow.addEventListener('change',()=>detail.open=!narrow.matches);
  }
}
const searchBox=document.getElementById('search');
if(searchBox) new IntersectionObserver(([entry])=>{
  document.body.classList.toggle('search-visible',entry.isIntersecting);
}).observe(searchBox);
if(document.body.hasAttribute('data-preview')){
  document.querySelectorAll('form').forEach(form=>{if(form.method!=='dialog')form.onsubmit=e=>e.preventDefault()});
}
