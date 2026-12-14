import MsgReaderModule from '@kenjiuno/msgreader';
import PostalMime from 'postal-mime';
const MsgReader=MsgReaderModule.default||MsgReaderModule;
const entities={nbsp:' ',amp:'&',lt:'<',gt:'>',quot:'"',apos:"'",rsquo:'’',lsquo:'‘',ndash:'–',mdash:'—',pound:'£',bull:'•',hellip:'…',deg:'°'};
function redColourTag(tag){const values=[...tag.matchAll(/(?:color|bgcolor)\s*(?:=|:)\s*["']?\s*(#[a-f0-9]{3,6}\b|red\b|rgb\([^)]*\))/gi)].map(m=>m[1]);return values.some(v=>{if(/^red$/i.test(v))return true;let rgb;if(v[0]==='#'){const hex=v.length===4?v.slice(1).split('').map(c=>c+c).join(''):v.slice(1);if(hex.length!==6)return false;rgb=[0,2,4].map(i=>parseInt(hex.slice(i,i+2),16));}else rgb=v.match(/[\d.]+/g)?.slice(0,3).map(Number);return rgb?.length===3&&rgb[0]>=150&&rgb[0]>rgb[1]*1.2&&rgb[0]>rgb[2]*1.1;});}
function retainFitterRed(html){let recent='',tables=[],rows=[],out='';for(const token of String(html).split(/(<[^>]+>)/g)){if(!token)continue;if(token[0]!=='<'){recent=(recent+token.replace(/&nbsp;/gi,' ')).slice(-1200);out+=token;continue;}if(/^<table\b/i.test(token)){const parent=tables.at(-1),fitter=!!parent?.fitter||/(?:Hitachi|Northern)\s+Fitter[\s\S]{0,180}Availability\s*:?\s*$/i.test(recent);tables.push({fitter,red:fitter&&redColourTag(token)});}if(/^<tr\b/i.test(token))rows.push({fitter:!!tables.at(-1)?.fitter,red:!!tables.at(-1)?.red});if(tables.at(-1)?.fitter&&redColourTag(token)&&rows.length)rows.at(-1).red=true;if(/^<\/tr\s*>/i.test(token)){const row=rows.pop();if(row?.fitter&&row.red)out+=' [SOURCE RED]';}out+=token;if(/^<\/table\s*>/i.test(token))tables.pop();}return out;}
export function htmlToText(html){const content=String(html).replace(/<!--[\s\S]*?-->/g,'').replace(/<(script|style|head)\b[^>]*>[\s\S]*?<\/\1\s*>/gi,'');return retainFitterRed(content).replace(/<\/(?:td|th)\s*>/gi,'\t').replace(/<\/(?:tr|p|div|li|h[1-6]|table)\s*>|<br\s*\/?\s*>/gi,'\n').replace(/<[^>]*>/g,'').replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi,(all,key)=>{if(key[0]==='#'){const n=key[1]?.toLowerCase()==='x'?parseInt(key.slice(2),16):parseInt(key.slice(1),10);return Number.isFinite(n)&&n>0&&n<=0x10ffff?String.fromCodePoint(n):all;}return entities[key.toLowerCase()]??all;}).replace(/\r\n?/g,'\n').replace(/[ \t]+\n/g,'\n').replace(/\n{3,}/g,'\n\n').trim();}
const decodedText=buffer=>{const b=new Uint8Array(buffer);if(b[0]===0xff&&b[1]===0xfe)return new TextDecoder('utf-16le').decode(b);if(b[0]===0xfe&&b[1]===0xff)return new TextDecoder('utf-16be').decode(b);return new TextDecoder('utf-8').decode(b);};
function dateHeader(headers){const raw=headers?.match(/^Date:\s*(.+)$/mi)?.[1];return raw&&Number.isFinite(Date.parse(raw))?new Date(raw).toISOString():'';}
export async function readEmailFile(file){
 if(file.size>25*1024*1024)throw Error('File exceeds 25 MB. Save the report email without large attachments, or paste its text.');
 const extension=file.name.split('.').at(-1).toLowerCase(),data=await file.arrayBuffer();let text='',subject='',sentAt='';
 if(extension==='msg'){
  let info;try{info=new MsgReader(data).getFileData();}catch{throw Error('This Outlook file could not be read. Save it as .eml, or paste the email contents.');}
  if(info.error)throw Error('This Outlook message is damaged or protected. Save as .eml, or paste the email contents.');
  text=info.bodyHtml?htmlToText(info.bodyHtml):info.html?htmlToText(decodedText(info.html)):info.body?.trim()?info.body:'';subject=info.subject||'';sentAt=dateHeader(info.headers);
 }else if(extension==='eml'){
  let mail;try{mail=await PostalMime.parse(data);}catch{throw Error('This email file could not be decoded. Paste the email contents instead.');}
  // HTML tables preserve column boundaries better than generated plain-text alternatives.
  text=mail.html?htmlToText(mail.html):mail.text||'';subject=mail.subject||'';sentAt=mail.date||'';
 }else if(['txt','text','html','htm'].includes(extension)){
  const raw=decodedText(data);text=['html','htm'].includes(extension)||/<(?:html|body|table)\b/i.test(raw)?htmlToText(raw):raw;
 }else throw Error('Use Outlook .msg, .eml, .txt or .html files, or paste the email contents.');
 text=text.replace(/\u0000/g,'');
 if(!text.trim())throw Error('No readable message body was found. Paste the email contents instead.');
 return{text,meta:{name:file.name,subject,sentAt}};
}
