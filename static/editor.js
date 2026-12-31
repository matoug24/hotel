(() => {
  const editor=document.querySelector('#editor'), live=document.querySelector('#live'), frame=live.querySelector('iframe');
  let timer, active;
  const extras=editor.querySelector('#sample-extras');
  function syncPreview(){
    const photos=[...editor.querySelectorAll('#photos [name$="_group"]')];
    editor.querySelector('#cover-warning').hidden=photos.some(p=>p.value==='cover');
    for(const p of photos){
      const row=p.closest('.sort-line'), image=row.querySelector('img');
      Object.assign(image.style,{width:'60px',height:'100px',objectFit:'cover',objectPosition:row.querySelector('[name$="_focus"]').value});
    }
    const selected=new FormData(editor).getAll('preview_extra');
    extras.replaceChildren();
    for(let i=1;i<=6;i++){
      const name=editor.elements['service_en_'+i]?.value || editor.elements['service_ar_'+i]?.value;
      if(!name)continue;
      const label=document.createElement('label'),box=document.createElement('input');
      Object.assign(box,{type:'checkbox',name:'preview_extra',value:String(i),checked:selected.includes(String(i))});
      label.append(box,' '+name+'  ');extras.append(label);
    }
  }
  syncPreview();
  editor.addEventListener('input',e=>{if(e.target.name!=='preview_extra')syncPreview()});
  new ResizeObserver(()=>live.style.setProperty('--scale',Math.min(1,live.clientWidth/1360))).observe(live);
  const refresh=async()=>{
    if(live.hidden)return;
    active?.abort();
    active=new AbortController();
    const data=new FormData(editor);
    data.set('action','preview');
    try{
      const response=await fetch(editor.getAttribute('action'),{method:'POST',body:data,signal:active.signal});
      const html=await response.text();
      live.firstElementChild.textContent=response.ok?'':(document.documentElement.lang==='ar'?'تحقق من المدخلات':'Check the form fields');
      if(response.ok)frame.srcdoc=html;
    }catch(e){if(e.name!=='AbortError')live.firstElementChild.textContent=e.message}
  };
  editor.addEventListener('input',()=>{clearTimeout(timer);timer=setTimeout(refresh,450)});
  editor.querySelectorAll('[data-view]').forEach(button=>button.onclick=()=>{
    live.hidden=!live.hidden && live.dataset.mode===button.dataset.view;
    live.dataset.mode=button.dataset.view;
    refresh();
    if(!live.hidden)live.scrollIntoView({block:'nearest'});
  });
  editor.querySelector('#addOffer').onclick=e=>e.target.before(document.querySelector('#offerTemplate').content.cloneNode(true));
  editor.addEventListener('click',e=>{if(e.target.hasAttribute('data-remove')){e.target.closest('.fields').remove();refresh()}});
  for(const list of editor.querySelectorAll('[data-sort]')){
    let dragged;
    for(const node of list.children){
      node.ondragstart=e=>{dragged=node;e.dataTransfer.setData('text/plain','move')};
      node.ondragend=()=>dragged=null;
      node.ondragover=e=>e.preventDefault();
      node.ondrop=e=>{
        e.preventDefault();
        if(!dragged||node===dragged)return;
        if(e.clientY>node.getBoundingClientRect().top+node.offsetHeight/2)node.after(dragged);
        else node.before(dragged);
        refresh();
      };
      node.querySelectorAll('[data-move]').forEach(b=>b.onclick=()=>{
        if(b.dataset.move==='1')node.nextElementSibling?.after(node);
        else node.previousElementSibling?.before(node);
        b.focus();refresh();
      });
    }
  }
})();
