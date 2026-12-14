import {resolveRules} from './vis-model.js?v=20261214-events1';
import {BACKUP_FORMAT} from './workspace-backup.js?v=20261214-events1';
const copy=value=>value===undefined?undefined:structuredClone(value);
const object=value=>value!==null&&typeof value==='object'&&!Array.isArray(value);
const stable=value=>Array.isArray(value)?value.map(stable):object(value)?Object.fromEntries(Object.keys(value).sort().map(k=>[k,stable(value[k])])):value;
export const same=(a,b)=>JSON.stringify(stable(a))===JSON.stringify(stable(b));
export function toCore(workspace){
 const reports=Object.fromEntries((workspace.reports?.reports||[]).map(r=>[r.id,copy(r)])),ids=new Set(Object.keys(reports)),vis=workspace.vis||{};
 return{reports,chosen:Object.fromEntries(Object.entries(workspace.reports?.chosen||{}).filter(([,id])=>ids.has(id))),rules:resolveRules(vis.rules||{}),reviews:copy(vis.reviews||{}),performance:Object.fromEntries(Object.entries(vis.performance||{}).filter(([,day])=>Object.keys(day).length)),sessions:copy(vis.sessions||{})};
}
export function viewPreferences(workspace){return{startDate:workspace.reports.startDate,category:workspace.reports.category||'resources',view:workspace.vis?.view==='vis'?'vis':'compare'};}
export function withCore(core,prefs){return{format:BACKUP_FORMAT,version:1,reports:{version:2,reports:Object.keys(core.reports).map(id=>copy(core.reports[id])),chosen:copy(core.chosen),startDate:prefs.startDate,category:prefs.category},vis:{version:1,view:prefs.view,rules:copy(core.rules),reviews:copy(core.reviews),performance:copy(core.performance),sessions:copy(core.sessions)}};}
const atomic=path=>path.length===2&&['reports','reviews','sessions'].includes(path[0])||path.length===3&&path[0]==='performance';
export function mergeCore(base,local,remote){
 const conflicts=[];
 function merge(b,l,r,path){
  if(same(l,r))return copy(l);
  if(same(l,b))return copy(r);
  if(same(r,b))return copy(l);
  if(!atomic(path)&&object(l)&&object(r)&&(b===undefined||object(b))){const out={};for(const key of [...new Set([...Object.keys(b||{}),...Object.keys(l),...Object.keys(r)])].sort()){const result=merge(b?.[key],l[key],r[key],[...path,key]);if(result!==undefined)out[key]=result;}return out;}
  conflicts.push({path:[...path],base:copy(b),local:copy(l),remote:copy(r)});return copy(r);
 }
 return{merged:merge(base,local,remote,[]),conflicts};
}
export function setAt(target,path,value){let root=target;for(const key of path.slice(0,-1)){root[key]??={};root=root[key];}if(value===undefined)delete root[path.at(-1)];else root[path.at(-1)]=copy(value);}
export function hasData(workspace){const c=toCore(workspace);return!!Object.keys(c.reports).length||!!Object.keys(c.performance).length||!!Object.keys(c.reviews).length||!same(c.rules,resolveRules());}
export function conflictLabel(path){const names={drivers:'Drivers',managers:'Train Managers',cx:'CX Leaders',tri:'Hitachi / TRM',mom:'MOM cover',azuma:'Azuma',ic225:'IC225',restrictions:'Fleet restrictions',esr:'ESRs',weather:'Weather',t3:'T-3',canc:'Cancellations',tsdb:'TSDB'};if(path[0]==='performance')return(names[path[2]]||path[2])+' · '+path[1];if(path[0]==='reviews'){const[id,date]=path[1].split('|');return(names[id]||id)+' review · '+date;}if(path[0]==='reports')return'Source report · '+path[1].slice(0,12);if(path[0]==='rules')return(names[path[1]]||path[1])+' scoring rule · '+path.slice(2).join(' / ');if(path[0]==='chosen')return'Selected source · '+path[1];return path.join(' · ');}
export function conflictValue(value){if(value===undefined)return'Removed';if(value?.source)return value.source.name||'Report';if(typeof value?.value==='number')return typeof value.target==='number'?`${value.value}% vs ${value.target}% target`:`${value.value} TSDB amendments`;if(value?.rag&&value?.reason)return value.rag+' · '+value.reason;const text=Array.isArray(value)?value.join(', '):typeof value==='string'?value:JSON.stringify(value);return text.length>220?text.slice(0,217)+'…':text;}
