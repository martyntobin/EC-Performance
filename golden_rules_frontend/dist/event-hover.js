import {eventsForDay} from './event-summary.js?v=20261214-events1';
import {dayLabel,dateLabel,validDate} from './extract.js?v=20261214-weekly1';
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export function createEventHover(){
 const tip=document.createElement('aside');tip.id='day-events-tooltip';tip.className='event-tooltip';tip.setAttribute('role','tooltip');tip.hidden=true;document.body.append(tip);
 let reports=[],anchor=null,described=null,previousDescription=null,openTimer,closeTimer,keyboard=false;
 const target=element=>element instanceof Element?element.closest('[data-event-day]'):null;
 function hide(){clearTimeout(openTimer);clearTimeout(closeTimer);tip.hidden=true;if(described){if(previousDescription===null)described.removeAttribute('aria-describedby');else described.setAttribute('aria-describedby',previousDescription);}anchor=described=null;previousDescription=null;keyboard=false;}
 function position(){if(!anchor?.isConnected)return hide();const rect=anchor.getBoundingClientRect(),width=tip.offsetWidth,height=tip.offsetHeight,gap=10,space=window.innerHeight-rect.bottom;let top=space>=height+gap?rect.bottom+gap:rect.top-height-gap;tip.style.left=Math.max(12,Math.min(window.innerWidth-width-12,rect.left+(rect.width-width)/2))+'px';tip.style.top=Math.max(12,Math.min(window.innerHeight-height-12,top))+'px';}
 function section(label,value){return`<section><h3>${label}</h3>${value.items.length?`<ul>${value.items.map(s=>`<li>${esc(s)}</li>`).join('')}</ul>`:`<p class="event-empty">${value.state==='missing'?'Section not found in the source report.':'No '+label.toLowerCase()+' events listed.'}</p>`}${value.more?`<p class="event-more">${value.more} more item${value.more===1?'':'s'} in the source report.</p>`:''}</section>`;}
 function open(el,focusTarget){if(!el.isConnected||!validDate(el.dataset.eventDay))return;hide();anchor=el;keyboard=!!focusTarget;const day=eventsForDay(reports,el.dataset.eventDay),context=el.dataset.eventContext||'',summary=context.length>180?context.slice(0,177)+'…':context;
  tip.innerHTML=`<header><strong>Events · ${esc(dayLabel(day.date))}</strong><span>${esc(dateLabel(day.date))}</span></header>${summary?`<p class="event-context">${esc(summary)}</p>`:''}${day.available?`<div class="event-columns">${section('Internal',day.internal)}${section('External',day.external)}</div><p class="event-source">Reported in ${esc(dayLabel(day.sourceDate))} email · ${esc(day.sourceName)}</p>`:'<p class="event-unavailable">No dated results email loaded for this actual day. Events are taken from “What Happened Yesterday”, normally in the following day’s email.</p>'}`;
  described=focusTarget||el.querySelector('button')||el;previousDescription=described.getAttribute('aria-describedby');described.setAttribute('aria-describedby',[previousDescription,tip.id].filter(Boolean).join(' '));tip.hidden=false;position();
 }
 function laterHide(){clearTimeout(closeTimer);closeTimer=setTimeout(hide,160);}
 document.addEventListener('mouseover',event=>{if(tip.contains(event.target)){clearTimeout(closeTimer);return;}const el=target(event.target);if(el===target(event.relatedTarget))return;clearTimeout(openTimer);if(!el){if(anchor)laterHide();return;}clearTimeout(closeTimer);if(anchor===el)return;hide();openTimer=setTimeout(()=>open(el),300);});
 document.addEventListener('mouseout',event=>{if(tip.contains(event.relatedTarget)||anchor?.contains(event.relatedTarget))return;if(target(event.target)||tip.contains(event.target)){clearTimeout(openTimer);laterHide();}});
 document.addEventListener('focusin',event=>{const el=target(event.target);if(el)open(el,event.target);else if(!tip.contains(event.target))hide();});
 document.addEventListener('focusout',event=>{if(anchor&&!anchor.contains(event.relatedTarget)&&!tip.contains(event.relatedTarget))laterHide();});
 document.addEventListener('keydown',event=>{if(event.key==='Escape')hide();});document.addEventListener('click',hide,true);
 window.addEventListener('resize',()=>{if(!tip.hidden)position();});document.addEventListener('scroll',event=>{if(tip.hidden||tip.contains(event.target))return;if(keyboard&&anchor?.contains(document.activeElement))requestAnimationFrame(position);else hide();},true);
 return{update(next){hide();reports=next;},hide};
}
