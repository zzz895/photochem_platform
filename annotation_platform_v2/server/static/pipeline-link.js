/* Select the linked document after login and asynchronous document loading. */
(()=>{const id=new URLSearchParams(location.search).get('document_id');if(!id)return;let done=false;
function choose(){if(done)return;const select=document.getElementById('documents');if(!select||![...select.options].some(o=>o.value===id))return;done=true;observer.disconnect();select.value=id;select.dispatchEvent(new Event('change',{bubbles:true}));}
const observer=new MutationObserver(choose);observer.observe(document.documentElement,{childList:true,subtree:true});choose();})();
