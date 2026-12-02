// Separate extraction coordinates from curated reaction prefill.
$('#uploadForm .muted').textContent='两个 JSON 分别选择，至少一个必填。原始 JSON 提供分子位置；预填 JSON 提供反应数据。';
$('#uploadForm [name="prefill_json"]').required=false;
$('#adminActions').insertAdjacentHTML('beforeend','<button id="supplementSource">补充 MinerU 定位</button><input id="sourceMoleculeFile" type="file" accept=".json" hidden>');
let sourceImportDocument=null;
$('#supplementSource').onclick=()=>{
 if(!doc)return toast('请先选择文献');
 if(!mayLeave())return;
 sourceImportDocument={id:doc.id,title:doc.title};
 $('#sourceMoleculeFile').click();
};
$('#sourceMoleculeFile').onchange=run(async e=>{
 const file=e.target.files[0],target=sourceImportDocument;
 e.target.value='';
 if(!file||!target)return;
 if(!confirm(`将原始分子定位补充到《${target.title}》。请确认 JSON 来自这篇 PDF；不会覆盖已有反应、预填数据或审核结果。`))return;
 const data=new FormData();data.append('json',file);
 const b=$('#supplementSource');b.disabled=true;
 try{
  const r=await api(`/documents/${target.id}/source-molecules`,'POST',data);
  if(doc?.id===target.id){
   // Refresh catalogue only: preserve unsaved reaction form, task and selected row.
   const latest=await api(`/documents/${target.id}`);
   if(doc?.id===target.id){
    doc.molecules=latest.molecules;
    const selected=$('#molPage').value;
    $('#molPage').replaceChildren(new Option('全部页码','all'));
    [...new Set(doc.molecules.map(m=>m.page).filter(Boolean))].sort((a,b)=>a-b).forEach(p=>$('#molPage').add(new Option(`第 ${p} 页`,String(p))));
    $('#molPage').value=[...$('#molPage').options].some(o=>o.value===selected)?selected:'all';
    drawMolecules();drawSourceHotspots();
   }
  }
  toast(`识别 ${r.valid_regions} 个有效位置，新增 ${r.added} 个原文分子。请在原文页或任务截图查看定位框。`);
 }finally{b.disabled=false}
});
