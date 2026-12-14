import{mkdirSync,writeFileSync}from'node:fs';
import{LNER_LOGO_URI,NR_LOGO_URI}from'../dist/brand-assets.js';
mkdirSync('dist/brand',{recursive:true});
for(const[name,uri]of[['lner',LNER_LOGO_URI],['network-rail',NR_LOGO_URI]])writeFileSync('dist/brand/'+name+'.png',Buffer.from(uri.split(',')[1],'base64'));
