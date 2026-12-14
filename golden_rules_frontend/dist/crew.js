const numberValue=s=>/^\d+$/.test(s)?Number(s):['zero','one','two','three','four','five','six','seven','eight','nine','ten'].indexOf(s.toLowerCase());
const unit='(?:diagrams?|turns?|shifts?|duties)',bad='(?:uncovered|outstanding|unfilled|vacant|not covered)',num='(\\d+|zero|one|two|three|four|five|six|seven|eight|nine|ten)';
const adverse=new RegExp('\\b'+bad+'\\b|\\bexcept\\b','i');
const clear=/\ball (?:diagrams|turns|shifts|duties) (?:are )?covered\b|\bfully (?:covered|staffed)\b|\bno (?:diagrams?\s+)?(?:uncovered|outstanding|unfilled)\b/i;
const clearPhrase=/\ball (?:diagrams|turns|shifts|duties) (?:are )?covered\b|\bfully (?:covered|staffed)\b|\bno (?:diagrams?\s+)?(?:uncovered|outstanding|unfilled)(?:\s+diagrams?)?\b/gi;
export function crewReading(input){
 const text=String(input||'').replace(/[–—]/g,'-').trim();
 const unknown=reason=>({count:null,identifiers:[],reason});
 if(!text)return unknown('No crew cover statement');
 // An identifier such as LDD1044 or EWD42 is one diagram. Its digits and shift times are never quantities.
 const quantityText=text.replace(/\b[A-Z]{2,5}\s*\d{1,4}\b/g,' [diagram] ').replace(/\b[1-9][A-Z]\d{2}\b/gi,' [train] ').replace(/\b\d{1,2}:\d{2}\b/g,' [time] ');
 const patterns=[
  new RegExp('(?<![a-z0-9])'+num+'\\s+(?:(?:driver|tm|cx|crew)\\s+)?'+unit+'\\s+(?:(?:remain|are|is)\\s+)?'+bad+'\\b','gi'),
  new RegExp('(?<![a-z0-9])'+num+'\\s+(?:(?:driver|tm|cx|crew)\\s+)?'+bad+'\\s+'+unit+'\\b','gi'),
  new RegExp('\\b'+bad+'\\s*(?:count|total)\\s*[:=-]?\\s*'+num+'(?![a-z0-9])','gi'),
  new RegExp('\\bexcept\\s+'+num+'\\s+'+unit+'\\b','gi'),
  /\bexcept\s+(zero|one|two|three|four|five|six|seven|eight|nine|ten)\b/gi,
 ];
 const counts=new Map();for(const re of patterns)for(const m of quantityText.matchAll(re)){const position=m.index+m[0].indexOf(m[1]);counts.set(position,numberValue(m[1]));}
 if(counts.size===1){const count=[...counts.values()][0];return{count,identifiers:[],reason:`${count} explicitly stated uncovered diagram${count===1?'':'s'}`};}
 if(counts.size>1)return unknown('Several quantity statements need review; they may describe the same diagrams');
 const parts=text.split(/[\n;]+|[.!?](?!\d)/).map(s=>s.trim()).filter(Boolean),ids=new Set();let unresolved=false;
 for(const part of parts){const remaining=part.replace(clearPhrase,'');if(!adverse.test(remaining))continue;
  const diagramIds=[...remaining.matchAll(/\b([A-Z]{2,5})\s*(\d{1,4})(?![\d:])\b/g)].filter(m=>!['AT','TO','IN','OF','BY','FROM','UNTIL','AFTER','BEFORE'].includes(m[1])).map(m=>m[1]+m[2]);
  const numbered=[...remaining.matchAll(/\b(?:diagram|turn|shift|duty)\s*(?:no\.?|number|id|#)?\s*(\d{1,4})(?![\d:])\b/gi)].map(m=>'Diagram '+m[1]);
  // Mixed covered/uncovered identifiers in one clause are ambiguous; do not assign all of them to the gap.
  if(/\bcovered\b/i.test(remaining.replace(/\bnot covered\b/gi,''))||!diagramIds.length&&!numbered.length){unresolved=true;continue;}
  for(const id of [...diagramIds,...numbered])ids.add(id);
 }
 if(unresolved)return unknown('Uncovered cover is reported, but its diagram count needs review');
 if(ids.size)return{count:ids.size,identifiers:[...ids],reason:`${ids.size} distinct uncovered diagram${ids.size===1?'':'s'}: ${[...ids].join(', ')}`};
 if(clear.test(text))return{count:0,identifiers:[],reason:'All diagrams covered'};
 return unknown('Cover wording needs review');
}
export const crewGaps=text=>crewReading(text).count;
