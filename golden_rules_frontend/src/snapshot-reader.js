import{createWorker,PSM}from'tesseract.js';
import{snapshotFromWords,wordsFromTSV,parseSnapshotTable,delimitedRows}from'../dist/tsrdb.js';
export async function readSnapshotFile(file,onProgress=()=>{}){
 if(file.size>20*1024*1024)throw Error('Use a TSRDB image or table smaller than 20 MB.');
 const ext=file.name.split('.').at(-1).toLowerCase();
 if(['png','jpg','jpeg','webp'].includes(ext)){
  const bitmap=await createImageBitmap(file);if(bitmap.width*bitmap.height>20000000){bitmap.close();throw Error('Image is too large. Crop to the TSRDB table, including its header.');}
  const scale=Math.min(2,4000/bitmap.width),canvas=document.createElement('canvas');canvas.width=Math.round(bitmap.width*scale);canvas.height=Math.round(bitmap.height*scale);const ctx=canvas.getContext('2d',{willReadFrequently:true});ctx.fillStyle='white';ctx.fillRect(0,0,canvas.width,canvas.height);ctx.drawImage(bitmap,0,0,canvas.width,canvas.height);bitmap.close();
  // Remove pale table borders and sort icons, retaining the darker text and links.
  const pixels=ctx.getImageData(0,0,canvas.width,canvas.height);for(let i=0;i<pixels.data.length;i+=4){const level=.299*pixels.data[i]+.587*pixels.data[i+1]+.114*pixels.data[i+2],v=level<190?0:255;pixels.data[i]=pixels.data[i+1]=pixels.data[i+2]=v;}ctx.putImageData(pixels,0,0);
  let worker;try{onProgress('Loading local image reader',0);worker=await createWorker('eng',1,{workerPath:new URL('ocr/worker.min.js',location.href).href,corePath:new URL('ocr/core/',location.href).href,langPath:new URL('ocr/lang/',location.href).href,workerBlobURL:false,logger:m=>onProgress(m.status,m.progress||0)});await worker.setParameters({tessedit_pageseg_mode:PSM.SINGLE_BLOCK,preserve_interword_spaces:'1',user_defined_dpi:'200'});const{data}=await worker.recognize(canvas,{}, {text:true,tsv:true});const parsed=snapshotFromWords(wordsFromTSV(data.tsv));return{...parsed,previewURL:URL.createObjectURL(file),ocrText:data.text,name:file.name};}finally{await worker?.terminate();canvas.width=canvas.height=1;}
 }
 const text=await file.text();if(ext==='html'||ext==='htm'){const safe=text.replace(/<(script|style|head)\b[^>]*>[\s\S]*?<\/\1\s*>/gi,'').replace(/<([a-z][a-z0-9]*)\b[^>]*>/gi,(tag,name)=>/^(?:table|thead|tbody|tfoot|tr|td|th|br|p|div)$/i.test(name)?'<'+name+'>':'').replace(/<\/([a-z][a-z0-9]*)\s*>/gi,(tag,name)=>/^(?:table|thead|tbody|tfoot|tr|td|th|br|p|div)$/i.test(name)?'</'+name+'>':'');const doc=new DOMParser().parseFromString(safe,'text/html');for(const table of doc.querySelectorAll('table')){try{return{...parseSnapshotTable([...table.rows].map(row=>[...row.cells].map(c=>c.textContent))),name:file.name};}catch{}}throw Error('No TSRDB table found in the HTML file.');}
 return{...parseSnapshotTable(delimitedRows(text)),name:file.name};
}
