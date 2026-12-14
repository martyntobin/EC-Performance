export const DEFAULT_WEATHER_RULES={windAmber:40,windRed:60,coldAmber:0,coldRed:-3,scotlandWeight:10};
const normal=s=>String(s||'').replace(/[−–—]/g,'-').replace(/\s+/g,' ').trim();
function isNegated(text,index){const before=text.slice(Math.max(0,index-65),index).toLowerCase().split(/\b(?:but|however|although)\b/).at(-1);return/\b(?:no|without|not expecting|not expected|unlikely|no risk of)\b[^.!?;]{0,45}$/.test(before);}
const negatedAfter=(text,index,length)=>/^\s*(?:(?:is|are|was|were)\s+)?(?:not (?:expected|forecast|likely)|unlikely|ruled out)\b/i.test(text.slice(index+length,index+length+45));
const present=(text,re)=>[...text.matchAll(new RegExp(re.source,re.flags.includes('g')?re.flags:re.flags+'g'))].find(m=>!isNegated(text,m.index)&&!negatedAfter(text,m.index,m[0].length));
export function assessWeather(input,rules=DEFAULT_WEATHER_RULES,minimum=null){const text=normal(input),r={...DEFAULT_WEATHER_RULES,...rules},triggers=[];if(!text||/^(?:not (?:available|received|supplied)|no (?:forecast|report)(?: available)?|update awaited|awaiting forecast)\.?$/i.test(text))return{rag:'Not assessed',reason:'Weather forecast unavailable',triggers};
 const add=(rag,reason)=>triggers.push({rag,reason});let winds=[];
 for(const m of text.matchAll(/\b(\d+(?:\.\d+)?)\s*(?:(?:-|to)\s*(\d+(?:\.\d+)?))?\s*(mph|knots?|km\/?h|kph)\b/gi)){const context=text.slice(Math.max(0,m.index-80),m.index);if(!/wind|gust|gale/i.test(context)||isNegated(text,m.index)||negatedAfter(text,m.index,m[0].length))continue;let n=Math.max(Number(m[1]),Number(m[2]||m[1]));if(/^knot/i.test(m[3]))n*=1.15078;else if(/kph|km/i.test(m[3]))n/=1.60934;winds.push({value:n,exclusive:/\b(?:below|under|less than)\s*$/i.test(context)});}
 const peak=winds.sort((a,b)=>b.value-a.value||Number(a.exclusive)-Number(b.exclusive))[0],wind=peak?Math.round(peak.value*10)/10:null,windAt=limit=>peak&&(peak.value>limit||peak.value===limit&&!peak.exclusive),windLabel=peak?.exclusive?`below ${wind}`:`${wind}`;if(windAt(r.windRed))add('Red',`Wind/gusts ${windLabel} mph: ${r.windRed} mph Red trigger; debris and overhead-line risk`);else if(windAt(r.windAmber))add('Amber',`Wind/gusts ${windLabel} mph: ${r.windAmber} mph Amber trigger; monitor debris / overhead-line risk`);
 let temps=Number.isFinite(minimum)?[{value:minimum,exclusive:false}]:[];const ranges=[...text.matchAll(/(-?\d+(?:\.\d+)?)\s*(?:to|-)\s*(-?\d+(?:\.\d+)?)\s*(?:°|o)?\s*C\b/gi)];for(const m of ranges)temps.push({value:Math.min(Number(m[1]),Number(m[2])),exclusive:false});const remainder=text.replace(/(-?\d+(?:\.\d+)?)\s*(?:to|-)\s*(-?\d+(?:\.\d+)?)\s*(?:°|o)?\s*C\b/gi,' ');for(const m of remainder.matchAll(/(?<![\d.])(-?\d+(?:\.\d+)?)\s*(?:°|o)?\s*C\b/gi))temps.push({value:Number(m[1]),exclusive:/\b(?:above|over|greater than)\s*$/i.test(remainder.slice(Math.max(0,m.index-30),m.index))});
 const coldest=temps.sort((a,b)=>a.value-b.value||Number(a.exclusive)-Number(b.exclusive))[0],low=coldest?.value??null,coldAt=limit=>coldest&&(low<limit||low===limit&&!coldest.exclusive),coldLabel=coldest?.exclusive?`above ${low}`:`${low}`;if(coldAt(r.coldRed))add('Red',`Temperature ${coldLabel}°C: ${r.coldRed}°C Red trigger; significant icing / points risk`);else if(coldAt(r.coldAmber))add('Amber',`Temperature ${coldLabel}°C: ${r.coldAmber}°C Amber trigger; frost / icing risk`);
 const hazards=[
 ['Red',/\bred\s+(?:weather\s+)?warning\b/i,'Red weather warning reported: likely service disruption'],
 ['Amber',/\b(?:amber|yellow)\s+(?:weather\s+)?warning\b/i,'Weather warning reported: review service mitigations'],
 ['Red',/\b(?:severe|extreme)\s+(?:icing|ice|snow|flooding|cold|frost)\b|\b(?:widespread|significant)\s+(?:icing|ice|snow|flooding)\b/i,'Severe ice/snow/flooding forecast: likely service disruption'],
 ['Red',/\bfreezing rain\b/i,'Freezing rain forecast: ice on trains, overhead wires and points'],
 ['Red',/\b(?:severe|violent)\s+storms?\b|\bstorm[- ]force\b|\bhurricane\b/i,'Severe storm forecast: debris / overhead-line disruption risk'],
 ['Red',/\b(?:heavy|drifting|deep)\s+snow\b|\bblizzards?\b/i,'Heavy / drifting snow forecast: blocked lines and points risk'],
 ['Red',/\b(?:flash flooding|flood warnings?)\b/i,'Flooding forecast: risk of blocked or restricted lines'],
 ['Red',/\b(?:lines? (?:blocked|closed)|services? (?:suspended|cancelled)|(?:blanket )?speed restrictions?)\b/i,'Forecast reports weather-related service restrictions'],
 ['Amber',/\b(?:frost|icy|ice|icing|freezing|snow|sleet|wintry|cold)\b/i,'Frost/ice/snow forecast: adhesion and equipment risk'],
 ['Amber',/\b(?:high|strong|gale[- ]force)\s+winds?\b|\bgales?\b|\bstorms?\b|\bthunderstorms?\b/i,'Strong winds / storms forecast: debris and overhead-line risk'],
 ['Amber',/\b(?:heavy|torrential|prolonged)\s+rain\b|\bflood(?:ing)?\b/i,'Heavy rain / flood risk forecast: monitor drainage and lineside assets'],
 ['Red',/\b(?:extreme heat|heatwave)\b/i,'Extreme heat forecast: track and overhead-line risk'],
 ['Amber',/\b(?:hot weather|very hot|high temperatures)\b/i,'Hot weather forecast: monitor track and overhead-line risk'],
 ['Amber',/\b(?:dense|freezing)\s+fog\b/i,'Dense / freezing fog forecast: visibility and icing risk'],
 ];for(const[rag,re,reason]of hazards)if(present(text,re))add(rag,reason);
 const red=triggers.find(t=>t.rag==='Red'),amber=triggers.find(t=>t.rag==='Amber');if(red||amber)return{rag:red?'Red':'Amber',reason:(red||amber).reason,triggers,wind,minimum:low};if(/\b(?:unavailable|awaited|not received|no forecast)\b/i.test(text))return{rag:'Not assessed',reason:'Forecast has gaps; no complete weather assessment',triggers};return{rag:'Green',reason:'Reported forecast benign; no service-impact triggers detected',triggers,wind,minimum:low};}

// Service exposure affects the combined route score, never the regional hazard rating.
export function weightWeather(scores,rules=DEFAULT_WEATHER_RULES){
 const supplied=rules.scotlandWeight,scotlandWeight=typeof supplied==='number'&&Number.isFinite(supplied)&&supplied>=0&&supplied<=100?supplied:10,coreWeight=100-scotlandWeight;
 const severity={Green:0,Amber:1,Red:2},worst=items=>items.filter(x=>x.rag in severity).sort((a,b)=>severity[b.rag]-severity[a.rag])[0];
 const core=scores.filter(x=>!/scotland/i.test(x.region)),scotland=scores.filter(x=>/scotland/i.test(x.region));
 const groups=[{name:'LNE / East Coast',items:core,weight:coreWeight},{name:'Scotland',items:scotland,weight:scotlandWeight}].filter(g=>g.weight>0).map(g=>({...g,worst:worst(g.items),complete:g.items.length>0&&g.items.every(x=>x.rag in severity)}));
 const complete=groups.every(g=>g.complete),assessed=groups.filter(g=>g.worst).length,index=groups.reduce((sum,g)=>sum+(g.worst?severity[g.worst.rag]*g.weight/100:0),0),severe=groups.some(g=>g.worst?.rag==='Red');
 let rag=index>=1.5?'Red':index>=.5||severe?'Amber':complete?'Green':'Not assessed';
 const primary=groups.filter(g=>g.worst).sort((a,b)=>b.weight-a.weight)[0],severeGroup=groups.filter(g=>g.worst?.rag==='Red').sort((a,b)=>b.weight-a.weight)[0];
 let reason=groups.map(g=>`${g.name} ${g.worst?.rag||'not assessed'} (${g.weight}%)`).join(' · ');
 if(rag==='Amber'&&primary?.worst.rag==='Green'&&severeGroup)reason+=`. Severe ${severeGroup.name} risk retained as Amber: ${severeGroup.worst.reason}`;
 else if(rag==='Red'||rag==='Amber')reason+=primary?`. ${primary.worst.reason}`:'';
 else if(rag==='Green')reason+='. Main-route forecast benign; limited-exposure regional warnings stay visible in detail.';
 else reason+='. Missing regional evidence prevents a Green score.';
 const weatherRisks=scores.map(s=>({...s,weight:/scotland/i.test(s.region)?scotlandWeight:coreWeight})).sort((a,b)=>b.weight-a.weight);
 return{rag,complete,assessed,total:groups.length,reason,weatherRisks,weightedIndex:Math.round(index*1000)/1000,serviceWeights:{core:coreWeight,scotland:scotlandWeight}};
}
