import test from 'node:test';import assert from 'node:assert/strict';
import {openSharedWorkspace} from '../dist/cloud-store.js';
import {withCore,toCore,viewPreferences} from '../dist/shared-model.js';
import {REPORT_KEY,VIS_KEY} from '../dist/workspace-backup.js';
const blank=()=>withCore(toCore({reports:{reports:[]},vis:{}}),{startDate:'2026-12-06',category:'resources',view:'compare'});
const memory=()=>{const m=new Map();return{getItem:k=>m.get(k)??null,setItem:(k,v)=>m.set(k,v),removeItem:k=>m.delete(k)}};
function environment(){
 const originals=Object.fromEntries(['document','window','localStorage','fetch','setInterval'].map(k=>[k,globalThis[k]])),listeners={},status={innerHTML:'',className:''};
 globalThis.document={querySelector:s=>s==='#shared-workspace-status'?status:s==='meta[name="golden-csrf"]'?{content:'fixture-csrf'}:null,body:{removeAttribute(){}},addEventListener:(name,fn)=>{(listeners[name]??=[]).push(fn)}};
 globalThis.window={addEventListener(){}};globalThis.localStorage=memory();globalThis.setInterval=()=>0;
 let current=blank(),revision=0,canEdit=true,owner=false,loseReply=false,failNetwork=false;
 const operations=new Map(),requests=[];
 const result=(code,json)=>({status:code,ok:code>=200&&code<300,json:async()=>structuredClone(json)});
 const envelope=()=>({workspace:structuredClone(current),revision,savedAt:revision?'2026-12-14T12:00:00+00:00':null,savedBy:revision?'Fixture reviewer':'',canEdit,isOwner:owner,csrfToken:'fixture-csrf'});
 globalThis.fetch=async(url,options={})=>{
  if(failNetwork)throw Error('Fixture offline');
  const route=new URL(url).pathname.split('/').at(-1);
  if(route==='preferences')return result(200,{preferences:JSON.parse(options.body)});
  if(route==='status')return result(200,{revision,canEdit,csrfToken:'fixture-csrf'});
  if(!options.method)return result(200,envelope());
  const save=JSON.parse(options.body);requests.push(save);
  if(!canEdit)return result(403,{error:'View only'});
  if(operations.has(save.mutationId))return result(200,operations.get(save.mutationId));
  if(save.baseRevision!==revision)return result(409,{...envelope(),conflict:true});
  current=save.workspace;revision++;operations.set(save.mutationId,envelope());
  if(loseReply){loseReply=false;throw Error('Fixture dropped response');}
  return result(200,envelope());
 };
 return{status,listeners,requests,get current(){return current;},get revision(){return revision;},set canEdit(v){canEdit=v;},set owner(v){owner=v;},set loseReply(v){loseReply=v;},set failNetwork(v){failNetwork=v;},restore(){for(const[k,v]of Object.entries(originals))if(v===undefined)delete globalThis[k];else globalThis[k]=v;}};
}
function edit(client,day,id,value){const vis=JSON.parse(client.storage.getItem(VIS_KEY));vis.performance[day]??={};vis.performance[day][id]=id==='tsdb'?{value,assumed:false}:{value,target:id==='t3'?58.2:4.4};client.storage.setItem(VIS_KEY,JSON.stringify(vis));}
const savedValue=(env,day,id)=>env.current.vis.performance[day]?.[id]?.value;
test('clients automatically merge disjoint edits after a stale revision',async()=>{const env=environment();try{const a=await openSharedWorkspace(),b=await openSharedWorkspace();edit(a,'2026-12-06','t3',57);edit(b,'2026-12-06','canc',5);await a.flush();await b.flush();assert.equal(env.revision,2);assert.equal(savedValue(env,'2026-12-06','t3'),57);assert.equal(savedValue(env,'2026-12-06','canc'),5);assert.equal(b.dirty,false);}finally{env.restore();}});
test('uncertain network response retries the same mutation without a duplicate save',async()=>{const env=environment();try{const a=await openSharedWorkspace();edit(a,'2026-12-06','tsdb',3);env.loseReply=true;await assert.rejects(a.flush(),/Connection lost/);assert.equal(a.dirty,true);assert.equal(env.revision,1);assert.match(env.status.innerHTML,/Not saved/);await a.flush();assert.equal(env.revision,1);assert.equal(a.dirty,false);assert.equal(env.requests[0].mutationId,env.requests[1].mutationId);}finally{env.restore();}});
test('same KPI edits stay unresolved and do not overwrite the shared saved value',async()=>{const env=environment();try{const a=await openSharedWorkspace(),b=await openSharedWorkspace();edit(a,'2026-12-06','t3',57);edit(b,'2026-12-06','t3',55);await a.flush();await b.flush();assert.equal(env.revision,1);assert.equal(savedValue(env,'2026-12-06','t3'),57);assert.equal(JSON.parse(b.storage.getItem(VIS_KEY)).performance['2026-12-06'].t3.value,55);assert.match(env.status.innerHTML,/Conflicting edits need review/);}finally{env.restore();}});
test('viewer may change personal view but cannot mutate reports or scores',async()=>{const env=environment();env.canEdit=false;try{const a=await openSharedWorkspace();const reports=JSON.parse(a.storage.getItem(REPORT_KEY));reports.startDate='2026-12-01';a.storage.setItem(REPORT_KEY,JSON.stringify(reports));await a.flush();assert.equal(env.revision,0);assert.throws(()=>edit(a,'2026-12-06','t3',57),/read-only/);}finally{env.restore();}});
test('owner browser migration waits for confirmed save before removing unchanged browser data',async()=>{const env=environment();env.owner=true;try{const doc=blank();doc.vis.performance={'2026-12-06':{t3:{value:57,target:58.2}}};localStorage.setItem(REPORT_KEY,JSON.stringify(doc.reports));localStorage.setItem(VIS_KEY,JSON.stringify(doc.vis));const a=await openSharedWorkspace();assert(localStorage.getItem(VIS_KEY));assert.equal(a.dirty,true);await a.flush();assert.equal(savedValue(env,'2026-12-06','t3'),57);assert.equal(localStorage.getItem(VIS_KEY),null);}finally{env.restore();}});
test('failed migration retains the earlier browser copy',async()=>{const env=environment();env.owner=true;try{const doc=blank();doc.vis.performance={'2026-12-06':{tsdb:{value:3,assumed:false}}};localStorage.setItem(REPORT_KEY,JSON.stringify(doc.reports));localStorage.setItem(VIS_KEY,JSON.stringify(doc.vis));const a=await openSharedWorkspace();env.failNetwork=true;await assert.rejects(a.flush(),/Connection lost/);assert(localStorage.getItem(VIS_KEY));assert.equal(a.dirty,true);env.failNetwork=false;await a.flush();}finally{env.restore();}});
test('backup import merges new dates and retains existing shared performance',async()=>{const env=environment();try{const a=await openSharedWorkspace();a.bind({onUpdate(){},showDialog(){},closeDialog(){},toast(){}});edit(a,'2026-12-06','t3',57);await a.flush();const backup=blank();backup.vis.performance={'2026-12-07':{tsdb:{value:3,assumed:false}}};assert.equal(await a.importBackup(backup),true);assert.equal(savedValue(env,'2026-12-06','t3'),57);assert.equal(savedValue(env,'2026-12-07','tsdb'),3);}finally{env.restore();}});
