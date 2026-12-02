// UniMiner-style workspace. Move existing nodes, retaining their state and handlers.
(()=>{
 const css=document.createElement('link');css.rel='stylesheet';css.href='static/paper_workbench.css?v=4';document.head.append(css);
 const q=s=>document.querySelector(s);
 const shell=q('.shell'),aside=q('.shell>aside'),source=q('.source'),molecules=q('.molecules'),editor=q('.editor');
 if(!shell||!aside||!source||!molecules||!editor)return;
 document.body.classList.add('paper-workbench');
 const home=document.createElement('a');home.textContent='← 文献任务';home.href=appBase;home.className='workbench-home';q('header').prepend(home);
 const badge=document.createElement('span');badge.className='workspace-version';badge.textContent='精标工作台 · v4';q('header').append(badge);
 const left=document.createElement('section');left.className='wb-left';
 const heading=document.createElement('div');heading.className='wb-heading';heading.textContent='01  提取结果与任务';left.append(heading);
 const taskSection=document.createElement('details');taskSection.open=true;taskSection.className='wb-task-section';
 const summary=document.createElement('summary');summary.textContent='图表任务 · 选择后定位原文';taskSection.append(summary,aside);left.append(taskSection,molecules);
 const middle=document.createElement('section');middle.className='wb-middle';
 const midhead=document.createElement('div');midhead.className='wb-heading';midhead.textContent='02  原文核对';middle.append(midhead,source);
 const right=document.createElement('section');right.className='wb-right';
 const rhead=document.createElement('div');rhead.className='wb-heading';rhead.textContent='03  反应标注 / 审核';right.append(rhead,editor);
 const divider=(label,side)=>{const d=document.createElement('div');d.className='wb-divider';d.role='separator';d.tabIndex=0;d.setAttribute('aria-label',label);d.setAttribute('aria-orientation','vertical');
 const adjust=x=>{const rect=shell.getBoundingClientRect(),size=side==='left'?x-rect.left:rect.right-x;const max=Math.max(240,rect.width*.42);shell.style.setProperty(side==='left'?'--left':'--right',Math.max(240,Math.min(max,size))+'px')};
 d.onpointerdown=e=>{e.preventDefault();d.setPointerCapture(e.pointerId);document.body.classList.add('wb-resizing')};
 d.onpointermove=e=>{if(d.hasPointerCapture(e.pointerId))adjust(e.clientX)};
 d.onpointerup=e=>{d.releasePointerCapture(e.pointerId);document.body.classList.remove('wb-resizing')};d.onlostpointercapture=()=>document.body.classList.remove('wb-resizing');
 d.onkeydown=e=>{if(!['ArrowLeft','ArrowRight'].includes(e.key))return;e.preventDefault();const r=d.getBoundingClientRect();adjust(r.left+(e.key==='ArrowLeft'?-24:24))};return d};
 shell.replaceChildren(left,divider('调整左栏宽度','left'),middle,divider('调整右栏宽度','right'),right);
 q('#collapse').hidden=true;
 const controls=q('.pageControls');
 if(controls){const zoom=document.createElement('select');zoom.setAttribute('aria-label','原文缩放');zoom.innerHTML='<option value="100">适应宽度</option><option value="125">125%</option><option value="150">150%</option><option value="200">200%</option>';zoom.onchange=()=>{const stage=q('#linkedSourceStage')||q('#pageImage');stage.style.width=zoom.value+'%'};controls.append(zoom)}
 // Keep the paper in the URL: the legacy editor removes query parameters on boot.
 if(portalPaper)history.replaceState(null,'',appBase+'workbench?paper='+encodeURIComponent(portalPaper));
 // Saved task ownership and drafts are read by the existing API; never re-claim or re-import.
 let attempts=0;
 const timer=setInterval(async()=>{
  if(++attempts>120){clearInterval(timer);return}
  if(q('#app').hidden){if(!q('#login').hidden&&attempts>15){clearInterval(timer);location.href=appBase}return}
  if(typeof docs==='undefined'||!docs.length)return;
  clearInterval(timer);
  if(portalPaper&&docs.some(d=>d.id===portalPaper)){
   try{task=null;q('#documents').value=portalPaper;await loadDoc(portalPaper);
    const first=tasks.find(t=>t.document_id===portalPaper&&t.status!=='approved')||tasks.find(t=>t.document_id===portalPaper);
    if(first)selectTask(first.id);
   }catch(e){toast(e.message)}
  }
 },250);
})();

(()=>{const s=document.createElement('script');s.src='static/reaction_detail.js?v=4';s.onload=()=>{const a=document.createElement('script');a.src='static/scoped_reactions.js?v=6';document.body.append(a)};document.body.append(s)})();
