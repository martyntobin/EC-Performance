import {actualResultsIndex,validDate} from './extract.js?v=20261214-weekly1';
const clean=value=>String(value||'').replace(/\s+/g,' ').trim();
const none=/^(?:none(?: reported| to report)?|nil|n\/a|nothing(?: to report)?|no (?:(?:significant|notable|reported|major) )?(?:(?:internal|external) )?(?:incidents?|events?|issues?)(?: reported)?)[.!]?$/i;
function excerpt(text,length){if(text.length<=length)return text;let end=text.lastIndexOf(' ',length-1);if(end<length*.65)end=length-1;return text.slice(0,end).trimEnd()+'…';}
export function summariseEvents(raw,{limit=3,length=190}={}){
 if(raw===null||raw===undefined)return{state:'missing',items:[],more:0};
 const text=String(raw).replace(/\r\n?/g,'\n').trim();
 if(!text||none.test(clean(text)))return{state:'clear',items:[],more:0};
 const parts=text.split(/\n[\t ]*\n|(?:^|\n)[\t ]*(?:[•·●*–-]|\d+[.)])[\t ]+/).map(clean).filter(Boolean).filter(s=>!none.test(s));
 const seen=new Set(),items=parts.filter(s=>{const key=s.toLowerCase();if(seen.has(key))return false;seen.add(key);return true;});
 return{state:items.length?'events':'clear',items:items.slice(0,limit).map(s=>excerpt(s,length)),more:Math.max(0,items.length-limit)};
}
export function eventsForDay(reports,date){
 const report=validDate(date)?actualResultsIndex(reports).get(date):null;
 if(!report)return{date,available:false,internal:summariseEvents(null),external:summariseEvents(null)};
 const sourceId=report.sourceBySection?.yesterday||report.id||null,source=report.sourceReports?.find(r=>r.id===sourceId)?.source||report.source;
 return{date,available:true,sourceDate:report.reportDate,sourceId,sourceName:source?.name||'LNER daily report',internal:summariseEvents(report.results.internal),external:summariseEvents(report.results.external)};
}
