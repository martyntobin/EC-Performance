import {extractReport,validDate} from './extract.js?v=20261214-toolkit1';
import {COMPONENTS,RAGS,resolveRules} from './vis-model.js?v=20261214-toolkit1';
export const REPORT_KEY='golden-rules-email-comparison-v2',VIS_KEY='golden-rules-vis-v1';
export const BACKUP_FORMAT='ec-golden-rules-workspace',MAX_BACKUP_BYTES=25*1024*1024;
const object=x=>x!==null&&typeof x==='object'&&!Array.isArray(x);
const clone=x=>JSON.parse(JSON.stringify(x));
const ids=new Set(COMPONENTS.map(c=>c.id));
export function validateWorkspace(input){
 if(!object(input)||input.format!==BACKUP_FORMAT||input.version!==1)throw Error('Choose a Golden Rules workspace backup (version 1).');
 if(JSON.stringify(input).length>MAX_BACKUP_BYTES)throw Error('The workspace backup exceeds 25 MB.');
 const saved=input.reports;
 if(!object(saved)||saved.version!==2||!Array.isArray(saved.reports)||saved.reports.length>80)throw Error('The backup must contain no more than 80 reports.');
 if(!validDate(saved.startDate))throw Error('The backup review date is invalid.');
 const seen=new Set(),reports=saved.reports.map((r,i)=>{
  if(!object(r)||typeof r.rawText!=='string'||r.rawText.length>=1500000||!object(r.source))throw Error('Report '+(i+1)+' is invalid or too large.');
  const source=Object.fromEntries(['name','subject','sentAt','kind','momRows','nrRestrictionFields','tsrdbSnapshot'].filter(k=>Object.hasOwn(r.source,k)).map(k=>[k,clone(r.source[k])]));
  try{extractReport(r.rawText,source);}catch{throw Error('Report '+(i+1)+' cannot be read. Check the original backup.');}
  const id=typeof r.id==='string'&&r.id.length<=100?r.id:'restored-'+i;
  if(seen.has(id))throw Error('The backup contains duplicate report identifiers.');seen.add(id);
  return{id,rawText:r.rawText,source};
 });
 const chosen=Object.fromEntries(Object.entries(object(saved.chosen)?saved.chosen:{}).filter(([k,v])=>k.length<=100&&typeof v==='string'&&seen.has(v)));
 const reportState={version:2,reports,startDate:saved.startDate,category:['resources','fleet','infrastructure','results','tsrdb','all'].includes(saved.category)?saved.category:'resources',chosen};
 const old=object(input.vis)&&input.vis.version===1?input.vis:{},performance={},reviews={};
 for(const[date,entries]of Object.entries(object(old.performance)?old.performance:{})){
  if(!validDate(date)||!object(entries))throw Error('A manual performance date is invalid.');
  const day={};for(const id of['t3','canc','tsdb'])if(Object.hasOwn(entries,id)){
   const e=entries[id];if(!object(e)||!Number.isFinite(e.value)||e.value<0||(id==='tsdb'?!Number.isInteger(e.value)||e.value>100000:e.value>100||!Number.isFinite(e.target)||e.target<0||e.target>100))throw Error('A manual '+id.toUpperCase()+' entry is invalid.');
   day[id]={value:e.value,...(id==='tsdb'?{assumed:!!e.assumed}:{target:e.target}),enteredAt:String(e.enteredAt||'').slice(0,40)};
  }performance[date]=day;
 }
 for(const[key,e]of Object.entries(object(old.reviews)?old.reviews:{})){
  const [id,date]=key.split('|');if(!ids.has(id))continue;
  if(!validDate(date)||!object(e)||!RAGS.includes(e.rag)||typeof e.reason!=='string'||e.reason.length>180||typeof e.basis!=='string'||e.basis.length>100)throw Error('A reviewed score is invalid.');
  reviews[key]={rag:e.rag,reason:e.reason,basis:e.basis};
 }
 const visState={version:1,view:old.view==='vis'?'vis':'compare',rules:resolveRules(object(old.rules)?old.rules:{}),performance,reviews,sessions:object(old.sessions)?clone(old.sessions):{}};
 return{format:BACKUP_FORMAT,version:1,exportedAt:String(input.exportedAt||''),reports:reportState,vis:visState};
}
export function makeWorkspace(storage){
 const saved=JSON.parse(storage.getItem(REPORT_KEY)||'null'),vis=JSON.parse(storage.getItem(VIS_KEY)||'null');
 return validateWorkspace({format:BACKUP_FORMAT,version:1,exportedAt:new Date().toISOString(),reports:saved||{version:2,reports:[],startDate:new Date().toISOString().slice(0,10)},vis:vis||{version:1}});
}
export function restoreWorkspace(storage,input){
 const backup=validateWorkspace(input),before=[storage.getItem(REPORT_KEY),storage.getItem(VIS_KEY)];
 try{storage.setItem(REPORT_KEY,JSON.stringify(backup.reports));storage.setItem(VIS_KEY,JSON.stringify(backup.vis));}
 catch(error){for(const[key,value]of[[REPORT_KEY,before[0]],[VIS_KEY,before[1]]]){if(value===null)storage.removeItem(key);else storage.setItem(key,value);}throw Error('The backup could not fit in browser storage. Your existing workspace was kept.');}
 return backup;
}
