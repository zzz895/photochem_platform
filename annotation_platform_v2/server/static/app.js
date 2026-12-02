const $=s=>document.querySelector(s);let me,docs=[],tasks=[],doc=null,task=null,components=[];const statuses={available:'待认领',draft:'草稿',submitted:'待审核',rejected:'已退回',approved:'已通过'};
const fields={reaction_type:'反应类型',solvent:'溶剂及用量',base:'碱及用量',additives:'添加剂及用量',wavelength:'波长（nm，保留范围）',light:'光源 / 功率 / 距离',temperature:'温度（注明单位）',time:'时间（注明单位）',ratio:'投料比例',scale:'反应规模（注明单位）',atmosphere:'气氛',outcome:'结果报告状态',yield:'产率（%，精确数值）',yield_type:'产率测量类型',ee:'ee（%，保留原文符号）',er:'er',dr:'dr',regioselectivity:'区域选择性',byproducts:'副产物及比例 / 测量类型',notes:'备注 / 原文限定值'};
const roles={reactant:'底物',product:'产物',catalyst:'催化剂',ligand:'配体',reagent:'其他试剂',byproduct:'副产物'};
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function toast(s){$('#toast').textContent=s;$('#toast').hidden=false;setTimeout(()=>$('#toast').hidden=true,5000)}
async function api(path,method='GET',body){const headers={};if(me)headers['X-CSRF-Token']=me.csrf;if(body&&!(body instanceof FormData))headers['Content-Type']='application/json';const r=await fetch('api'+path,{method,headers,body:body instanceof FormData?body:body?JSON.stringify(body):undefined});const raw=await r.text();let data;try{data=JSON.parse(raw)}catch{throw Error('接口未返回 JSON（HTTP '+r.status+'），请检查代理路径或服务日志。')}if(!r.ok){const err=Error(data.error||'请求失败');err.status=r.status;throw err}return data}
function run(fn){return async e=>{try{await fn(e)}catch(err){toast(err.message)}}}
$('#loginform [name=role]').onchange=e=>{
 const admin=e.target.value==='admin';
 $('#passwordlabel').hidden=!admin;$('#invitefield').hidden=admin;$('#loginhint').hidden=admin;
 const password=$('#loginform [name=password]'),invite=$('#loginform [name=invite]');
 password.disabled=!admin;password.required=admin;invite.disabled=admin;invite.required=!admin;
};
$('#loginform').onsubmit=async e=>{
 e.preventDefault();const b=$('#loginButton');b.disabled=true;b.textContent='登录中…';$('#loginStatus').textContent='正在验证身份…';
 try{me=await api('/login','POST',{...Object.fromEntries(new FormData(e.target)),remember:e.target.elements.remember.checked});await start();$('#loginStatus').textContent=''}
 catch(err){$('#loginStatus').textContent=err.message;toast(err.message)}
 finally{b.disabled=false;b.textContent='登录'}
};
$('#switch').onclick=run(async()=>{if(!confirm('请先保存草稿，确定退出？'))return;await api('/logout','POST');location.reload()});
async function start(){ await refresh();$('#login').hidden=true;$('#app').hidden=false;$('#identity').textContent=me.name+' · '+(me.role==='admin'?'管理员':'标注人员');$('#adminActions').hidden=me.role!=='admin';$('#adminExports').hidden=me.role!=='admin' }
async function refresh(){docs=await api('/documents');tasks=await api('/tasks');const old=$('#documents').value;$('#documents').innerHTML=docs.map(d=>`<option value="${d.id}">${esc(d.title)}</option>`).join('');if(docs.some(d=>d.id===old))$('#documents').value=old;if($('#documents').value){await loadDoc($('#documents').value)}else drawTasks()}
async function loadDoc(id){doc=await api('/documents/'+id);$('#title').textContent=doc.title;$('#markdown').innerHTML=doc.html;$('#pdf').src='api/documents/'+id+'/pdf';$('#molPage').innerHTML='<option value="all">全部页码</option>'+Array.from({length:doc.pages},(_,i)=>`<option value="${i+1}">第 ${i+1} 页</option>`).join('');drawMolecules();drawTasks();if(task&&task.document_id===id){task=tasks.find(t=>t.id===task.id);if(task)selectTask(task.id)}else{task=null;$('#formWrap').hidden=true;$('#empty').hidden=false}}
$('#documents').onchange=run(e=>loadDoc(e.target.value));$('#filter').onchange=()=>drawTasks();
function drawTasks(){$('#tasks').innerHTML=tasks.filter(t=>t.document_id===$('#documents').value&&($('#filter').value==='all'||t.status===$('#filter').value)).map(t=>`<div class="task ${task?.id===t.id?'active':''}" data-id="${t.id}"><b>${esc(t.label)}</b><small>${statuses[t.status]} · p.${t.page}${t.owner?' · '+esc(t.owner):''}</small></div>`).join('')||'<p class="muted">暂无任务</p>';$('#tasks').querySelectorAll('.task').forEach(el=>el.onclick=()=>{if(task&&task.id!==el.dataset.id&&editable()&&!confirm('请先保存草稿。是否切换任务？'))return;selectTask(el.dataset.id)})}
$('#mdTab').onclick=()=>{$('#markdown').hidden=false;$('#pdf').hidden=true};$('#pdfTab').onclick=()=>{$('#markdown').hidden=true;$('#pdf').hidden=false};$('#collapse').onclick=()=>{$('#sourceBody').hidden=!$('#sourceBody').hidden;$('#collapse').textContent=$('#sourceBody').hidden?'展开':'折叠'};
$('#molPage').onchange=drawMolecules;$('#crop').onchange=drawMolecules;
function drawMolecules(){if(!doc)return;$('#cards').innerHTML=[...doc.molecules].sort(compareMoleculeLabel).filter(m=>$('#molPage').value==='all'||m.page==null||String(m.page)===$('#molPage').value).map(m=>`<div class="card" data-id="${m.id}"><img loading="lazy" src="api/molecules/${m.id}/image${$('#crop').checked?'?source=1':''}" alt="结构不可用，请核对原文"><b>${esc(m.label)}</b><small>p.${m.page??'?'} · 点击添加</small></div>`).join('');$('#cards').querySelectorAll('.card').forEach(c=>c.onclick=()=>{if(!editable())return toast('请先认领任务');const m=doc.molecules.find(m=>m.id===c.dataset.id);components.push({molecule_id:m.id,role:$('#role').value,label:m.label,smiles:m.smiles,amount:'',ratio:''});drawComponents()})}
function editable(){return me.role==='annotator'&&task?.mine&&['draft','rejected'].includes(task.status)}
function selectTask(id){task=tasks.find(t=>t.id===id);components=structuredClone(task.data.components||[]);$('#empty').hidden=true;$('#formWrap').hidden=false;$('#entryTitle').textContent=task.label;$('#status').textContent=statuses[task.status];$('#provenance').textContent=`${task.locator} · PDF 第 ${task.page} 页`;$('#feedback').textContent=task.feedback?'审核意见：'+task.feedback:'';$('#claim').hidden=!(me.role==='annotator'&&task.status==='available');$('#fields').disabled=!editable();$('#editActions').hidden=!editable();$('#reviewActions').hidden=!(me.role==='admin'&&task.status==='submitted');$('#audit').hidden=me.role!=='admin';$('#history').hidden=true;$('#reviewNote').value='';$('#formFields').innerHTML=Object.entries(fields).map(([k,label])=>{let input;if(k==='outcome')input='<select data-field="outcome">'+Object.entries({'':'请选择',measured:'定量产率',zero:'明确零产率',trace:'痕量 trace',less_than:'低于阈值（原值填备注）',not_detected:'未检出',not_reported:'未报告'}).map(([v,l])=>`<option value="${v}">${l}</option>`).join('')+'</select>';else if(k==='yield_type')input='<select data-field="yield_type">'+['','分离产率','NMR产率','GC产率','HPLC产率','LC-MS估算','转化率（不能视为产率）','其他 / 见备注','未报告'].map(v=>`<option>${v}</option>`).join('')+'</select>';else input=['notes','byproducts'].includes(k)?`<textarea data-field="${k}"></textarea>`:`<input data-field="${k}">`;return `<label>${label}${input}</label>`}).join('');Object.keys(fields).forEach(k=>$(`[data-field=${k}]`).value=task.data[k]||'');$('#evidence').innerHTML=doc.chunks.map(c=>`<option value="${c.id}" ${task.chunk_ids.includes(c.id)?'selected':''}>${esc(c.label)}</option>`).join('');drawComponents();drawTasks()}
function drawComponents(){$('#components').innerHTML=components.map((c,i)=>`<div class="component"><div class="row"><select data-c="${i}" data-k="role">${Object.entries(roles).map(([v,l])=>`<option value="${v}" ${c.role===v?'selected':''}>${l}</option>`).join('')}</select><input aria-label="编号" data-c="${i}" data-k="label" value="${esc(c.label)}"><button type="button" data-remove="${i}">移除</button></div><input aria-label="SMILES" placeholder="SMILES（保留立体化学）" data-c="${i}" data-k="smiles" value="${esc(c.smiles)}"><div class="row"><input placeholder="用量 + 单位" data-c="${i}" data-k="amount" value="${esc(c.amount)}"><input placeholder="比例 / 当量" data-c="${i}" data-k="ratio" value="${esc(c.ratio)}"></div></div>`).join('');$('#components').querySelectorAll('[data-c]').forEach(el=>el.oninput=()=>components[+el.dataset.c][el.dataset.k]=el.value);$('#components').querySelectorAll('[data-remove]').forEach(el=>el.onclick=()=>{components.splice(+el.dataset.remove,1);drawComponents()})}
$('#manual').onclick=()=>{components.push({molecule_id:'',role:$('#role').value,label:'',smiles:'',amount:'',ratio:''});drawComponents()};
async function replaceTask(t){const previous=tasks.find(x=>x.id===t.id);if(!t.source_order&&previous?.source_order)t.source_order=previous.source_order;tasks=tasks.map(x=>x.id===t.id?t:x);selectTask(t.id)}
$('#claim').onclick=run(async()=>replaceTask(await api('/tasks/'+task.id+'/claim','POST',{})));
async function save(submit){let data={components};Object.keys(fields).forEach(k=>data[k]=$(`[data-field=${k}]`).value);await replaceTask(await api('/tasks/'+task.id+'/save','POST',{revision:task.revision,data,submit,chunk_ids:Array.from($('#evidence').selectedOptions,o=>o.value)}));toast(submit?'已提交审核':'草稿已保存')}
$('#save').onclick=run(()=>save(false));$('#submit').onclick=run(()=>save(true));
for(const [id,action] of [['approve','approve'],['reject','reject']])$('#'+id).onclick=run(async()=>{
 const feedback=$('#reviewNote').value;
 if(action==='reject'&&!feedback.trim())return toast('请填写退回原因');
 const buttons=[$('#approve'),$('#reject'),$('#save')];buttons.forEach(b=>b.disabled=true);
 try{
  if(editable()&&cleanForm!==formSnapshot())await save(false);
  await replaceTask(await api('/tasks/'+task.id+'/review','POST',{revision:task.revision,action,feedback}));toast('审核已保存');
 }catch(err){$('#reviewNote').value=feedback;throw err}
 finally{buttons.forEach(b=>b.disabled=false)}
});
$('#audit').onclick=run(async()=>{$('#history').textContent=JSON.stringify(await api('/tasks/'+task.id+'/audit'),null,2);$('#history').hidden=false});
$('#uploadOpen').onclick=()=>$('#uploadDialog').showModal();$('#taskOpen').onclick=()=>{if(!doc)return toast('请先上传文献');$('#taskDialog').showModal()};document.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>$('#'+b.dataset.close).close());
$('#uploadForm').onsubmit=run(async e=>{e.preventDefault();const b=e.target.querySelector('button.primary');b.disabled=true;b.textContent='导入中…';try{const result=await api('/documents','POST',new FormData(e.target));$('#uploadDialog').close();await refresh();$('#documents').value=result.id;await loadDoc(result.id);toast(`已导入 ${result.pages} 页、${result.molecules} 个分子，请拆分任务`)}finally{b.disabled=false;b.textContent='上传并导入'}});
$('#taskForm').onsubmit=run(async e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.target));data.page=+data.page;data.document_id=doc.id;const t=await api('/tasks','POST',data);tasks.push(t);$('#taskDialog').close();selectTask(t.id);e.target.reset();toast('已创建待发布任务，可先预填写')});
api('/me').then(async u=>{me=u;await start()}).catch(err=>{if(err.status!==401)$('#loginStatus').textContent=err.message});

$('#evidence').onchange=()=>{const id=$('#evidence').value;if(id){$('#markdown').hidden=false;$('#pdf').hidden=true;$('#sourceBody').hidden=false;document.getElementById('chunk-'+id)?.scrollIntoView({block:'start',behavior:'smooth'})}};

$('#loginButton').disabled=false;$('#loginButton').textContent='登录';$('#loginStatus').textContent='';
$('#loginform [name=role]').dispatchEvent(new Event('change'));

// v2: PDF-first annotation, explicit molecule actions, reviewed import candidates.
statuses.candidate='待管理员核对';
$('#filter').insertAdjacentHTML('beforeend','<option value="candidate">待管理员核对</option>');
$('#taskOpen').textContent='＋ 补充条目';
$('#adminActions').insertAdjacentHTML('beforeend','<button id="autoSplit">自动识别任务</button><button id="deleteDocument" class="danger">删除当前文献</button>');
$('#mdTab').hidden=true;
$('#markdown').hidden=true;
$('#sourceBody').insertAdjacentHTML('afterbegin','<div id="pageView"><div class="pageControls"><button id="prevPage">上一页</button><span id="pageLabel"></span><button id="nextPage">下一页</button><span>可拖动上栏底边放大</span></div><img id="pageImage" alt="PDF 原文页"><p id="pageError" hidden>原文加载失败，请切换 PDF 查看。</p></div>');
$('#pdfTab').textContent='切换 PDF / 原文页';
$('#pdfTab').onclick=()=>{const show=$('#pdf').hidden;$('#pdf').hidden=!show;$('#pageView').hidden=show};
$('#role').hidden=true;
$('#formWrap').insertAdjacentHTML('afterbegin','<div id="prefillInfo" hidden><details><summary>预填来源与本行条件</summary><pre id="prefillSource"></pre></details><label><input id="prefillReviewed" type="checkbox"> 已核对原文、预填值及本行条件差异</label></div>');
$('#reviewActions').insertAdjacentHTML('afterend','<div id="candidateActions" hidden><button id="publishTask" class="primary">发布供认领</button></div><button id="deleteTask" class="danger" hidden>删除此条目</button>');
let viewPage=1;
function showPage(page){
 if(!doc)return;
 viewPage=Math.max(1,Math.min(doc.pages,page));
 $('#pageImage').src=`api/documents/${doc.id}/page/${viewPage}`;
 $('#pageLabel').textContent=`PDF 第 ${viewPage} / ${doc.pages} 页`;
 $('#pageView').hidden=false;$('#pdf').hidden=true;$('#markdown').hidden=true;
 $('#pdf').src=`api/documents/${doc.id}/pdf#page=${viewPage}`;
 $('#pageError').hidden=true;
}
$('#pageImage').onerror=()=>$('#pageError').hidden=false;
$('#prevPage').onclick=()=>showPage(viewPage-1);
$('#nextPage').onclick=()=>showPage(viewPage+1);
const originalLoadDoc=loadDoc;
loadDoc=async function(id){await originalLoadDoc(id);showPage(task?.page||1);if(task)$('#pageImage').src=`api/tasks/${task.id}/image`};
editable=function(){return !!task&&((me.role==='admin'&&['candidate','submitted'].includes(task.status))||(me.role==='annotator'&&task.mine&&['draft','rejected'].includes(task.status)))};
drawMolecules=function(){
 if(!doc)return;
 $('#cards').innerHTML=[...doc.molecules].sort(compareMoleculeLabel).filter(m=>$('#molPage').value==='all'||m.page==null||String(m.page)===$('#molPage').value).map(m=>`<div class="card"><img loading="lazy" src="api/molecules/${m.id}/image${$('#crop').checked&&m.has_crop?'?source=1':''}" alt="结构不可用，请核对原文"><b>${esc(m.label)}</b><small>PDF p.${m.page??'未知'}${$('#crop').checked&&!m.has_crop?' · 无截图，显示结构':''}</small><div class="moleculeActions">${Object.entries(roles).map(([role,label])=>`<button data-molecule="${m.id}" data-role="${role}" ${editable()?'':'disabled'}>加入${label}</button>`).join('')}</div></div>`).join('');
 $('#cards').querySelectorAll('[data-molecule]').forEach(button=>button.onclick=()=>{
  if(!editable())return;
  const m=doc.molecules.find(x=>x.id===button.dataset.molecule);
  if(components.some(c=>c.molecule_id===m.id&&c.role===button.dataset.role))return toast('该角色中已添加此分子');
  components.push({molecule_id:m.id,role:button.dataset.role,label:m.label,smiles:m.smiles,amount:'',ratio:''});drawComponents();
 });
};
const originalDrawComponents=drawComponents;
drawComponents=function(){
 originalDrawComponents();
 $('#components').querySelectorAll('.component').forEach((el,i)=>{
  const c=components[i];
  const source=doc?.molecules.find(m=>m.id===c.molecule_id);
  const original=source?.smiles??c.smiles_original??'';
  el.insertAdjacentHTML('afterbegin','<img class="selectedStructure" hidden alt="当前填写的 SMILES 结构"><p class="structureMessage muted"></p>');
  el.insertAdjacentHTML('beforeend',`<div class="structureControls"><label class="currentSmiles">当前 SMILES</label><button type="button" class="previewStructure">更新结构预览</button></div><details class="structureEditor"><summary>若修改 SMILES，请填写原因</summary><div class="structureEditorBody"><label>修改原因<textarea class="correctionNote" placeholder="说明修正内容和依据，例如 SI 第 31 页的 4d；首次手动录入可留空">${esc(c.correction_note||'')}</textarea></label></div></details><details class="originalStructure"><summary>查看原始提取 SMILES</summary><code>${esc(original||'手动新增，无原始提取结构')}</code></details>`);
  const img=el.querySelector('.selectedStructure'),message=el.querySelector('.structureMessage');
  const input=el.querySelector('[data-k="smiles"]');
  el.querySelector('.currentSmiles').appendChild(input);
  const preview=async()=>{
   const value=c.smiles||'';
   img.hidden=true;img.removeAttribute('src');
   if(!value.trim()){message.textContent='未填结构：可先填写名称和用量，SMILES 留待核对。';return}
   message.textContent='正在生成当前结构…';
   try{
    const result=await api('/structures/preview','POST',{smiles:value});
    if(!el.isConnected||c.smiles!==value)return;
    img.src=result.image;img.hidden=false;
    message.textContent=`当前结构 · 总形式电荷 ${result.charge}。请对照原文核对。`;
   }catch(err){if(el.isConnected&&c.smiles===value)message.textContent=err.message}
  };
  input.oninput=()=>{c.smiles=input.value;img.hidden=true;img.removeAttribute('src');message.textContent='SMILES 已修改，请更新结构预览。'};
  input.onchange=preview;
  el.querySelector('.previewStructure').onclick=preview;
  el.querySelector('.correctionNote').oninput=e=>c.correction_note=e.target.value;
  preview();
 });
};
const originalSelectTask=selectTask;
selectTask=function(id){
 originalSelectTask(id);
 const info=task.data._import;
 $('#prefillInfo').hidden=!info;
 $('#prefillSource').textContent=info?`${info.row_text||'请核对 PDF 原文。'}\n\n预填字段：${(info.prefilled||[]).map(k=>fields[k]||k).join('、')||'无'}；其余字段请按原文补充。`:'';
 $('#prefillReviewed').checked=!!info?.reviewed;
 $('#prefillReviewed').disabled=!editable();
 $('#candidateActions').hidden=!(me.role==='admin'&&task.status==='candidate');
 $('#publishTask').disabled=!!info?.group_only;
 $('#deleteTask').hidden=me.role!=='admin';
 $('#submit').hidden=me.role==='admin';
 $('#save').textContent=me.role==='admin'&&task.status==='submitted'?'保存审核修改':'保存草稿';
 Object.keys(fields).forEach(k=>{
  const input=$(`[data-field=${k}]`);
  if(info?.prefilled?.includes(k)){input.classList.add('prefilled');input.title='自动预填，提交前请核对原文'}
 });
 $('#molPage').value=String(task.page);drawMolecules();showPage(task.page);
};
save=async function(submit){
 let data={components};Object.keys(fields).forEach(k=>data[k]=$(`[data-field=${k}]`).value);
 await replaceTask(await api('/tasks/'+task.id+'/save','POST',{revision:task.revision,data,submit,prefill_reviewed:$('#prefillReviewed').checked,chunk_ids:Array.from($('#evidence').selectedOptions,o=>o.value)}));
 toast(submit?'已提交审核':'已保存');
};
$('#manual').onclick=()=>{if(!editable())return;components.push({molecule_id:'',role:'reactant',label:'',smiles:'',amount:'',ratio:''});drawComponents()};
$('#evidence').onchange=()=>{if(task)showPage(task.page)};
$('#autoSplit').onclick=run(async()=>{
 if(!doc)return toast('请先上传文献');
 const b=$('#autoSplit');b.disabled=true;
 try{const result=await api(`/documents/${doc.id}/split`,'POST',{});await refresh();toast(`新增 ${result.tasks} 个待核对条目；已有同名条目保留`)}finally{b.disabled=false}
});
$('#deleteDocument').onclick=run(async()=>{
 if(!doc)return;
 const title=prompt(`删除文献将同时删除其标注、分子、关联计算和上传文件，无法在网页恢复。审计记录保留。\n请输入完整标题确认：\n${doc.title}`);
 if(title===null)return;
 const result=await api(`/documents/${doc.id}`,'DELETE',{title});
 task=null;doc=null;await refresh();
 if(!docs.length){$('#title').textContent='请选择或上传文献';$('#cards').innerHTML='';$('#formWrap').hidden=true;$('#empty').hidden=false;$('#pageImage').removeAttribute('src');$('#pdf').src='about:blank'}
 toast(result.warning||'文献及关联数据已删除');
});
$('#deleteTask').onclick=run(async()=>{
 if(!task||!confirm(`删除“${task.label}”及其关联计算？该操作无法在网页恢复。`))return;
 await api(`/tasks/${task.id}`,'DELETE',{revision:task.revision});task=null;await refresh();toast('条目已删除');
});
$('#publishTask').onclick=run(async()=>{
 await save(false);
 await replaceTask(await api(`/tasks/${task.id}/publish`,'POST',{revision:task.revision}));
 toast('已发布，标注人员可认领');
});
$('#uploadForm .muted').textContent='上传后自动识别表格条目；管理员核对后发布。图片内的条件、产物范围仍需核对或补充。';
$('#uploadForm').onsubmit=run(async e=>{
 e.preventDefault();const b=e.target.querySelector('button.primary');b.disabled=true;b.textContent='导入中…';
 try{const result=await api('/documents','POST',new FormData(e.target));$('#uploadDialog').close();task=null;await refresh();$('#documents').value=result.id;await loadDoc(result.id);toast(`已导入 ${result.pages} 页、${result.molecules} 个分子、${result.tasks} 个待核对条目`)}
 finally{b.disabled=false;b.textContent='上传并导入'}
});
$('#pageView .pageControls').insertAdjacentHTML('beforeend','<button id="taskCrop">条目截图</button><button id="markCrop" hidden>框选本组原文</button>');
let cropping=false,cropStart=null;
const selectionBox=document.createElement('div');
selectionBox.style.cssText='position:fixed;pointer-events:none;border:2px solid #245d86;background:#245d8622;z-index:90;display:none';
document.body.appendChild(selectionBox);
let cropScreenStart=null;
const withPageSelect=selectTask;
selectTask=function(id){withPageSelect(id);$('#markCrop').hidden=me.role!=='admin';$('#pageImage').src=`api/tasks/${task.id}/image`;};
$('#taskCrop').onclick=()=>{if(task){$('#pageImage').src=`api/tasks/${task.id}/image`;$('#pageView').hidden=false;$('#pdf').hidden=true}};
$('#markCrop').onclick=()=>{
 if(!task)return;
 showPage(task.page);cropping=true;$('#pageImage').classList.add('cropping');toast('拖动框选反应式、表格和脚注；选区将用于同组任务。');
};
function imagePoint(e){const r=$('#pageImage').getBoundingClientRect();return [Math.max(0,Math.min(1,(e.clientX-r.left)/r.width)),Math.max(0,Math.min(1,(e.clientY-r.top)/r.height))]}
$('#pageImage').ondragstart=e=>e.preventDefault();
$('#pageImage').onpointerdown=e=>{if(!cropping)return;cropStart=imagePoint(e);cropScreenStart=[e.clientX,e.clientY];$('#pageImage').setPointerCapture(e.pointerId);e.preventDefault()};
$('#pageImage').onpointermove=e=>{
 if(!cropping||!cropScreenStart)return;
 Object.assign(selectionBox.style,{display:'block',left:Math.min(cropScreenStart[0],e.clientX)+'px',top:Math.min(cropScreenStart[1],e.clientY)+'px',width:Math.abs(cropScreenStart[0]-e.clientX)+'px',height:Math.abs(cropScreenStart[1]-e.clientY)+'px'});
};
$('#pageImage').onpointercancel=()=>{cropping=false;cropStart=null;cropScreenStart=null;selectionBox.style.display='none';$('#pageImage').classList.remove('cropping')};
$('#pageImage').onpointerup=run(async e=>{
 if(!cropping||!cropStart)return;
 const end=imagePoint(e),box=[Math.min(cropStart[0],end[0]),Math.min(cropStart[1],end[1]),Math.max(cropStart[0],end[0]),Math.max(cropStart[1],end[1])];
 cropping=false;cropStart=null;cropScreenStart=null;selectionBox.style.display='none';$('#pageImage').classList.remove('cropping');
 if(!confirm('将选区作为本组原文截图？请确保包含反应式和脚注。'))return;
 await api(`/tasks/${task.id}/crop`,'POST',{revision:task.revision,box});await refresh();toast('本组截图已更新');
});
$('#molPage').onchange=drawMolecules;
$('#crop').onchange=drawMolecules;
$('#taskOpen').onclick=()=>{
 if(!doc)return toast('请先上传文献');
 if(task){$('#taskForm [name=locator]').value=task.locator;$('#taskForm [name=page]').value=task.page}
 $('#taskDialog').showModal();
};
const workflowStyle=document.createElement('link');
workflowStyle.rel='stylesheet';workflowStyle.href='static/workflow.css?v=2';
document.head.appendChild(workflowStyle);

// v3: select multiple tasks, assign to registered annotators, warn only on edits.
let cleanForm='', chosenTasks=new Set();
function formSnapshot(){
 if(!task||!editable())return '';
 return JSON.stringify({components,fields:Object.fromEntries(Object.keys(fields).map(k=>[k,$(`[data-field=${k}]`)?.value])),
  evidence:Array.from($('#evidence').selectedOptions,o=>o.value),reviewed:$('#prefillReviewed').checked});
}
function mayLeave(){return !task||!editable()||cleanForm===formSnapshot()||confirm('当前条目有未保存的修改。确定放弃修改并切换？')}
const selectBeforeV3=selectTask;
selectTask=function(id){selectBeforeV3(id);cleanForm=formSnapshot();$('#sourceExtract').hidden=true};
$('#documents').onchange=run(async e=>{
 if(!mayLeave()){e.target.value=doc.id;return}
 chosenTasks.clear();task=null;await loadDoc(e.target.value);
});
$('#switch').onclick=run(async()=>{if(!mayLeave())return;await api('/logout','POST');location.reload()});
window.addEventListener('beforeunload',e=>{if(task&&editable()&&cleanForm!==formSnapshot()){e.preventDefault();e.returnValue=''}});
$('#filter').insertAdjacentHTML('afterend',`<div id="batchTools" hidden>
 <label><input type="checkbox" id="selectAllTasks"> 全选当前列表</label>
 <select id="assignee"><option value="">发布供认领</option></select>
 <button id="batchPublish">发布 / 分配勾选项</button>
 <button id="batchApprove">审核通过勾选项</button><small id="batchCount"></small></div>`);
const startBeforeV3=start;
start=async function(){
 await startBeforeV3();$('#batchTools').hidden=me.role!=='admin';
 if(me.role==='admin'){
  const users=await api('/annotators');
  $('#assignee').innerHTML='<option value="">发布供认领</option>'+users.map(u=>`<option value="${u.id}">分配给 ${esc(u.name)}</option>`).join('');
 }
};
function moleculeLabelKey(label){
 const s=String(label||'').trim().toLowerCase().replace(/\s+/g,'');
 const cat=s.match(/^cat[.]?[-:]?(\d+)([a-z]*)$/);
 const numbered=s.match(/^(\d+)([a-z]*)$/);
 const m=cat||numbered;
 return m?[cat?2:0,Number(m[1]),m[2].length,m[2]]:[1,0,0,s];
}
function compareMoleculeLabel(a,b){
 const aa=moleculeLabelKey(a.label),bb=moleculeLabelKey(b.label);
 for(let i=0;i<aa.length;i++){
  if(aa[i]!==bb[i])return typeof aa[i]==='number'?aa[i]-bb[i]:aa[i].localeCompare(bb[i],'en',{numeric:true});
 }
 return compareSource(a,b);
}
function compareSource(a,b){
 const aa=a.source_order||[a.page||1e9,2,1e9,0],bb=b.source_order||[b.page||1e9,2,1e9,0];
 for(let i=0;i<4;i++){if(aa[i]!==bb[i])return aa[i]-bb[i]}
 return String(a.label||'').localeCompare(String(b.label||''),'en',{numeric:true})||String(a.id).localeCompare(String(b.id));
}
function visibleTasks(){return tasks.filter(t=>t.document_id===$('#documents').value&&($('#filter').value==='all'||t.status===$('#filter').value)).sort(compareSource)}
drawTasks=function(){
 const visible=visibleTasks();
 $('#tasks').innerHTML=visible.map(t=>`<div class="task ${task?.id===t.id?'active':''}" data-id="${t.id}">
 ${me?.role==='admin'?`<input type="checkbox" data-pick="${t.id}" ${chosenTasks.has(t.id)?'checked':''} aria-label="选择${esc(t.label)}">`:''}
 <b>${esc(t.label)}</b><small>${statuses[t.status]} · p.${t.page}${t.owner?' · '+esc(t.owner):''}</small></div>`).join('')||'<p class="muted">暂无任务</p>';
 $('#tasks').querySelectorAll('[data-pick]').forEach(el=>{
  el.onclick=e=>e.stopPropagation();
  el.onchange=()=>{el.checked?chosenTasks.add(el.dataset.pick):chosenTasks.delete(el.dataset.pick);drawTasks()};
 });
 $('#tasks').querySelectorAll('.task').forEach(el=>el.onclick=()=>{
  if(task?.id===el.dataset.id)return;
  if(mayLeave())selectTask(el.dataset.id);
 });
 $('#selectAllTasks').checked=!!visible.length&&visible.every(t=>chosenTasks.has(t.id));
 $('#batchCount').textContent=`已勾选 ${chosenTasks.size} 条`;
};
$('#selectAllTasks').onchange=e=>{visibleTasks().forEach(t=>e.target.checked?chosenTasks.add(t.id):chosenTasks.delete(t.id));drawTasks()};
for(const [button,action] of [['batchPublish','publish'],['batchApprove','approve']]){
 $('#'+button).onclick=run(async()=>{
  if(!mayLeave())return;
  const selected=tasks.filter(t=>chosenTasks.has(t.id)&&t.document_id===doc?.id);
  if(!selected.length)return toast('请先勾选任务');
  if(action==='approve'&&task&&editable()&&cleanForm!==formSnapshot())return toast('请先保存当前审核修改，再批量通过');
  if(action==='approve'&&!confirm(`确认已核对这 ${selected.length} 条记录并全部审核通过？`))return;
  const b=$('#'+button);b.disabled=true;
  try{
   const result=await api('/tasks/batch','POST',{action,owner_id:action==='publish'?$('#assignee').value:'',items:selected.map(t=>({id:t.id,revision:t.revision}))});
   chosenTasks.clear();await refresh();toast(`已处理 ${result.count} 条任务`);
  }finally{b.disabled=false}
 });
}
$('#pageView .pageControls').insertAdjacentHTML('beforeend','<button id="extractView">提取图文</button>');
$('#sourceBody').insertAdjacentHTML('beforeend','<div id="sourceExtract" hidden></div>');
$('#extractView').onclick=run(async()=>{
 if(!task)return toast('请先选择任务');
 const id=task.id,result=await api(`/tasks/${id}/source`);
 if(task?.id!==id)return;
 $('#sourceExtract').innerHTML=result.html||'<p>无提取片段，请查看 PDF。</p>';
 $('#sourceExtract').hidden=false;$('#pageView').hidden=true;$('#pdf').hidden=true;
});
const showPageBeforeV3=showPage;
showPage=function(page){$('#sourceExtract').hidden=true;showPageBeforeV3(page)};
const taskCropBeforeV3=$('#taskCrop').onclick;
$('#taskCrop').onclick=()=>{$('#sourceExtract').hidden=true;taskCropBeforeV3()};

// v4: one Table/Scheme task, expandable child reaction records.
let groupRows=[], activeRow=-1, groupMode=false;
$('#fields').insertAdjacentHTML('beforebegin','<section id="reactionBlocks" hidden><div class="row"><b>本组反应</b><button id="addReaction" type="button">＋ 添加反应</button><button id="copyReaction" type="button">复制当前反应</button></div><div id="reactionList"></div></section>');
$('#formFields').insertAdjacentHTML('beforebegin','<label id="recordLabelWrap" hidden>反应编号（如 Entry 1 / 3a）<input id="recordLabel"></label>');
function captureRow(){
 if(!groupMode||activeRow<0||!groupRows[activeRow])return;
 const row=groupRows[activeRow];row.components=structuredClone(components);
 Object.keys(fields).forEach(k=>row[k]=$(`[data-field=${k}]`).value);
 row.entry_label=$('#recordLabel').value;
}
function drawReactionList(){
 $('#reactionBlocks').hidden=!groupMode;$('#recordLabelWrap').hidden=!groupMode;
 if(!groupMode)return;
 $('#addReaction').disabled=!editable();$('#copyReaction').disabled=!editable()||activeRow<0;
 $('#reactionList').innerHTML=groupRows.map((row,i)=>`<div class="reactionBlock ${i===activeRow?'selected':''}"><button type="button" data-open-row="${i}">${esc(row.entry_label||'未编号反应')} · ${row.yield?esc(row.yield)+'%':esc(row.outcome||'待填写')}</button><button type="button" data-delete-row="${i}" ${editable()?'':'disabled'}>删除</button></div>`).join('')||'<p>点击“添加反应”开始填写。</p>';
 $('#reactionList').querySelectorAll('[data-open-row]').forEach(b=>b.onclick=()=>{captureRow();activeRow=+b.dataset.openRow;renderRow()});
 $('#reactionList').querySelectorAll('[data-delete-row]').forEach(b=>b.onclick=()=>{
  if(!confirm('删除本组这条反应？保存草稿后生效。'))return;
  captureRow();groupRows.splice(+b.dataset.deleteRow,1);activeRow=groupRows.length?Math.min(activeRow,groupRows.length-1):-1;renderRow();
 });
}
function renderRow(){
 const row=groupRows[activeRow]||{};
 components=structuredClone(row.components||[]);
 Object.keys(fields).forEach(k=>$(`[data-field=${k}]`).value=row[k]||'');
 $('#recordLabel').value=row.entry_label||'';
 $('#fields').hidden=activeRow<0;$('#fields').disabled=!editable();
 $('#prefillSource').textContent=row._source_row||'请对照上方原文填写。本组整体提交审核。';
 drawComponents();drawReactionList();drawMolecules();
}
const selectBeforeV4=selectTask;
selectTask=function(id){
 groupMode=false;groupRows=[];activeRow=-1;$('#fields').hidden=false;
 selectBeforeV4(id);
 groupMode=task.data.schema==='group-v4';
 if(groupMode){groupRows=structuredClone(task.data.records||[]);activeRow=groupRows.length?0:-1;renderRow()}
 else drawReactionList();
 cleanForm=formSnapshot();
};
const snapshotBeforeV4=formSnapshot;
formSnapshot=function(){
 if(!groupMode)return snapshotBeforeV4();
 if(!task||!editable())return '';
 captureRow();return JSON.stringify({rows:groupRows,evidence:Array.from($('#evidence').selectedOptions,o=>o.value),reviewed:$('#prefillReviewed').checked});
};
$('#addReaction').onclick=()=>{
 if(!editable())return;captureRow();
 groupRows.push({record_id:crypto.randomUUID(),entry_label:'',components:[]});activeRow=groupRows.length-1;renderRow();
};
$('#copyReaction').onclick=()=>{
 if(!editable()||activeRow<0)return;captureRow();
 const row=structuredClone(groupRows[activeRow]);row.record_id=crypto.randomUUID();row.entry_label='';
 // Copy conditions and structures only; never duplicate measured results as facts.
 for(const k of ['yield','yield_type','outcome','ee','er','dr','regioselectivity','byproducts','notes','_source_row'])row[k]='';
 groupRows.push(row);activeRow=groupRows.length-1;renderRow();toast('已复制条件和分子，请核对结构并填写新反应结果');
};
const saveBeforeV4=save;
save=async function(submit){
 if(!groupMode)return saveBeforeV4(submit);
 captureRow();
 await replaceTask(await api('/tasks/'+task.id+'/save','POST',{revision:task.revision,data:{schema:'group-v4',records:groupRows},submit,prefill_reviewed:$('#prefillReviewed').checked,chunk_ids:Array.from($('#evidence').selectedOptions,o=>o.value)}));
 toast(submit?'本组全部反应已提交审核':(me.role==='admin'&&task.status==='submitted'?'审核修改已保存，仍待审核':'本组草稿已保存'));
};
$('#autoSplit').textContent='按 Table / Scheme 整理任务';
$('#autoSplit').onclick=run(async()=>{
 if(!doc||!mayLeave())return;
 if(!confirm('将未认领的旧任务整理为 Table／Scheme 组。旧记录保留在数据库；已认领、已提交或已审核的组不自动转换。继续？'))return;
 const b=$('#autoSplit');b.disabled=true;
 try{const result=await api(`/documents/${doc.id}/split`,'POST',{regroup:true});task=null;await refresh();toast(`新增 ${result.tasks} 个组任务；有人员已处理的旧组保留，请勿重复标注`)}finally{b.disabled=false}
});
$('#taskOpen').textContent='＋ 补充 Table / Scheme';
$('#taskCrop').textContent='本组原文';
$('#uploadForm .muted').textContent='上传后按 Table / Scheme 生成任务；每组可添加多条反应，整体提交审核。';
$('#pdfTab').onclick=()=>{const show=$('#pdf').hidden;$('#sourceExtract').hidden=true;$('#markdown').hidden=true;$('#pdf').hidden=!show;$('#pageView').hidden=show};
workflowStyle.href='static/workflow.css?v=5';
const moleculesBeforeV4=drawMolecules;
drawMolecules=function(){
 moleculesBeforeV4();
 if(groupMode&&activeRow<0)$('#cards').querySelectorAll('button').forEach(b=>b.disabled=true);
};

// Explicit role shortcuts; keep catalysts in the same exported component schema.
$('#manual').insertAdjacentHTML('beforebegin','<div class="roleShortcuts"><button type="button" data-add-role="catalyst">＋ 添加催化剂</button><button type="button" data-add-role="ligand">＋ 添加配体</button><small>可添加多种；填写名称及用量，结构不确定时 SMILES 留空。</small></div>');
document.querySelectorAll('[data-add-role]').forEach(b=>b.onclick=()=>{
 if(!editable()||(groupMode&&activeRow<0))return;
 components.push({molecule_id:'',role:b.dataset.addRole,label:'',smiles:'',amount:'',ratio:''});
 drawComponents();
 const added=$('#components').lastElementChild;
 added?.scrollIntoView({block:'nearest'});added?.querySelector('[data-k="label"]').focus();
});
$('#manual').textContent='＋ 添加其他分子';

// v9: paper-scoped exports and explicit task exclusion. No automatic RAG publication.
statuses.excluded='不需标注';
$('#filter').insertAdjacentHTML('beforeend','<option value="excluded">不需标注</option>');
$('#batchApprove').insertAdjacentHTML('afterend','<button id="batchExclude">勾选项：不需标注</button><button id="batchRequire">勾选项：需标注</button>');
for(const [id,action] of [['batchExclude','exclude'],['batchRequire','require']]){
 $('#'+id).onclick=run(async()=>{
  if(!mayLeave())return;
  const selected=tasks.filter(t=>chosenTasks.has(t.id)&&t.document_id===$('#documents').value);
  if(!selected.length)return toast('请先勾选任务');
  const button=$('#'+id);button.disabled=true;
  try{
   const result=await api('/tasks/batch','POST',{action,items:selected.map(t=>({id:t.id,revision:t.revision}))});
   chosenTasks.clear();await refresh();toast(action==='exclude'?`已将 ${result.count} 项设为不需标注，保留原文`:'已恢复为需标注；可勾选发布');
  }finally{button.disabled=false}
 });
}
async function downloadExport(path,button){
 button.disabled=true;
 try{
  const response=await fetch('api'+path);
  if(!response.ok){const data=await response.json();throw Error(data.error||'导出失败')}
  const blob=await response.blob(),url=URL.createObjectURL(blob);
  const filename=(response.headers.get('Content-Disposition')||'').match(/filename="?([^";]+)"?/);
  const a=document.createElement('a');a.href=url;a.download=filename?filename[1]:'export';document.body.appendChild(a);a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),60000);
 }finally{button.disabled=false}
}
document.querySelectorAll('[data-export]').forEach(button=>button.onclick=run(async()=>{
 const params=new URLSearchParams({scope:button.dataset.scope});
 if($('#exportRange').value==='current'){
  const id=$('#documents').value;if(!id)return toast('请先选择文献');params.set('document_id',id);
 }
 await downloadExport('/export/'+button.dataset.export+'?'+params,button);
}));
$('#ragPackage').onclick=run(async()=>{
 if(!mayLeave())return;
 const id=$('#documents').value;if(!id)return toast('请先选择文献');
 await downloadExport('/documents/'+id+'/rag-package',$('#ragPackage'));
 toast('单篇 RAG 包已导出，尚未导入检索库');
});

// v12: metadata edits do not reload or discard the current annotation form.
let metadataTarget=null;
$('#metadataOpen').onclick=()=>{
 if(!doc)return toast('请先选择文献');
 metadataTarget={id:doc.id,previous:{title:doc.title,doi:doc.doi||''}};
 $('#metadataForm [name=title]').value=doc.title;
 $('#metadataForm [name=doi]').value=doc.doi||'';
 $('#metadataDialog').showModal();
};
$('#metadataForm').onsubmit=run(async e=>{
 e.preventDefault();const b=e.target.querySelector('button.primary');b.disabled=true;
 try{
  const updated=await api('/documents/'+metadataTarget.id,'PATCH',{
   ...Object.fromEntries(new FormData(e.target)),previous:metadataTarget.previous});
  docs=docs.map(d=>d.id===updated.id?{...d,...updated}:d);
  const option=Array.from($('#documents').options).find(o=>o.value===updated.id);
  if(option)option.textContent=updated.title;
  if(doc?.id===updated.id){Object.assign(doc,updated);$('#title').textContent=updated.title}
  $('#metadataDialog').close();toast('标题和 DOI 已保存；后续导出使用新信息');
 }finally{b.disabled=false}
});

// Exact Table/Scheme provenance is mandatory; optional prose remains selectable.
const selectBeforeV13=selectTask;
selectTask=function(id){
 selectBeforeV13(id);
 const primary=new Set(task.primary_chunk_ids||[]);
 for(const option of $('#evidence').options){
  const source=doc.chunks.find(c=>c.id===option.value);
  option.textContent=`${primary.has(option.value)?'主证据 · ':''}${source?.anchor||''} · ${source?.label||''}`;
  if(primary.has(option.value)){option.selected=true;option.disabled=true}
 }
};

// v14: RAG publication is separate from the annotation document selector.
async function refreshRag(){
 if(me?.role!=='admin')return;
 const data=await api('/rag/documents');
 const previous=$('#ragPending').value;
 $('#ragPending').innerHTML=data.pending.map(d=>`<option value="${esc(d.id)}">${esc(d.title)}</option>`).join('')||'<option value="">没有待入库文献</option>';
 syncRagSelectionV35();
 $('#ragPublished').innerHTML=data.published.map(d=>`<div class="task"><b>${esc(d.title)}</b><small>已入库 · ${esc(d.chunks)} 个片段 / ${esc(d.reactions)} 条反应 · ${esc(({queued:'等待向量化',running:'向量化中',ready:'可检索',failed:'向量化失败',not_queued:'未排入队列'})[d.vector_status]||'未排入队列')} · ${esc(d.paper||'')} · ${esc(d.vector_count||0)} 向量</small><small>版本 ${esc(d.version.slice(0,12))}</small><button data-rag-download="${esc(d.document_id)}" ${d.has_package?'':'disabled'}>下载已入库 ZIP</button><button data-rag-update="${esc(d.document_id)}" ${d.source_available?'':'disabled'}>更新入库并下载</button>${d.has_package?'':'<small>历史命令行导入；更新一次可保存 ZIP。</small>'}<button class="danger" data-rag-remove="${esc(d.document_id)}" data-version="${esc(d.version)}">从 RAG 库移除</button></div>`).join('')||'<small>暂无已入库文献</small>';
 $('#ragPublished').querySelectorAll('[data-rag-download]').forEach(b=>b.onclick=run(()=>downloadExport('/rag/documents/'+b.dataset.ragDownload+'/package',b)));
 $('#ragPublished').querySelectorAll('[data-rag-update]').forEach(b=>b.onclick=run(()=>publishRag(b.dataset.ragUpdate,b)));
 $('#ragPublished').querySelectorAll('[data-rag-remove]').forEach(b=>b.onclick=run(async()=>{
  if(!confirm('从 RAG 库移除这一篇及其片段、反应副本和 ZIP？原文献与标注仍保留。'))return;
  b.disabled=true;
  try{await api('/rag/documents/'+b.dataset.ragRemove,'DELETE',{version:b.dataset.version});await refreshRag();toast('已从 RAG 库移除，可重新入库；原标注保留')}
  finally{b.disabled=false}
 }));
}
async function publishRag(id,button){
 if(!id)return toast('请先选择待入库文献');
 if(!mayLeave())return;
 button.disabled=true;
 try{
  const response=await fetch('api/documents/'+id+'/rag-publish',{method:'POST',headers:{'X-CSRF-Token':me.csrf}});
  if(!response.ok){let data;try{data=await response.json()}catch{throw Error('入库请求失败，请检查服务日志后刷新入库列表')}throw Error(data.error||'入库失败')}
  const blob=await response.blob(),url=URL.createObjectURL(blob);
  const filename=(response.headers.get('Content-Disposition')||'').match(/filename="?([^";]+)"?/);
  const a=document.createElement('a');a.href=url;a.download=filename?filename[1]:'rag_'+id+'.zip';document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),60000);
  toast('已入库，并已发起 ZIP 下载；可在已入库列表重新下载');
 }finally{
  button.disabled=false;
  // The DB may have committed even if the connection/download was interrupted.
  await refreshRag();
 }
}
$('#ragPackage').onclick=run(()=>publishRag($('#ragPending').value,$('#ragPackage')));
$('#ragRefresh').onclick=run(refreshRag);
const refreshBeforeV14=refresh;
refresh=async function(){await refreshBeforeV14();await refreshRag()};


// v18: explicit, document-scoped prefill, before publication.
$('#adminActions').insertAdjacentHTML('beforeend','<button id="uploadPrefill">补传整理后的 JSON</button><button id="applyPrefill">预填写空白任务</button><input id="prefillFile" type="file" accept=".json" hidden>');
$('#uploadForm .muted').textContent='上传 Markdown、PDF 和整理后的 JSON → 拆分任务 → 预填写 → 核对后发布。';
$('#uploadPrefill').onclick=()=>{if(!doc)return toast('请先选择文献');$('#prefillFile').click()};
$('#prefillFile').onchange=run(async e=>{
 if(!e.target.files.length||!doc)return;
 const data=new FormData();data.append('json',e.target.files[0]);
 try{const result=await api(`/documents/${doc.id}/prefill-package`,'POST',data);toast(`已保存 ${result.groups} 个图表组的预填包，点击预填写应用`)}finally{e.target.value=''}
});
$('#applyPrefill').onclick=run(async()=>{
 if(!doc||!mayLeave())return;
 const selected=tasks.filter(t=>t.document_id===doc.id&&chosenTasks.has(t.id)).map(t=>t.id);
 const b=$('#applyPrefill');b.disabled=true;
 try{
  const result=await api(`/documents/${doc.id}/prefill`,'POST',selected.length?{task_ids:selected}:{});
  const previousTask=task?.id;task=null;await refresh();if(previousTask&&tasks.some(t=>t.id===previousTask))selectTask(previousTask);
  $('#prefillReport').textContent=`已预填 ${result.filled_tasks} 个任务、${result.filled_records} 条反应。\n`+result.report.map(r=>`${r.locator}：${r.status==='filled'?r.records+' 条已预填':r.reason}`).join('\n');
  $('#prefillReportDialog').showModal();
 }finally{b.disabled=false}
});
document.body.insertAdjacentHTML('beforeend','<dialog id="prefillReportDialog"><h2>预填写结果</h2><pre id="prefillReport"></pre><button id="closePrefillReport">关闭</button></dialog>');
$('#closePrefillReport').onclick=()=>$('#prefillReportDialog').close();
$('#applyPrefill').title='勾选任务时只填所选任务；未勾选时处理当前文献的空白任务。已有内容不会覆盖。';

// rag-selection-sync-v35
function syncRagSelectionV35(){
 const top=$('#documents'), pending=$('#ragPending'), button=$('#ragPackage');
 if(!top||!pending||!button)return;
 const id=doc?.id||top.value;
 pending.querySelectorAll('[data-current-placeholder]').forEach(o=>o.remove());
 const available=Array.from(pending.options).find(o=>o.value===id&&id);
 if(available){pending.value=id;button.disabled=false;return}
 const placeholder=document.createElement('option');
 placeholder.value='';placeholder.dataset.currentPlaceholder='1';
 placeholder.textContent=id?'当前文献已入库或不在待入库列表，请查看下方已入库列表':'请先选择文献';
 pending.prepend(placeholder);pending.value='';button.disabled=true;
}
const loadDocBeforeV35=loadDoc;
loadDoc=async function(id){await loadDocBeforeV35(id);syncRagSelectionV35()};
$('#ragPending').onchange=run(async e=>{
 const id=e.target.value;
 if(!id)return;
 const top=$('#documents');
 if(!Array.from(top.options).some(o=>o.value===id)){syncRagSelectionV35();return toast('文献列表已变化，请刷新页面')}
 top.value=id;
 try{await top.onchange({target:top})}finally{syncRagSelectionV35()}
});
syncRagSelectionV35();
