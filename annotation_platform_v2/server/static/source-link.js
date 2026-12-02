// Coordinate-based source navigation; never writes structures or reaction data.
let linkedMoleculeId=null, linkedDocumentId=null, sourceFilter=null, sourceRenderEpoch=0;
const sourcePreviewCache=new Map();
const pageImage=$('#pageImage');
const sourceStage=document.createElement('div');sourceStage.id='linkedSourceStage';
pageImage.before(sourceStage);sourceStage.append(pageImage);
const hotspotLayer=document.createElement('div');hotspotLayer.id='moleculeHotspots';sourceStage.append(hotspotLayer);
$('.pageControls').insertAdjacentHTML('beforeend','<label><input id="showMoleculeHotspots" type="checkbox" checked> 分子定位</label><small id="hotspotStatus"></small>');
$('#moleculeListPane').insertAdjacentHTML('afterbegin','<div class="bar"><button type="button" id="sourceShowAll">显示全部分子</button><small id="sourceFilterStatus"></small></div>');
$('.editor').insertAdjacentHTML('afterbegin','<section id="sourceSelection" hidden><b id="sourceSelectionTitle"></b><div id="sourceLinks"></div></section>');
const sourceStyle=document.createElement('style');sourceStyle.textContent=`
#linkedSourceStage{position:relative;width:100%;line-height:0}#linkedSourceStage #pageImage{display:block;width:100%;height:auto;margin:0;padding:0;border:0;max-width:none}
#moleculeHotspots{position:absolute;inset:0;pointer-events:none}.moleculeHotspot{position:absolute;pointer-events:auto;background:rgba(65,120,220,.025);border:1px solid rgba(65,120,220,.35);padding:0;min-width:0;min-height:0;border-radius:3px;cursor:pointer}
.moleculeHotspot:hover,.moleculeHotspot.linkSelected{background:rgba(65,120,220,.15);border:2px solid #3976d3}.card.linkSelected{outline:3px solid #3976d3;outline-offset:-3px;background:#edf4ff}
#sourceSelection{padding:10px;border-bottom:1px solid #ccd8ea;background:#f5f8fd;line-height:1.5}#sourceLinks{max-height:150px;overflow:auto}#sourceLinks button{display:block;margin:5px 0;text-align:left}#hotspotStatus{line-height:1.4}.sourceLocate{margin:4px}
`;document.head.append(sourceStyle);
function validSourceBox(b){return Array.isArray(b)&&b.length===4&&b.every(v=>typeof v==='number'&&Number.isFinite(v))&&b[0]>=0&&b[1]>=0&&b[2]<=1&&b[3]<=1&&b[0]<b[2]&&b[1]<b[3]}
function displayedSource(){
 if(!doc)return null;
 const path=new URL(pageImage.src,location.href).pathname;
 if(path.endsWith(`/documents/${doc.id}/page/${viewPage}`))return {page:viewPage,box:[0,0,1,1]};
 const t=tasks.find(t=>t.document_id===doc.id&&path.endsWith(`/tasks/${t.id}/image`));
 if(!t)return null;
 const b=t.data?._import?.crop;
 return !b||validSourceBox(b)?{page:t.page,box:b||[0,0,1,1]}:null;
}
function drawSourceHotspots(){
 hotspotLayer.replaceChildren();
 if(!doc||!$('#showMoleculeHotspots').checked||cropping)return;
 const source=displayedSource();if(!source)return;
 const [x0,y0,x1,y1]=source.box;
 const groups=(doc.source_groups||[]).filter(g=>g.page===source.page&&validSourceBox(g.bbox));
 const molecules=doc.molecules.filter(m=>m.page===source.page&&validSourceBox(m.bbox));
 let count=0;
 for(const m of [...molecules,...groups.map(g=>({...g,group:true,label:g.title}))]){
  if(!m.group&&groups.some(g=>{const cx=(m.bbox[0]+m.bbox[2])/2,cy=(m.bbox[1]+m.bbox[3])/2;return cx>=g.bbox[0]&&cx<=g.bbox[2]&&cy>=g.bbox[1]&&cy<=g.bbox[3]}))continue;
  const b=m.bbox,l=Math.max(x0,b[0]),t=Math.max(y0,b[1]),r=Math.min(x1,b[2]),bottom=Math.min(y1,b[3]);
  if(l>=r||t>=bottom)continue;
  const button=document.createElement('button');button.type='button';button.className='moleculeHotspot'+(m.id===linkedMoleculeId?' linkSelected':'');
  button.title=`${m.label} · 筛选对应分子`;button.setAttribute('aria-label',button.title);
  Object.assign(button.style,{left:100*(l-x0)/(x1-x0)+'%',top:100*(t-y0)/(y1-y0)+'%',width:100*(r-l)/(x1-x0)+'%',height:100*(bottom-t)/(y1-y0)+'%'});
  button.onclick=()=>m.group?selectSourceGroup(m.id):selectSourceMolecule(m.id);hotspotLayer.append(button);count++;
 }
 $('#hotspotStatus').textContent=count?`${count} 个可点选区域`:'本区域没有可用分子坐标，可从下方列表选择';
}

const sourceLabel=value=>String(value||'').trim().toLowerCase().replace(/\s+/g,'').replace(/^cat\./,'cat');
const sourceAnchor=value=>String(value||'').trim().toLowerCase().replace(/[.\s]/g,'');
function currentSourceRows(t){return t.id===task?.id?(groupMode?groupRows:[{components}]):(t.data?.schema==='group-v4'?t.data.records||[]:[t.data||{}])}
function clearSourceLinks(){ $('#sourceSelection').hidden=true;$('#sourceLinks').replaceChildren() }
function sourceMatches(m){
 if(task)captureRow();
 const label=sourceLabel(m.label),matches=[];
 for(const t of tasks.filter(t=>t.document_id===doc.id)){
  currentSourceRows(t).forEach((row,index)=>(row.components||[]).forEach((c,ci)=>{
   const exact=m.id&&c.molecule_id===m.id;
   const named=label&&sourceLabel(c.label)===label;
   // Do not equate molecules solely because achiral SMILES happen to match.
   if(exact||named)matches.push({taskId:t.id,row:index,component:ci,label:`${t.label} / ${row.entry_label||'反应 '+(index+1)} · ${roles[c.role]||'分子'}${!exact&&c.smiles!==m.smiles?' · 结构版本不同，请核对':''}`});
  }));
 }
 return matches;
}
function locateAnnotations(m){
 const matches=sourceMatches(m),links=$('#sourceLinks');links.replaceChildren();
 $('#sourceSelection').hidden=false;$('#sourceSelectionTitle').textContent=`${m.label} · ${matches.length} 处关联（当前账号可访问条目）`;
 if(!matches.length){const note=document.createElement('small');note.textContent='暂无关联标注；请先预填写或在反应中加入该分子。';links.append(note)}
 for(const match of matches){
  const b=document.createElement('button');b.type='button';b.textContent=match.label;
  b.onclick=()=>{
   if(task?.id!==match.taskId){if(!mayLeave())return;selectTask(match.taskId)}else captureRow();
   if(groupMode){activeRow=match.row;renderRow()}
   const c=components[match.component];if(!c)return toast('反应内容已变化，请重新定位标注');
   openStructure(c);$('#components').querySelectorAll('.component')[match.component]?.scrollIntoView({block:'nearest'});
  };links.append(b);
 }
}
function highlightSourceCard(){
 $('#cards').querySelectorAll('.card').forEach(card=>card.classList.toggle('linkSelected',!!linkedMoleculeId&&card.querySelector('[data-molecule]')?.dataset.molecule===linkedMoleculeId));
}
function selectSourceGroup(id){
 const g=doc?.source_groups?.find(g=>g.id===id);if(!g)return;
 if(task)captureRow();linkedDocumentId=doc.id;linkedMoleculeId=null;sourceFilter={group:id};
 clearSourceLinks();showStructurePane(false);drawMolecules();drawSourceHotspots();
}
function selectSourceMolecule(id){
 const m=doc?.molecules.find(m=>m.id===id);if(!m)return;
 const g=validSourceBox(m.bbox)&&(doc.source_groups||[]).find(g=>g.page===m.page&&
  (m.bbox[0]+m.bbox[2])/2>=g.bbox[0]&&(m.bbox[0]+m.bbox[2])/2<=g.bbox[2]&&
  (m.bbox[1]+m.bbox[3])/2>=g.bbox[1]&&(m.bbox[1]+m.bbox[3])/2<=g.bbox[3]);
 if(g)return selectSourceGroup(g.id);
 // Unresolved generic structures must not masquerade as the nearest derivative.
 const generic=/\[(?:R\d*|\*)\]|\bR[¹²³]?\b/.test(m.smiles||'');
 linkedDocumentId=doc.id;linkedMoleculeId=id;sourceFilter=generic?null:{id};
 clearSourceLinks();showStructurePane(false);$('#molPage').value='all';drawMolecules();drawSourceHotspots();
 if(generic)$('#sourceFilterStatus').textContent='此骨架尚未配置成员对应，保留全部分子';
}
function groupMembers(g){
 const matches=[];
 for(const label of g.members){
  const found=[];
  for(const t of tasks.filter(t=>t.document_id===doc.id&&t.page===g.page&&sourceAnchor(t.locator)===sourceAnchor(g.locator))){
   for(const row of currentSourceRows(t))for(const c of row.components||[])if(sourceLabel(c.label)===sourceLabel(label))found.push(c);
  }
  // Prefer saved/current annotation structures over the raw extraction catalogue.
  if(!found.length)found.push(...doc.molecules.filter(m=>sourceLabel(m.label)===sourceLabel(label)&&!m.bbox));
  const seen=new Set();
  for(const c of found){const key=c.smiles||'';if(seen.has(key))continue;seen.add(key);matches.push({...c,id:null,label,has_crop:false})}
  if(!found.length)matches.push({label,smiles:'',id:null,missing:true});
 }
 return matches;
}
async function fillCandidateImage(m,img,epoch){
 if(!m.smiles){img.alt='未提供结构，待核对补充';return}
 try{
  let result=sourcePreviewCache.get(m.smiles);
  if(!result){result=await api('/structures/preview','POST',{smiles:m.smiles});sourcePreviewCache.set(m.smiles,result)}
  if(epoch!==sourceRenderEpoch||!img.isConnected)return;
  img.src=result.image;
 }catch(e){if(epoch===sourceRenderEpoch)img.alt='结构暂不可绘制，请核对 SMILES'}
}
function drawGroupCards(g,epoch){
 $('#cards').replaceChildren();
 for(const m of groupMembers(g)){
  const card=document.createElement('div');card.className='card';
  const img=document.createElement('img');img.alt='载入结构…';img.style.minHeight='90px';card.append(img);
  const title=document.createElement('b');title.textContent=m.label;card.append(title);
  const note=document.createElement('small');note.textContent=m.missing?'尚无已填结构': '展开候选 · 以标注记录为准';card.append(note);
  const preview=document.createElement('button');preview.type='button';preview.textContent='显示结构';preview.onclick=()=>openStructure({...m},true);card.append(preview);
  const locate=document.createElement('button');locate.type='button';locate.textContent='定位标注';locate.onclick=()=>locateAnnotations(m);card.append(locate);
  const actions=document.createElement('div');actions.className='moleculeActions';
  for(const [role,label] of Object.entries(roles)){
   const add=document.createElement('button');add.type='button';add.textContent='加入'+label;add.disabled=!editable()||(groupMode&&activeRow<0);
   add.onclick=()=>{if(!editable()||(groupMode&&activeRow<0))return;components.push({molecule_id:'',role,label:m.label,smiles:m.smiles||'',amount:'',ratio:''});drawComponents()};actions.append(add);
  }
  card.append(actions);$('#cards').append(card);fillCandidateImage(m,img,epoch);
 }
}
const sourceDrawMolecules=drawMolecules;
drawMolecules=function(){
 if(doc?.id!==linkedDocumentId){linkedMoleculeId=null;sourceFilter=null;linkedDocumentId=doc?.id;clearSourceLinks()}
 const epoch=++sourceRenderEpoch;
 const g=sourceFilter?.group&&doc?.source_groups?.find(g=>g.id===sourceFilter.group);
 $('#sourceFilterStatus').textContent=g?`${g.title} · ${g.members.length} 个编号`:sourceFilter?.id?'单一分子':'';
 if(g){drawGroupCards(g,epoch);return}
 sourceDrawMolecules();
 $('#cards').querySelectorAll('.card').forEach(card=>{
  const id=card.querySelector('[data-molecule]')?.dataset.molecule;if(!id)return;
  if(sourceFilter?.id&&sourceFilter.id!==id){card.remove();return}
  const m=doc.molecules.find(m=>m.id===id);if(!m)return;
  const b=document.createElement('button');b.type='button';b.className='sourceLocate';b.textContent='定位标注';b.onclick=()=>locateAnnotations(m);card.append(b);
 });highlightSourceCard();
};
$('#sourceShowAll').onclick=()=>{sourceFilter=null;linkedMoleculeId=null;clearSourceLinks();$('#molPage').value='all';showStructurePane(false);drawMolecules();drawSourceHotspots()};
$('#molPage').onchange=()=>{sourceFilter=null;linkedMoleculeId=null;clearSourceLinks();drawMolecules()};
$('#showMoleculeHotspots').onchange=drawSourceHotspots;
pageImage.addEventListener('load',drawSourceHotspots);
new MutationObserver(changes=>{hotspotLayer.replaceChildren();if(!changes.some(c=>c.attributeName==='src'))drawSourceHotspots()}).observe(pageImage,{attributes:true,attributeFilter:['src','class']});
if(doc)drawMolecules();
