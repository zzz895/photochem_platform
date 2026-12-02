// Same-origin, bundled Ketcher. No molecular data sent to an external editor.
const moleculePanel=$('.molecules');
const listPane=document.createElement('div');listPane.id='moleculeListPane';
while(moleculePanel.firstChild)listPane.appendChild(moleculePanel.firstChild);
moleculePanel.appendChild(listPane);
moleculePanel.insertAdjacentHTML('afterbegin','<div class="bar"><button id="moleculeListTab">分子列表</button><button id="structureEditorTab">结构编辑器</button></div>');
moleculePanel.insertAdjacentHTML('beforeend',`<div id="structurePane" hidden><div class="bar"><strong id="structureTarget">请从右侧选择分子</strong><button id="expandStructure">放大 / 还原</button></div><p id="structureStatus" class="muted pad">点击右侧“显示 / 编辑结构”。</p><img id="rdkitCurrent" hidden alt="RDKit 当前结构预览"><iframe id="ketcherFrame" title="Ketcher 分子结构编辑器"></iframe><label class="pad">编辑器 SMILES<textarea id="editorSmiles" readonly></textarea></label><div class="actions pad"><button id="readDrawing">读取绘图 SMILES</button><button id="applyDrawing" class="primary">应用到当前分子</button></div></div>`);
let structureBinding=null, editorLoading=false, editorEpoch=0;
const frame=$('#ketcherFrame');
function showStructurePane(on){listPane.hidden=on;$('#structurePane').hidden=!on;if(!on)moleculePanel.classList.remove('expandedStructure')}
$('#moleculeListTab').onclick=()=>showStructurePane(false);
$('#structureEditorTab').onclick=()=>showStructurePane(true);
$('#expandStructure').onclick=()=>moleculePanel.classList.toggle('expandedStructure');
function bindingValid(binding){return binding&&binding===structureBinding&&task?.id===binding.taskId&&activeRow===binding.row&&(binding.previewOnly||components.includes(binding.component))}
function invalidateStructure(){editorEpoch++;structureBinding=null;$('#structureTarget').textContent='请从右侧选择分子';$('#rdkitCurrent').hidden=true;$('#editorSmiles').value='';$('#structureStatus').textContent='选择分子后载入结构；绘图需点击应用后写入表单。';$('#applyDrawing').disabled=true;}
async function getKetcher(){
 if(!frame.getAttribute('src'))frame.src='static/ketcher/index.html';
 const until=Date.now()+45000;
 while(Date.now()<until){if(frame.contentWindow?.ketcher)return frame.contentWindow.ketcher;await new Promise(r=>setTimeout(r,200))}
 throw Error('编辑器尚未加载，请确认 static/ketcher 文件夹已完整上传，再重试。');
}
async function openStructure(component,previewOnly=false){
 if(editorLoading)return toast('结构正在载入，请稍候');
 showStructurePane(true);editorLoading=true;
 const epoch=++editorEpoch;
 const binding={component,previewOnly,taskId:task?.id,row:activeRow};structureBinding=binding;
 $('#structureTarget').textContent=(roles[component.role]||'分子')+' · '+(component.label||'未编号');
 $('#structureStatus').textContent='正在载入结构编辑器…';$('#rdkitCurrent').hidden=true;$('#editorSmiles').value='';$('#applyDrawing').disabled=true;
 try{
  const smiles=(component.smiles||'').trim();
  const preview=smiles?await api('/structures/preview','POST',{smiles}):null;
  const k=await getKetcher();if(epoch!==editorEpoch||!bindingValid(binding))return;
  await k.setMolecule(preview?preview.molblock:'');if(epoch!==editorEpoch||!bindingValid(binding))return;
  if(preview){$('#rdkitCurrent').src=preview.image;$('#rdkitCurrent').hidden=false}
  $('#editorSmiles').value=smiles;$('#applyDrawing').disabled=previewOnly||!editable();
  $('#structureStatus').textContent=previewOnly?'原文分子预览；选择右侧关联反应后，点击该条分子的显示 / 编辑结构才能回填。':smiles?'可在下方修改结构，完成后应用到当前分子。':'本条未提供 SMILES，可对照原文绘制后应用。';
 }catch(e){structureBinding=null;$('#structureStatus').textContent=e.message}
 finally{editorLoading=false}
}
async function readDrawing(){
 const binding=structureBinding;if(!bindingValid(binding)||editorLoading)throw Error('请先点击当前分子的“显示 / 编辑结构”');
 const k=await getKetcher(),smiles=await k.getSmiles();
 if(!bindingValid(binding))throw Error('已切换反应，请重新选择分子');
 $('#editorSmiles').value=smiles;return {binding,smiles};
}
$('#readDrawing').onclick=run(readDrawing);
$('#applyDrawing').onclick=run(async()=>{
 if(!editable())throw Error('当前任务不可编辑');
 const {binding,smiles}=await readDrawing();
 if(binding.previewOnly)throw Error('原文预览不能直接回填；请先选择表单内的分子');
 if(!smiles.trim())throw Error('画布为空；若要清空，请在右侧手动清空 SMILES');
 const result=await api('/structures/preview','POST',{smiles});
 if(!bindingValid(binding)||!editable())throw Error('已切换任务，未回填');
 binding.component.smiles=smiles;
 if(!binding.component.correction_note)binding.component.correction_note='';
 drawComponents();captureRow();
 $('#rdkitCurrent').src=result.image;$('#rdkitCurrent').hidden=false;
 $('#structureStatus').textContent='已回填当前分子，请核对修改原因并保存草稿。';
 toast('结构与 SMILES 已回填；请保存草稿');
});
const drawComponentsBeforeV19=drawComponents;
drawComponents=function(){
 if(structureBinding&&!bindingValid(structureBinding))invalidateStructure();
 drawComponentsBeforeV19();
 $('#components').querySelectorAll('.component').forEach((el,i)=>{
  const button=el.querySelector('.previewStructure');if(!button)return;
  button.textContent='显示 / 编辑结构';button.onclick=()=>openStructure(components[i]);
 });
};
// Keep the original document molecule catalogue; form selections do not rebuild it.
// Keep original page controls wired to the latest list renderer.
$('#molPage').onchange=()=>drawMolecules();$('#crop').onchange=()=>drawMolecules();
document.body.insertAdjacentHTML('beforeend','<dialog id="moleculeSourceDialog"><h3 id="moleculeSourceTitle">原文</h3><img id="moleculeSourceImage" alt="原文截图" style="width:100%;height:auto"><button id="closeMoleculeSource">关闭</button></dialog>');
$('#closeMoleculeSource').onclick=()=>$('#moleculeSourceDialog').close();
$('#cards').addEventListener('click',e=>{
 if(e.target.tagName!=='IMG'||!doc)return;
 const card=e.target.closest('.card'),button=card?.querySelector('[data-molecule]');
 const m=button?doc.molecules.find(x=>x.id===button.dataset.molecule):null;
 const page=m?.page||Number(card?.dataset.page)||task?.page;
 if(m?.has_crop){$('#moleculeSourceImage').src=`api/molecules/${m.id}/image?source=1`;$('#moleculeSourceTitle').textContent=`${m.label} · 原文截图`}
 else if(page){$('#moleculeSourceImage').src=`api/documents/${doc.id}/page/${page}`;$('#moleculeSourceTitle').textContent=`PDF 第 ${page} 页（无独立分子截图，请在整页定位）`}
 else return toast('没有关联页码，请查看上方 PDF 原文');
 $('#moleculeSourceDialog').showModal();
});
