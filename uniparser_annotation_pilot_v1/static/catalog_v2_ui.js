// Reuse the existing page/session/CSRF helpers. No PDF/LLM workflow changes.
const dbSelected=new Set();
const toolsRow=document.createElement('p');
toolsRow.innerHTML='<button id="dbdelete">删除所选入库数据</button> <span>仅移除入库副本和检索索引，保留标注任务与原文件。</span>';
document.getElementById('dbstats').after(toolsRow);
function drawV2(){
 const c=$('category').value;
 $('dbrows').innerHTML=dbitems.filter(x=>!c||x.category===c).map(x=>`<tr><td><input type="checkbox" aria-label="选择文献" data-select="${esc(x.document_id)}" ${dbSelected.has(x.document_id)?'checked':''}> <details data-doi="${esc(x.document_id)}" ${dbopen.has(x.document_id)?'open':''}><summary><span class="${x.complete?'state-ok':'state-fail'}">${x.complete?'✓ OK':'○'}</span> ${esc(x.title)}</summary><small>${esc(x.doi)} · ${esc(x.subcategory||'未细分')}</small>${mark(x.markdown,'Markdown')}${mark(x.reaction_json,'反应 JSON')}${mark(x.vectorized,'向量化 · '+x.vector_status)}${mark(x.searchable,'索引可查询')}</details></td><td>${esc(x.category)} <button data-classify="${esc(x.document_id)}">分类</button></td><td>${x.reactions}</td></tr>`).join('');
 document.querySelectorAll('[data-select]').forEach(el=>el.onchange=()=>{if(el.checked)dbSelected.add(el.dataset.select);else dbSelected.delete(el.dataset.select)});
 document.querySelectorAll('details[data-doi]').forEach(el=>el.ontoggle=()=>{if(el.open)dbopen.add(el.dataset.doi);else dbopen.delete(el.dataset.doi)});
 document.querySelectorAll('[data-classify]').forEach(el=>el.onclick=async()=>{const x=dbitems.find(x=>x.document_id===el.dataset.classify);const cat=prompt('反应大类（例如：光反应 / 不对称氢化；未知可填待分类）',x.category);if(cat===null)return;const sub=prompt('小类（可留空）',x.subcategory);if(sub===null)return;try{await api('api/database/classify',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:x.document_id,category:cat,subcategory:sub})});await loaddb()}catch(e){alert(e.message)}});
}
drawdb=drawV2;
loaddb=async function(){try{const d=await api('api/database');dbitems=d.documents;const old=$('category').value;$('category').innerHTML='<option value="">全部大类</option>'+[...new Set(dbitems.map(x=>x.category))].sort().map(x=>`<option>${esc(x)}</option>`).join('');$('category').value=old;for(const id of dbSelected)if(!dbitems.some(x=>x.document_id===id))dbSelected.delete(id);$('dbstats').textContent=`${d.papers} 篇文献 · ${d.reactions} 条反应 · ${d.ready} 篇完整可检索`;$('dbstatus').textContent=`已连接：${d.database}；索引可查询不等于回答质量已验证。`;drawdb()}catch(e){$('dbstatus').textContent=e.message}};
$('category').onchange=()=>drawdb();
$('dbdelete').onclick=async()=>{
 if(!dbSelected.size){alert('先勾选要删除的文献');return}
 const ids=[...dbSelected];
 try{const d=await api('api/database/preview-delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ids})});
 if(!confirm('从新库移除以下文献的正文、反应入库副本和向量索引：\n'+d.documents.map(x=>`${x.title}（${x.reactions} 条反应，${x.vectors} 条向量）`).join('\n')+'\n\n标注任务与原文件保留；自动流程不会重新入库。确认删除？'))return;
 await api('api/database/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ids,confirmation:d.confirmation})});dbSelected.clear();await loaddb();
 }catch(e){alert(e.message)}
};

// The workflow poller is queued between polls even while the vector worker runs.
const previousPhaseV2=phase, previousCellV2=cell;
phase=function(j){if(j.stage===4&&j.vector_job)return 3;return previousPhaseV2(j)};
cell=function(j,i){
 if(i===3&&j.stage>=4&&j.vector_job){
  const s=j.vector_job.status;
  if(s==='running')return '<span class="state-active"><span class="spin">↻</span> 处理中</span>';
  if(s==='queued')return '<span class="state-wait">○ 排队 / 等待</span>';
  if(s==='ready')return '<span class="state-ok">✓ 已完成</span>';
  if(s==='failed')return '<span class="state-fail" title="'+esc(j.vector_job.error||'查看后台日志')+'">✕ 向量化失败</span>';
 }
 return previousCellV2(j,i);
};
// Identify that the patch actually loaded, including after a browser refresh.
toolsRow.dataset.version='20261113-status2';
render();
