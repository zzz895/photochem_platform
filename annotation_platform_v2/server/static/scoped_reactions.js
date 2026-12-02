// UI only. Filtering never removes records from groupRows or the saved payload.
(()=>{
 const q=s=>document.querySelector(s),pane=q('#structurePane'),editor=q('.editor');
 if(!pane||!editor||typeof selectSourceMolecule!=='function')return;
 const anchor=v=>String(v||'').toLowerCase().replace(/[.\s]/g,'');
 const label=v=>String(v||'').trim().toLowerCase().replace(/\s+/g,'');
 const sameScope=g=>!!task&&g.page===task.page&&anchor(g.locator||g.title)===anchor(task.locator||task.label);
 const inside=(m,b)=>validSourceBox(m.bbox)&&validSourceBox(b)&&
  (m.bbox[0]+m.bbox[2])/2>=b[0]&&(m.bbox[0]+m.bbox[2])/2<=b[2]&&
  (m.bbox[1]+m.bbox[3])/2>=b[1]&&(m.bbox[1]+m.bbox[3])/2<=b[3];
 // Move the existing editor, preserving Ketcher and its component binding.
 editor.prepend(pane);
 q('#structureEditorTab').hidden=true;
 const oldShow=showStructurePane;
 showStructurePane=function(on){oldShow(on);q('#moleculeListPane').hidden=false;
  q('.molecules').classList.remove('expandedStructure');if(!on)pane.classList.remove('wb-wide');
  if(on)pane.scrollIntoView({block:'start',behavior:'smooth'});
 };
 q('#expandStructure').onclick=()=>pane.classList.toggle('wb-wide');
 const close=document.createElement('button');close.type='button';close.textContent='收起编辑器';
 close.onclick=()=>showStructurePane(false);pane.querySelector('.bar').append(close);
 const hint=document.createElement('small');hint.textContent='应用到当前分子后，请保存草稿；收起不会自动应用绘图。';pane.prepend(hint);
 const toolbar=document.createElement('div');toolbar.className='wb-reaction-filter';toolbar.hidden=true;
 const status=document.createElement('span'),clear=document.createElement('button');clear.type='button';clear.textContent='清除筛选';toolbar.append(status,clear);q('#reactionList').before(toolbar);
 let filter=null;
 function rowMatches(row,m,named){return (row.components||[]).some(c=>
   (m.id&&(c.molecule_id===m.id||(c.source_molecule_ids||[]).includes(m.id)))||
   (named&&label(m.label)&&label(c.label)===label(m.label)&&(!m.id||!c.molecule_id)));
 }
 function applyFilter(){
  if(filter&&(filter.taskId!==task?.id||filter.docId!==doc?.id))filter=null;
  toolbar.hidden=!filter;
  let count=0;
  q('#reactionList').querySelectorAll('[data-open-row]').forEach(b=>{
   const visible=!filter||rowMatches(groupRows[Number(b.dataset.openRow)]||{},filter.m,filter.named);
   b.closest('.reactionBlock').hidden=!visible;if(visible)count++;
  });
  if(filter)status.textContent=`${task.label||task.locator} · ${filter.m.label||'所选分子'} · ${count} 条关联反应${count?'':'（尚未关联，请核对编号或来源）'}`;
 }
 const oldList=drawReactionList;drawReactionList=function(...args){const r=oldList(...args);applyFilter();return r};
 clear.onclick=()=>{filter=null;drawReactionList()};
 function filterMolecule(m,scope=null){
  if(!task||!groupMode){toast('请先选择一个 Table / Scheme 图表任务');return}
  captureRow();
  const groups=(doc.source_groups||[]).filter(g=>g.page===m.page&&inside(m,g.bbox));
  const crop=task.data?._import?.crop;
  const named=scope?sameScope(scope):groups.some(sameScope)||
    (m.page===task.page&&inside(m,crop));
  filter={taskId:task.id,docId:doc.id,m:{id:m.id,label:m.label},named};
  document.dispatchEvent(new Event('wb-reaction-list'));
  showStructurePane(false);clearSourceLinks();applyFilter();toolbar.scrollIntoView({block:'nearest'});
 }
 // Exact source IDs work without a crop. Label-only matching requires a verified figure scope.
 const oldMolecule=selectSourceMolecule;
 selectSourceMolecule=function(id){oldMolecule(id);const m=doc?.molecules.find(x=>x.id===id);if(m)filterMolecule(m)};
 locateAnnotations=function(m){const g=sourceFilter?.group&&doc?.source_groups?.find(x=>x.id===sourceFilter.group);filterMolecule(m,g||null)};
 const oldGroup=selectSourceGroup;selectSourceGroup=function(id){oldGroup(id);const g=doc?.source_groups?.find(x=>x.id===id);
  if(g){filter=null;drawReactionList();toolbar.hidden=false;status.textContent=sameScope(g)?'此区域含多个分子，请从左侧候选选择具体编号以筛选反应。':'此区域不属于当前图表，请先切换对应 Table / Scheme。'}
 };
 const oldSelect=selectTask;selectTask=function(id){
  // Guard before the legacy selector mutates groupRows.
  if(task?.id!==id&&!mayLeave())return;
  const result=oldSelect(id);filter=null;showStructurePane(false);applyFilter();return result;
 };
 // A row selection highlights only exact source IDs, never guessed equal labels.
 const oldRender=renderRow;renderRow=function(...args){const r=oldRender(...args);
  const ids=new Set(components.map(c=>c.molecule_id).filter(Boolean));
  const m=doc?.molecules.find(x=>ids.has(x.id)&&x.page===task?.page);
  linkedMoleculeId=m?.id||null;drawSourceHotspots();highlightSourceCard();return r;
 };
 showStructurePane(false);drawReactionList();
})();
