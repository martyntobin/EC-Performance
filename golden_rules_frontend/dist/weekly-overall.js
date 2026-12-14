export const DEFAULT_OVERALL_RULES={greenWithAmber:'Green',greenWithRed:'Amber',amberWithRed:'Amber'};
export const OVERALL_CHOICES={greenWithAmber:['Green','Amber'],greenWithRed:['Amber','Red'],amberWithRed:['Amber','Red']};
export function resolveOverall(input={}){const out={...DEFAULT_OVERALL_RULES};for(const [key,values]of Object.entries(OVERALL_CHOICES))if(values.includes(input?.[key]))out[key]=input[key];return out;}
export function combinedWeekly(actual,leading,input={}){
 const rules=resolveOverall(input),a=actual?.rag||'Not assessed',l=leading?.rag||'Not assessed',complete=!!actual?.complete&&!!leading?.complete;let rag='Not assessed',basis='';
 if(a==='Red'){rag='Red';basis='Red actual performance keeps the overall week Red.';}
 else if(a==='Amber'){rag=l==='Red'?rules.amberWithRed:'Amber';basis=l==='Red'?`Actual performance is Amber with Red leading indicators; the selected combination rule gives ${rag}.`:'Actual performance is Amber.';}
 else if(a==='Green'&&l!=='Not assessed'){rag=l==='Red'?rules.greenWithRed:l==='Amber'?rules.greenWithAmber:'Green';basis=`Actual performance is Green with ${l} leading indicators; the selected combination rule gives ${rag}.`;}
 else basis=a==='Not assessed'?'Verified T-3 and cancellation evidence is needed to assess overall weekly performance.':'Leading indicator evidence is needed to combine the weekly ratings.';
 if(rag==='Green'&&!complete){rag='Not assessed';basis='The available results are favourable, but incomplete actual / leading evidence prevents an overall Green.';}
 return{rag,complete,actual,leading,reason:`Actual performance: ${a}. Leading indicators: ${l}. ${basis}`};
}
