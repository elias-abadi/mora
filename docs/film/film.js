'use strict';
// The whole film is a pure function of time: draw(t). No state between frames.
const W=1920,H=1080,DUR=60;
const cv=document.getElementById('c'),g=cv.getContext('2d',{alpha:false});
const INK='#101012',PAPER='#EFEEF3',ONINK='#F3F2F6',ONPAPER='#17171A',GREEN='#30D158',
      DIMI='#85848C',DIMP='#74737B';
const FONT='"Segoe UI Variable Display","Segoe UI",sans-serif';
const EV=[]; // sound events, collected once
const ev=(t,k,v=1)=>EV.push({t:+t.toFixed(4),k,v});

// ---------- maths
const clamp=(x,a=0,b=1)=>Math.max(a,Math.min(b,x));
const seg=(t,a,b)=>clamp((t-a)/(b-a));
const mix=(a,b,p)=>a+(b-a)*p;
const out=p=>1-Math.pow(1-p,4);
const io=p=>p<.5?8*p**4:1-8*(1-p)**4;
const inn=p=>p*p*p;
const spring=(t,f=2.6,d=.62)=>{if(t<=0)return 0;const w=2*Math.PI*f,wd=w*Math.sqrt(1-d*d);
  return 1-Math.exp(-d*w*t)*(Math.cos(wd*t)+d*w/wd*Math.sin(wd*t));};
const rnd=i=>{const x=Math.sin(i*127.1+11.7)*43758.5453;return x-Math.floor(x);};

// ---------- drawing
const font=(s,w=500)=>`${w} ${s}px ${FONT}`;
function setf(s,w=500,ls=0){g.font=font(s,w);g.letterSpacing=ls+'px';}
const cache=new Map();
function tw(str,s,w=500,ls=0){const k=str+'|'+s+'|'+w+'|'+ls;let v=cache.get(k);
  if(v===undefined){setf(s,w,ls);v=g.measureText(str).width;cache.set(k,v);}return v;}
function text(str,x,y,s,{w=500,c=ONINK,a=1,al='left',ls=0}={}){if(a<=0)return;
  setf(s,w,ls);g.textAlign=al;g.fillStyle=c;g.globalAlpha=clamp(a);g.fillText(str,x,y);g.globalAlpha=1;}
function rr(x,y,w,h,r,c,a=1){if(a<=0||w<=0||h<=0)return;g.globalAlpha=clamp(a);g.fillStyle=c;g.beginPath();
  g.roundRect(x,y,w,h,Math.min(r,w/2,h/2));g.fill();g.globalAlpha=1;}
function sr(x,y,w,h,r,c,lw,a=1){if(a<=0)return;g.globalAlpha=clamp(a);g.strokeStyle=c;g.lineWidth=lw;g.beginPath();
  g.roundRect(x,y,w,h,r);g.stroke();g.globalAlpha=1;}
function bg(c){g.fillStyle=c;g.fillRect(0,0,W,H);}
// Line of text that rises out of a mask; leaves upward.
function rise(str,x,y,s,t,a,b,o={}){const p=out(seg(t,a,a+.6)),q=inn(seg(t,b-.3,b));
  if(t<a||t>b)return;const w=tw(str,s,o.w??500,o.ls??0),al=o.al||'left';
  const left=al==='center'?x-w/2:al==='right'?x-w:x;
  g.save();g.beginPath();g.rect(left-20,y-s*1.02,w+40,s*1.36);g.clip();
  text(str,x,y+(1-p)*s*1.25-q*s*1.25,s,o);g.restore();}
const blink=(t,since)=>{const d=t-since;return d<.5?1:((d-.5)%1<.5?0:1);};
// The caret becomes the next scene: first full height, then full width.
function wipe(t,a,b,x,y,w,h,c){if(t<a)return;const p=seg(t,a,b);
  const v=out(seg(p,0,.45)),u=io(seg(p,.22,1));
  const X0=mix(x,0,u),X1=mix(x+w,W,u);g.fillStyle=c;g.fillRect(X0,mix(y,0,v),X1-X0,mix(y+h,H,v)-mix(y,0,v));}

// ---------- mora's mark (assets/mora-mark.svg), grows out of the caret in its gap
const M1=new Path2D('M30 28a22 22 0 0 1 22 22v22H30a22 22 0 0 1 0-44Z');
const M2=new Path2D('M71.5 39A16.5 16.5 0 0 1 88 55.5 16.5 16.5 0 0 1 71.5 72H55V55.5A16.5 16.5 0 0 1 71.5 39Z');
function mark(gx,base,k,p1,p2,c){ // gx: x of the gap, base: bottom line
  g.save();g.translate(gx-53.5*k,base-72*k);g.scale(k,k);g.fillStyle=c;
  g.save();g.translate(52,72);g.scale(Math.max(p1,.0001),Math.max(.0001,mix(1.1,1,clamp(p1))));g.translate(-52,-72);if(p1>0)g.fill(M1);g.restore();
  g.save();g.translate(55,72);g.scale(Math.max(p2,.0001),Math.max(.0001,mix(1.3,1,clamp(p2))));g.translate(-55,-72);if(p2>0)g.fill(M2);g.restore();
  g.restore();}

// ---------- typed line: glyphs keep their identity, so a swapped pair really swaps
function typeTimes(n,t0,cps,seed){const a=[];let t=t0;for(let i=0;i<n;i++){a.push(t);t+=(1/cps)*(.68+.64*rnd(seed+i));}return a;}
function buildLine(rows,times,size,w,skip=0){
  const L={size,w,gl:[],marks:[],sug:[],end:times.at(-1),carets:[]};
  let cur=[];let id=0;
  const place=(t,edit)=>{const s=cur.map(q=>q.c).join('');cur.forEach((q,i)=>{const x=tw(s.slice(0,i+1),size,w)-tw(q.c,size,w);
      const last=q.pos.at(-1);if(!last||Math.abs(last.x-x)>.01)q.pos.push({t,x,edit});});
    L.carets.push({t,x:tw(s,size,w)});};
  rows.forEach((r,i)=>{const t=times[i];
    if(r.mid!==null){
      const nw=[...r.mid];let a=0;while(a<cur.length&&a<nw.length&&cur[a].c===nw[a])a++;
      let b=0;while(b<cur.length-a&&b<nw.length-a&&cur.at(-1-b).c===nw.at(-1-b))b++;
      const old=cur.slice(a,cur.length-b),used=new Set();
      const mid=nw.slice(a,nw.length-b).map((c,j)=>{let best=-1;old.forEach((q,k)=>{if(!used.has(k)&&q.c===c&&(best<0||Math.abs(k-j)<Math.abs(best-j)))best=k;});
        if(best>=0){used.add(best);old[best].swap=(best!==j)?t:old[best].swap;old[best].dir=j-best;return old[best];}
        const q={c,id:id++,born:t,pos:[],fresh:true};L.gl.push(q);return q;});
      old.forEach((q,k)=>{if(!used.has(k))q.dead=t;});
      cur=[...cur.slice(0,a),...mid,...(b?cur.slice(-b):[])];place(t,true);
      const s=r.mid;let e=a+mid.length,st=a;while(st>0&&s[st-1]!==' ')st--;while(e<s.length&&s[e]!==' ')e++;
      L.marks.push({t,x0:tw(s.slice(0,st),size,w),x1:tw(s.slice(0,e),size,w)});}
    const q={c:r.ch,id:id++,born:i<skip?-99:t,pos:[]};L.gl.push(q);cur.push(q);place(t,false);
    L.sug.push({t:i<skip?-99:t,s:r.sug,doc:r.doc});});
  L.cur=cur;L.text=rows.at(-1).doc;return L;}
function gx(q,t){let x=q.pos[0].x;for(let i=1;i<q.pos.length;i++){const p=q.pos[i];if(t<p.t)break;x=mix(q.pos[i-1].x,p.x,p.edit?spring(t-p.t,2.1,.78):1);}return x;}
function caretX(L,t){let x=0;for(let i=0;i<L.carets.length;i++){const c=L.carets[i];if(c.t<=t)x=mix(x,c.x,out(seg(t,c.t,c.t+.035)));}return x;}
function lastKey(L,t){let l=-9;for(const s of L.sug)if(s.t<=t)l=s.t;return l;}
function drawLine(L,X,Y,t,c,{a=1,ul=GREEN,caret=true}={}){
  for(const m of L.marks){const d=t-m.t;if(d<0)continue;const p=out(seg(d,.12,.55)),f=1-seg(d,1.7,2.3);
    rr(X+m.x0,Y+L.size*.17,(m.x1-m.x0)*p,Math.max(4,L.size*.052),9,ul,a*f);}
  for(const q of L.gl){if(t<q.born)continue;const d=t-q.born;let x=gx(q,t),y=0,al=1,s=1;
    if(q.fresh){const p=spring(d,2.4,.6);y=(1-p)*-L.size*.7;al=seg(d,0,.12);}
    else if(q.drop){const p=out(seg(d,0,.42));x=mix(q.drop.x,x,p);y=mix(q.drop.y,0,p);s=mix(q.drop.s,1,p);}
    else al=seg(d,-.001,.05);
    if(q.dead!==undefined){const p=seg(t,q.dead,q.dead+.2);al*=1-p;y+=p*L.size*.35;}
    if(q.swap!==undefined&&t>q.swap){const p=seg(t,q.swap,q.swap+.42);y+=Math.sin(Math.PI*io(p))*L.size*.52*(q.dir>0?-1:1);}
    if(al<=0)continue;
    if(s!==1){setf(L.size*s,L.w);g.fillStyle=c;g.textAlign='left';g.globalAlpha=a*al;g.fillText(q.c,X+x,Y+y);g.globalAlpha=1;}
    else text(q.c,X+x,Y+y,L.size,{w:L.w,c,a:a*al});}
  if(caret)drawCaret(X+caretX(L,t)+L.size*.03,Y,L.size,c,a*blink(t,lastKey(L,t)));}
const CW=s=>Math.max(4,s*.05);
function drawCaret(x,Y,s,c,a=1){g.globalAlpha=clamp(a);g.fillStyle=c;g.fillRect(x,Y-s*.84,CW(s),s*1.08);g.globalAlpha=1;}

// ---------- mora's suggestion card (look: Capsule, the one in the 1.0 installer)
function common(a,b){let i=0;while(i<a.length&&i<b.length&&a[i].toLowerCase()===b[i].toLowerCase())i++;return i;}
function cardAt(L,t){ // current offer with a stable start time and gliding width
  let cur=null,since=0,typed='',pw=0,pt=-9,gone=-9,lastC=null;
  for(const s of L.sug){if(s.t>t)break;const ty=s.doc.split(' ').at(-1);
    if(s.s){if(!cur){since=s.t;}else if(cur!==s.s){pw=cur;pt=s.t;}cur=s.s;typed=ty;lastC={word:s.s,typed:ty};}
    else{if(cur)gone=s.t;cur=null;}}
  if(L.tab!==undefined&&t>=L.tab){if(cur){gone=L.tab;cur=null;}}
  return cur?{word:cur,typed,a:out(seg(t,since,since+.1))}:lastC&&t-gone<.1?{...lastC,a:1-seg(t,gone,gone+.08)}:null;}
function cardGeom(L,X,Y,card){const s=L.size*.62,doc=L.text,pad=s*.82,h=s*1.66,ww=tw(card.word,s,600),tb=s*1.62;
  const w=pad+ww+s*.5+tb+s*.42;return{s,h,w,pad,ww,tb};}
function drawCard(L,X,Y,t,anchor){const c=cardAt(L,t);if(!c)return;const k=cardGeom(L,X,Y,c);
  const x=X+anchor-k.pad,y=Y-L.size*1.02-k.h;
  g.save();g.shadowColor='rgba(20,20,30,.28)';g.shadowBlur=26;g.shadowOffsetY=9;rr(x,y,k.w,k.h,k.h/2,'#17171A',c.a);g.restore();
  const n=common(c.word,c.typed),A=c.word.slice(0,n);
  text(A,x+k.pad,y+k.h*.665,k.s,{w:600,c:'#8D8C94',a:c.a});
  text(c.word.slice(n),x+k.pad+tw(c.word,k.s,600)-tw(c.word.slice(n),k.s,600),y+k.h*.665,k.s,{w:600,c:'#fff',a:c.a});
  const tx=x+k.pad+k.ww+k.s*.5;rr(tx,y+k.h*.2,k.tb,k.h*.6,99,'#3A3A3F',c.a);
  text('tab',tx+k.tb/2,y+k.h*.625,k.s*.74,{w:500,c:'#B9B8BF',a:c.a,al:'center'});}

// ---------- keyboard
const ROWS=['qwertyuiop','asdfghjkl','zxcvbnm'];const KS=92,KG=10,KY=648;const KEYS={};
{const total=11.45*(KS+KG);const x0=(W-total)/2;KEYS.tab={x:x0,y:KY,w:KS*1.45,l:'tab'};
 [...ROWS[0]].forEach((c,i)=>KEYS[c]={x:x0+KS*1.45+KG+i*(KS+KG),y:KY,w:KS,l:c});
 [...ROWS[1]].forEach((c,i)=>KEYS[c]={x:x0+KS*1.75+KG+i*(KS+KG),y:KY+KS+KG,w:KS,l:c});
 [...ROWS[2]].forEach((c,i)=>KEYS[c]={x:x0+KS*2.25+KG+i*(KS+KG),y:KY+2*(KS+KG),w:KS,l:c});
 KEYS[' ']={x:x0+KS*3.3,y:KY+3*(KS+KG),w:KS*6,l:''};
 KEYS['.']={x:x0+KS*2.25+KG+7*(KS+KG),y:KY+2*(KS+KG),w:KS,l:'.'};}
function keyboard(t,lines,intro,outro){let i=0;for(const k in KEYS){const K=KEYS[k];i++;
  const p=out(seg(t,intro+(K.x/W)*.35+(K.y-KY)/2400,intro+.65+(K.x/W)*.35));if(p<=0)continue;
  let d=0;for(const L of lines){for(const s of L.keys)if(s.c===k&&t>=s.t){const e=t-s.t;d=Math.max(d,e<.07?1:1-seg(e,.07,.34));}}
  const y=K.y+(1-p)*240+d*5;
  rr(K.x,y+(1-d)*5,K.w,KS,18,'#D3D2DA',p);rr(K.x,y,K.w,KS,18,'#FBFBFD',p);rr(K.x,y,K.w,KS,18,k==='tab'?GREEN:'#17171A',p*d);
  text(K.l,K.x+K.w/2,y+KS*.62,k==='tab'?28:34,{w:500,c:d>.45?'#fff':'#55545C',a:p,al:'center'});}}

// ================= scenes =================
const T=window.TRACE;
// S1 hook
const S1sz=140;
const hookTimes=(()=>{const n=T.hook.length,a=[];const p1=typeTimes(13,1.5,9.4,3),p2=typeTimes(5,3.2,8.2,40);p2[4]>3.95&&0;
  for(let i=0;i<13;i++)a.push(p1[i]);for(let i=0;i<5;i++)a.push(p2[i]);a.push(4.0);const p3=typeTimes(n-19,4.85,9.6,70);return a.concat(p3);})();
const HOOK=buildLine(T.hook,hookTimes,S1sz,500);
// S3 shots
const SZ=92;
function shot(name,skip,t0,cps,seed,fix){const rows=T[name];let times=typeTimes(rows.length-skip,t0,cps,seed);
  times=Array(skip).fill(t0-9).concat(times);if(fix)times=fix(times);
  const L=buildLine(rows,times,SZ,500,skip);L.keys=rows.slice(skip).map((r,i)=>({c:r.ch.toLowerCase(),t:times[i+skip]}));L.t0=t0;return L;}
const A=shot('complete',24,13.1,6.6,5),B=shot('fix',9,17.1,8.6,21),C=shot('comma',4,21.0,8.6,55);
{ // Tab: the missing letters drop out of the card into the line
  A.tab=15.0;A.keys.push({c:'tab',t:A.tab});const full='Let me know if you have any questions',typed=A.text;
  const base=tw('Let me know if you have any ',SZ,500),s=SZ*.62;
  [...'tions'].forEach((c,i)=>{const e=typed.length+i+1,x=tw(full.slice(0,e),SZ,500)-tw(c,SZ,500);
    const cx=base+tw('ques'+'tions'.slice(0,i),s,600);const y=-SZ*1.02-s*1.66*.335;
    A.gl.push({c,born:A.tab+.02+i*.022,pos:[{t:0,x}],drop:{x:cx,y,s:.62}});});
  A.carets.push({t:A.tab+.1,x:tw(full,SZ,500)});A.sug.push({t:A.tab,s:null,doc:full});A.full=full;}
const anchorOf=(L,t)=>{let d='';for(const s of L.sug)if(s.t<=t&&(s.s||d===''))d=s.doc;const i=d.lastIndexOf(' ')+1;return tw(d.slice(0,i),L.size,500);};

function scene1(t){bg(INK);const w=tw(HOOK.text,S1sz,500),X=(W-w)/2,Y=590;
  const z=1+.035*seg(t,0,6.6);g.save();g.translate(W/2,H/2);g.scale(z,z);g.translate(-W/2,-H/2);
  const del=io(seg(t,6.55,7.35));
  if(del<=0)drawLine(HOOK,X,Y,t,ONINK);
  else{const x=mix(X+w,X,del);g.save();g.beginPath();g.rect(0,0,x,H);g.clip();drawLine(HOOK,X,Y,t,ONINK,{caret:false});g.restore();
    const m=io(seg(t,7.3,7.95));drawCaret(mix(x,W/2-CW(S1sz)/2,m)+(1-m)*S1sz*.03,Y+m*20,S1sz,ONINK);}
  g.restore();}

function logo(t,t0,c,dim,line1,line2,green){ // caret -> mark -> wordmark
  const k=3.1,base=560;const p1=spring(t-t0,1.9,.68),p2=spring(t-t0-.12,1.9,.68),sl=io(seg(t,t0+.75,t0+1.35));
  const ws=tw('mora',236,600,-6),total=80*k+58+ws,L0=(W-total)/2;const gap=mix(W/2,L0+45.5*k,sl);
  const cp=1-seg(t,t0,t0+.22);if(cp>0)drawCaret(W/2-CW(S1sz)/2,mix(610,base,1-cp),S1sz*mix(.7,1,cp),c,cp);
  mark(gap,base,k,p1,p2,c);
  const wx=L0+80*k+58;g.save();g.beginPath();g.rect(gap+36*k,0,W,H);g.clip();text('mora',mix(wx-330,wx,sl),base,236,{w:600,c,ls:-6,a:seg(sl,.05,.4)});g.restore();
  rise(line1,W/2,base+138,52,t,t0+1.5,t0+99,{al:'center',c,w:500});
  rise(line2,W/2,base+214,34,t,t0+1.75,t0+99,{al:'center',c:dim,w:400});
  return{cx:wx+ws+8,base};}
function scene2(t){bg(INK);const o=logo(t,8,ONINK,DIMI,'Fixes your typing while you type.','For Windows. In German and English. Fully offline.');
  if(t>9.4)drawCaret(o.cx,o.base,190,GREEN,blink(t,9.4)*(t<11.45?1:1)||(t>11.3?1:0));
  wipe(t,11.45,12.1,o.cx,o.base-160,CW(190),205,PAPER);}

function shotDraw(L,t,a,b,cap,sub){if(t<a||t>b)return;const full=L.full||L.text,X=(W-tw(full,SZ,500))/2,Y=500;
  const p=out(seg(t,a,a+.5)),q=inn(seg(t,b-.32,b));
  g.save();g.translate((1-p)*120-q*160,0);g.globalAlpha=1;
  drawLine(L,X,Y,t,ONPAPER,{a:p*(1-q)});if(q===0)drawCard(L,X,Y,t,anchorOf(L,t));g.restore();
  rise(cap,W/2,178,76,t,a+.05,b,{al:'center',c:ONPAPER,w:600,ls:-1});
  rise(sub,W/2,242,34,t,a+.18,b,{al:'center',c:DIMP,w:400});}
function scene3(t){bg(PAPER);const out_=seg(t,24.3,25);
  keyboard(t,[A,B,C],12.0);
  shotDraw(A,t,12.3,16.5,'Finishes the word.','One Tab takes the suggestion.');
  shotDraw(B,t,16.5,20.4,'Fixes the typo.','The space bar is enough.');
  if(t<24.4+1)shotDraw(C,t,20.4,99,'Adds the comma.','German commas, right where they belong.');
  const X=(W-tw(C.text,SZ,500))/2,cx=X+tw(C.text,SZ,500)+SZ*.03;wipe(t,24.4,25.05,cx,500-SZ*.84,CW(SZ),SZ*1.08,INK);}

// S4 two readings, real posteriors of the decoder
const CELL=112,LX=190,YT=250,YM=500,YB=750,FS=124;
const TY=[...'fatser'],UP=[...'faster'],DN=[...'father'];const upMap=[0,1,3,2,4,5]; // typed index -> index in "faster"
const tyT=typeTimes(6,25.45,8.5,9),thT=typeTimes(4,30.0,7.5,33),SP=31.0;
const cxOf=i=>LX+CELL*(i+.5);
function curve(x0,y0,x1,y1,p,c,lw,a){if(p<=0||a<=0)return;const n=40;g.globalAlpha=a;g.strokeStyle=c;g.lineWidth=lw;g.lineCap='round';g.beginPath();
  for(let i=0;i<=n*p+1e-6;i++){const u=i/n,e=u*u*(3-2*u);const x=mix(x0,x1,e),y=mix(y0,y1,u);i?g.lineTo(x,y):g.moveTo(x,y);}g.stroke();g.globalAlpha=1;}
function pbar(y,p,label,t,t0,ok,a){const x=1010,w=720,e=out(seg(t,t0,t0+.7));if(e<=0||a<=0)return;
  text(label,x,y-34,92,{w:600,c:ok?GREEN:ONINK,a:a*e,ls:-2});
  rr(x,y,w,14,7,'#2B2B30',a*e);rr(x,y,Math.max(w*p*e,3),14,7,ok?GREEN:'#C9C8D0',a*e);
  const tx=x+w*20/21;rr(tx-2,y-18,4,50,2,ok?GREEN:'#F3F2F6',a*e);}
function scene4(t){bg(INK);
  const res=seg(t,SP,SP+.6),r=io(res),sw=spring(t-31.9,2.0,.75),fin=io(seg(t,33.55,34.05));
  const al=1-fin;
  const pu=mix(.742,.9997,r),pd=mix(.25,.0003,r),dn=1-io(seg(t,31.5,32.0));
  // reading paths
  TY.forEach((c,i)=>{const p=io(seg(t,26.35+i*.05,27.0+i*.05)),hot=i===2||i===3;
    curve(cxOf(i),YM-108,cxOf(upMap[i]),YT+30,p,hot?GREEN:'#55545C',hot?6:3.5,al*(1-.0*r));
    const q=io(seg(t,26.95+i*.05,27.55+i*.05)),h2=i===3;
    curve(cxOf(i),YM+34,cxOf(i),YB-104,q,h2?'#F3F2F6':'#55545C',h2?6:3.5,al*dn);});
  UP.forEach((c,i)=>{const p=out(seg(t,26.85+i*.05,27.3+i*.05));text(c,cxOf(i),YT+(1-p)*30,FS,{al:'center',a:p*al,c:ONINK});});
  DN.forEach((c,i)=>{const p=out(seg(t,27.45+i*.05,27.9+i*.05));text(c,cxOf(i),YB-(1-p)*30,FS,{al:'center',a:p*al*dn,c:ONINK});});
  // typed word, swaps once decided
  TY.forEach((c,i)=>{if(t<tyT[i])return;let x=cxOf(i),y=YM;if(i===2||i===3){const to=cxOf(upMap[i]);x=mix(x,to,clamp(sw,0,1.2));
      y+=Math.sin(Math.PI*seg(t,31.9,32.3))*58*(i===2?-1:1);}
    text(c,x,y,FS,{al:'center',a:al*seg(t,tyT[i]-.001,tyT[i]+.05),c:ONINK});});
  rr(LX+14,YM+26,(CELL*6-28)*out(seg(t,32.0,32.45)),7,4,GREEN,al);
  // next word and the evidence it sends back
  const tx=1010;[...'than'].forEach((c,i)=>{if(t<thT[i])return;text(c,tx+tw('than'.slice(0,i+1),FS)-tw(c,FS),YM,FS,{a:al*seg(t,thT[i]-.001,thT[i]+.05)});});
  const done=t<30?0:'than'.slice(0,thT.filter(q=>q<=t).length);
  const cx=t<30?(t<tyT[0]?LX+18:t<tyT[5]+.0?cxOf(tyT.filter(q=>q<=t).length-1)+CELL*.5:LX+CELL*6+6):t<thT[0]?LX+CELL*6+6:tx+tw(done,FS)+(t>=SP?34:6);
  drawCaret(cx,YM,FS,ONINK,al*blink(t,t<30?tyT[5]:SP));
  if(t>SP&&t<SP+.75){for(let i=0;i<26;i++){const d=(t-SP-i*.009)/.5;if(d<0||d>1)continue;const e=io(d);
      const x=mix(tx+60,cxOf(3),e),y=YM-FS*.33+Math.sin(d*Math.PI)*(rnd(i)-.5)*230;rr(x-4,y-4,8,8,4,GREEN,(1-i/30));}}
  pbar(YT-10,pu,r>=1?'99.97%':(pu*100).toFixed(r>0?1:0)+'%',t,27.5,pu>20/21,al);
  pbar(YB-20,pd,r>=1?'0.03%':(pd*100).toFixed(r>0?1:0)+'%',t,28.0,false,al*mix(1,.0,1-dn));
  const thx=1010+720*20/21;text('95%',thx,YT+76,28,{al:'center',c:pu>20/21?GREEN:DIMI,w:500,a:out(seg(t,27.9,28.4))*al});
  const cy=955;rise('This typo has two likely readings.',LX+14,cy,54,t,26.4,28.55,{w:500});
  rise('74% is not sure enough, so mora waits.',LX+14,cy,54,t,28.55,31.05,{w:500});
  rise('The next word settles it.',LX+14,cy,54,t,31.05,33.8,{w:500});
  // why 95 %
  if(t>33.9)rule(t);
  wipe(t,39.5,40.1,1010+0,-10,6,H+20,PAPER);}
function rule(t){const s=58,gp=12,n=21,x0=(W-(n*(s+gp)-gp))/2,y1=560;const m=io(seg(t,36.6,37.5));
  rise('Why so careful?',W/2,215,92,t,34.0,36.75,{al:'center',w:600,ls:-1});
  rise('So mora acts only above 95%.',W/2,215,92,t,36.85,99,{al:'center',w:600,ls:-1});
  // one block: a missed typo. twenty: a broken correct word
  const colX=1130,colY=430,q0=x0;
  for(let i=0;i<20;i++){const c=i%5,r=(i/5)|0,a=t-(35.05+i*.035);if(a<0)continue;const p=spring(a,2.6,.6);
    const ax=colX+c*(s+gp),ay=colY+(3-r)*(s+gp);const bx=q0+i*(s+gp);
    const pp=io(seg(t,36.6+i*.012,37.35+i*.012));rr(mix(ax,bx,pp)+s/2*(1-p),mix(ay,y1,pp)-Math.sin(Math.PI*pp)*60+s/2*(1-p),s*p,s*p,12,ONINK);}
  const a=t-34.65;if(a>0){const p=spring(a,2.6,.6),pp=m;const ax=520,ay=colY+3*(s+gp),bx=q0+20*(s+gp);
    rr(mix(ax,bx,pp)+s/2*(1-p),mix(ay,y1,pp)+s/2*(1-p),s*p,s*p,12,'#6A6972');}
  const o=1-seg(t,36.45,36.75);
  text('Missing a typo',520+s/2,800,38,{al:'center',a:out(seg(t,34.7,35.1))*o});text('costs 1',520+s/2,850,34,{al:'center',c:DIMI,w:400,a:out(seg(t,34.8,35.2))*o});
  const c2=colX+2.5*(s+gp)-gp/2;text('Breaking a correct word',c2,800,38,{al:'center',a:out(seg(t,35.1,35.5))*o});text('costs 20',c2,850,34,{al:'center',c:DIMI,w:400,a:out(seg(t,35.2,35.6))*o});
  const e=out(seg(t,37.6,38.1));const tx=q0+20*(s+gp)-gp/2;rr(tx-3,y1-46*e,6,(s+92)*e,3,GREEN,e);
  text('20 of 21 = 95%',tx,y1+s+104,44,{al:'center',c:GREEN,w:600,a:e});}

// S5 327 dots, then the same dots become one 60 Hz frame
function scene5(t){bg(PAPER);const N=327,cols=22,pt=39,ds=25,gx0=930,gy0=262;const m=t-44;
  const cnt=Math.min(N,Math.floor(io(seg(t,40.6,42.6))*N+.0001));
  const bx0=160,bw=1600,bp=bw/109,by=630;
  for(let i=0;i<N;i++){const c=i%cols,r=(i/cols)|0;const c2=(i/3)|0,r2=i%3;const on=i<cnt;const p0=out(seg(t,40.0+(c+r)*.012,40.45+(c+r)*.012));
    const d=c2/109*.35,p=io(seg(t,43.95+d,44.75+d));const x=mix(gx0+c*pt,bx0+c2*bp,p),y=mix(gy0+r*pt,by+r2*bp*1.6,p)-Math.sin(Math.PI*p)*50*(rnd(i)-.5);
    const s=mix(ds,bp-3.2,p),hh=mix(ds,bp*1.6-3.2,p);const hot=c2<109*1.59/16.67;const g2=seg(t,45.15+c2*.03,45.3+c2*.03);
    rr(x+s*(1-p0)/2,y+hh*(1-p0)/2,s*p0,hh*p0,mix(8,3,p),on?(p>0?(hot?GREEN:'#17171A'):'#17171A'):'#D5D4DC');
    if(p>.99){if(!hot)rr(x,y,s,hh,3,'#D0CFD8',seg(t,44.95,45.35));}}
  const L=160;const a=1-seg(t,43.75,44.0);
  text(String(cnt),L-6,520,250,{w:600,c:ONPAPER,a:a*seg(t,40.1,40.4),ls:-8});
  rise('of 327 correct texts',L,612,58,t,40.5,44.0,{c:ONPAPER,w:500});rise('left untouched.',L,684,58,t,40.6,44.0,{c:ONPAPER,w:500});
  rise('191 German, 136 English. Regression collections.',L,760,28,t,40.9,44.0,{c:DIMP,w:400});
  rise('1.6 ms per keystroke.',L,400,132,t,44.7,48.6,{c:ONPAPER,w:600,ls:-3});
  rise('Median decoding time on an AMD Ryzen (Zen 3).',L,478,36,t,44.85,48.6,{c:DIMP,w:400});
  const e=out(seg(t,45.3,45.8));
  text('1.6 ms',L,by+128,34,{c:'#1C9A43',w:600,a:e});text('One frame at 60 Hz: 16.7 ms',L+bw,by+128,34,{al:'right',c:DIMP,w:400,a:e});
  wipe(t,47.4,48.05,W/2-3,by,6,60,INK);}

// S6 zoom out of the PC
const PT='Nobody else reads this.';const ptT=typeTimes(PT.length,48.2,17,91),pwT=typeTimes(10,51.55,9,17);
function scene6(t){bg(INK);const z=mix(2.75,1,io(seg(t,48.7,50.5))),cx=W/2,cy=430;const sh=io(seg(t,53.45,54));
  const w=760,h=430;const n=ptT.filter(q=>q<=t).length;
  g.save();g.translate(cx,cy);g.scale(z,z);g.translate(-cx,-cy);
  const o=1-seg(t,53.35,53.6);
  const x=cx-w/2,y=cy-h/2;
  if(sh<1){const ww=mix(w,CW(S1sz),sh),hh=mix(h,S1sz*1.08,sh);rr(cx-ww/2,mix(cy,560,sh)-hh/2,ww,hh,mix(30,1,sh),sh>0?mixc('#1B1B1E',ONINK,sh):'#1B1B1E');sr(cx-ww/2,mix(cy,560,sh)-hh/2,ww,hh,mix(30,1,sh),'#4A4A52',2.5,1-sh);}
  text('Your PC',x+44,y+66,26,{c:DIMI,w:500,a:o*seg(t,49.3,49.9)});
  const pw=io(seg(t,51.0,51.5));const Y1=mix(cy+18,cy-12,pw);
  text(PT.slice(0,n),x+44,Y1,50,{a:o});if(t<51.3)drawCaret(x+44+tw(PT.slice(0,n),50)+3,Y1,50,ONINK,blink(t,ptT.at(-1)));
  if(pw>0){rr(x+44,cy+66,w-88,84,16,'#101012',pw*o);sr(x+44,cy+66,w-88,84,16,'#4A4A52',2,pw*o);const k=pwT.filter(q=>q<=t).length;
    if(k===0)text('Password',x+70,cy+119,30,{c:'#66656E',w:400,a:pw*o});
    for(let i=0;i<k;i++)rr(x+72+i*28,cy+101,14,14,7,ONINK,o);
    text('mora off',x+w-70,cy+119,28,{al:'right',c:DIMI,w:500,a:o*seg(t,51.6,51.9)});}
  g.restore();
  rise('Ordinary typing stays on your PC.',W/2,845,72,t,49.6,51.2,{al:'center',w:600,ls:-1});
  rise('Password fields are left alone.',W/2,845,72,t,51.2,53.6,{al:'center',w:600,ls:-1});}
function mixc(a,b,p){const f=s=>[1,3,5].map(i=>parseInt(s.slice(i,i+2),16));const A=f(a),B=f(b);return`rgb(${A.map((v,i)=>Math.round(mix(v,B[i],p))).join()})`;}
function scene7(t){bg(INK);const o=logo(t,54,ONINK,DIMI,'Free and open source.','github.com/elias-abadi/mora');
  if(t>55.4)drawCaret(o.cx,o.base,190,GREEN,blink(t,55.4));}

function draw(t){g.setTransform(1,0,0,1,0,0);g.globalAlpha=1;g.textBaseline='alphabetic';g.textRendering='geometricPrecision';g.fontKerning='normal';
  if(t<8)scene1(t);else if(t<12.1)scene2(t);else if(t<25.05)scene3(t);else if(t<40.1)scene4(t);else if(t<48.05)scene5(t);else if(t<54)scene6(t);else scene7(t);}

// sound cues
hookTimes.forEach((t,i)=>ev(t,T.hook[i].ch===' '?'space':'key'));ev(4.0,'fix');ev(6.55,'sweep');ev(8,'hit');ev(11.45,'whoosh');
[A,B,C].forEach(L=>L.keys.forEach(k=>ev(k.t,k.c===' '?'space':k.c==='tab'?'tab':'key')));ev(A.tab,'fix');[B,C].forEach(L=>L.marks.forEach(m=>ev(m.t,'fix')));
ev(24.4,'whoosh');tyT.concat(thT).forEach(t=>ev(t,'key'));ev(SP,'space');ev(26.4,'tick');ev(27.0,'tick');ev(27.5,'tick',.8);ev(SP+.1,'rise');ev(31.9,'fix');
ev(34.65,'pop');for(let i=0;i<20;i++)ev(35.05+i*.035,'pop',.45);ev(37.6,'fix');ev(39.5,'whoosh');for(let i=0;i<24;i++)ev(40.6+i*.083,'tick',.35);ev(42.6,'fix');ev(44.0,'sweep');ev(45.2,'tick');
ev(47.4,'whoosh');ptT.forEach(t=>ev(t,'key',.8));pwT.forEach(t=>ev(t,'key',.6));ev(53.45,'sweep');ev(54,'hit');
window.EVENTS=EV;window.DUR=DUR;window.drawFrame=draw;
window.grab=async(t,type='image/png',q)=>{draw(t);const b=await new Promise(r=>cv.toBlob(r,type,q));const u=new Uint8Array(await b.arrayBuffer());let s='';for(let i=0;i<u.length;i+=32768)s+=String.fromCharCode.apply(null,u.subarray(i,i+32768));return btoa(s);};
if(location.hash!=='#render'){const t0=performance.now();(function f(){draw(((performance.now()-t0)/1000)%DUR);requestAnimationFrame(f);})();}
