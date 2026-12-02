
/* Explicit opt-in by exact, case-sensitive compound label within one document. */
const drawBefore27=drawComponents;
drawComponents=function(){
 drawBefore27();
 $('#components').querySelectorAll('.component').forEach((el,i)=>{
  const c=components[i];if(!c)return;
  const label=document.createElement('label');
  const check=document.createElement('input');check.type='checkbox';check.checked=!!c._syncNumber;
  check.disabled=!editable()||!c.label?.trim();
  check.onchange=()=>{c._syncNumber=check.checked;captureRow()};
  label.append(check,document.createTextNode(' 保存时同步本文同一编号（仅可编辑任务）'));
  el.append(label);
 });
};
const apiBefore27=api;
api=async function(path,method='GET',body){
 if(method==='POST'&&/\/tasks\/[^/]+\/save$/.test(path)&&body?.data){
  const rows=body.data.records||[body.data];
  const chosen=rows.flatMap(r=>r.components||[]).filter(c=>c._syncNumber);
  if(chosen.length){
   const labels=[...new Set(chosen.map(c=>(c.label||'').trim()))].filter(Boolean);
   for(const label of labels){
    const source=chosen.filter(c=>c.label.trim()===label);
    if(new Set(source.map(c=>c.smiles)).size!==1)throw Error(label+' 勾选了不同结构，请先核对');
    const c=source[0];
    if(!c.correction_note?.trim())throw Error(label+' 请填写修改原因后同步');
    for(const row of rows)for(const target of row.components||[]){
     if((target.label||'').trim()===label){target.smiles=c.smiles;target.correction_note=c.correction_note}
    }
   }
   if(!confirm('保存并同步本文编号：'+labels.join('、')+'？仅修改你有权限编辑的任务，已审核及他人任务跳过。'))throw Error('已取消同步保存');
   body.sync_labels=labels;
  }
 }
 const result=await apiBefore27(path,method,body);
 if(result?.sync_report&&(result.sync_report.updated_components||result.sync_report.skipped_components)){
  alert('其他任务已同步 '+result.sync_report.updated_components+' 处分子；跳过 '+result.sync_report.skipped_components+' 处（已审核或无编辑权限）。');
 }
 return result;
};
$('.pageControls').insertAdjacentHTML('beforeend','<button id="wholePage27">整页</button><label>缩放 <select id="zoom27"><option value="50">50%</option><option value="75">75%</option><option value="100" selected>适应宽度</option><option value="125">125%</option><option value="150">150%</option></select></label>');
$('#wholePage27').onclick=()=>showPage(task?.page||viewPage||1);
$('#zoom27').onchange=()=>{sourceStage.style.width=$('#zoom27').value+'%'};
const selectBefore27=selectTask;
selectTask=function(id){selectBefore27(id);if(task)showPage(task.page)};
const loadBefore27=loadDoc;
loadDoc=async function(id){await loadBefore27(id);if(doc)showPage(task?.page||1)};
