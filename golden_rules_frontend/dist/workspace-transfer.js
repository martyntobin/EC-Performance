import {makeWorkspace,validateWorkspace,MAX_BACKUP_BYTES} from './workspace-backup.js?v=20261214-weekly1';
export function createWorkspaceTransfer(api){
 let pending=null,local=false;const input=document.querySelector('#workspace-backup');
 function download(backup,label='Workspace'){api.shared.download(backup,'Golden_Rules_'+label+'_'+new Intl.DateTimeFormat('en-CA',{timeZone:'Europe/London'}).format(new Date())+'.json');}
 function showRestore(backup,options={}){
  if(!api.shared.canEdit)return api.toast('Your Viewer role has read-only access.');
  pending=validateWorkspace(backup);local=!!options.local;
  const manual=Object.values(pending.vis.performance).reduce((n,day)=>n+Object.keys(day).length,0);
  api.showDialog('Import Golden Rules workspace','Updates the shared workspace for every toolkit user',`<p class="dialog-description">Import ${pending.reports.reports.length} reports and ${manual} manual performance entries. The review starts on ${pending.reports.startDate}.</p><p class="dialog-description">Merge keeps existing data and asks you to resolve conflicting values. A backup of the current workspace will download first.</p><label class="form-label">Import method<select id="workspace-import-mode"><option value="merge">Merge into shared workspace</option><option value="replace">Replace shared workspace completely</option></select></label><p id="replace-warning" class="form-error" hidden>Replace removes current shared reports, scores and rules for everyone. Use this only to restore a complete agreed backup.</p><div class="dialog-actions"><button class="button secondary" type="button" data-close>Cancel</button><button class="button primary" type="button" data-workspace-restore>Import workspace</button></div>`);
 }
 document.addEventListener('click',async event=>{const b=event.target.closest('button');if(!b)return;
  if(b.hasAttribute('data-workspace-export')){try{download(makeWorkspace(api.storage));api.toast('Workspace exported with reports, manual scores and rules.');}catch(error){api.toast(error.message);}}
  if(b.hasAttribute('data-workspace-import')&&api.shared.canEdit)input.click();
  if(b.hasAttribute('data-workspace-restore')&&pending&&api.shared.canEdit){b.disabled=true;try{
   const backup=pending,replace=document.querySelector('#workspace-import-mode').value==='replace';download(makeWorkspace(api.storage),'Before_Import');
   api.closeDialog();const saved=await api.shared.importBackup(backup,{replace,local});if(saved){pending=null;api.toast('Workspace saved to the shared Golden Rules tool.');}
  }catch(error){api.toast(error.message);}finally{b.disabled=false;}}
 });
 document.addEventListener('change',event=>{if(event.target.id==='workspace-import-mode')document.querySelector('#replace-warning').hidden=event.target.value!=='replace';});
 input.addEventListener('change',async()=>{try{const file=input.files[0];if(!file)return;if(file.size>MAX_BACKUP_BYTES)throw Error('Choose a workspace backup smaller than 25 MB.');showRestore(JSON.parse(await file.text()));}catch(error){api.toast(error instanceof SyntaxError?'This file is not a valid workspace backup.':error.message);}finally{input.value='';}});
 return{showRestore};
}
