import{copyFileSync}from'node:fs';
copyFileSync(new URL('../node_modules/pdfjs-dist/build/pdf.worker.min.mjs',import.meta.url),new URL('../dist/pdf.worker.min.mjs',import.meta.url));

copyFileSync(new URL('../node_modules/pdfjs-dist/LICENSE',import.meta.url),new URL('../dist/pdfjs-LICENSE.txt',import.meta.url));
