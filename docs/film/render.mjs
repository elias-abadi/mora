// node render.mjs stills out/ 1.2 3.4 ...   |   node render.mjs video out.mp4 [fps] [workers]
import {spawn} from 'node:child_process';import fs from 'node:fs';import path from 'node:path';import os from 'node:os';import {pathToFileURL} from 'node:url';
const CH='C:/Program Files/Google/Chrome/Application/chrome.exe';const dir=path.resolve(process.argv[1],'..');
const url=pathToFileURL(path.join(dir,'film.html')).href+'#render';
async function page(port){const prof=fs.mkdtempSync(path.join(os.tmpdir(),'film-'));
  const p=spawn(CH,['--headless=new',`--remote-debugging-port=${port}`,`--user-data-dir=${prof}`,'--no-first-run','--force-color-profile=srgb','--hide-scrollbars',url],{stdio:'ignore'});
  let ws;for(let i=0;i<100;i++){try{const l=await(await fetch(`http://127.0.0.1:${port}/json`)).json();ws=l.find(x=>x.type==='page')?.webSocketDebuggerUrl;if(ws)break;}catch{}await new Promise(r=>setTimeout(r,100));}
  const s=new WebSocket(ws);await new Promise(r=>s.onopen=r);let id=0;const w=new Map();s.onmessage=m=>{const d=JSON.parse(m.data);if(d.id){w.get(d.id)(d);w.delete(d.id);}};
  const send=(method,params={})=>new Promise(r=>{w.set(++id,r);s.send(JSON.stringify({id,method,params}));});
  const ev=async e=>{const r=await send('Runtime.evaluate',{expression:e,awaitPromise:true,returnByValue:true});if(r.result?.exceptionDetails)throw Error(JSON.stringify(r.result.exceptionDetails.exception?.description||r.result.exceptionDetails));return r.result.result.value;};
  for(let i=0;i<50&&!(await ev('typeof grab==="function"'));i++)await new Promise(r=>setTimeout(r,100));
  await ev('document.fonts.ready.then(()=>1)');
  return{ev,close:async()=>{await send('Browser.close').catch(()=>{});p.kill();}};}
const [mode,dst,...rest]=process.argv.slice(2);
if(mode==='stills'){fs.mkdirSync(dst,{recursive:true});const p=await page(9333);for(const t of rest)fs.writeFileSync(path.join(dst,`f_${String((+t).toFixed(2)).padStart(5,'0')}.png`),Buffer.from(await p.ev(`grab(${t})`),'base64'));
  fs.writeFileSync(path.join(dir,'events.json'),await p.ev('JSON.stringify(EVENTS)'));await p.close();}
else{const fps=+(rest[0]||60),N=+(rest[1]||6),frames=60*fps;const per=Math.ceil(frames/N);
  await Promise.all([...Array(N).keys()].map(async k=>{const p=await page(9340+k);
    const f=spawn('ffmpeg',['-y','-loglevel','error','-f','image2pipe','-c:v','png','-r',fps,'-i','-','-c:v','libx264','-preset','veryfast','-qp','0','-pix_fmt','yuv444p',`${dst}.part${k}.mp4`],{stdio:['pipe','inherit','inherit']});
    for(let i=k*per;i<Math.min(frames,(k+1)*per);i++){const b=Buffer.from(await p.ev(`grab(${i/fps})`),'base64');if(!f.stdin.write(b))await new Promise(r=>f.stdin.once('drain',r));}
    f.stdin.end();await new Promise(r=>f.on('close',r));await p.close();}));
  fs.writeFileSync(`${dst}.txt`,[...Array(N).keys()].map(k=>`file '${path.basename(dst)}.part${k}.mp4'`).join('\n'));}
process.exit(0);
