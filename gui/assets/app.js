(() => {
const $=i=>document.getElementById(i),app=$('app'),W=324,H=576,PPS=88,FPS=30,EASE='cubic-bezier(.2,.8,.2,1)';
const calm=matchMedia('(prefers-reduced-motion:reduce)').matches,sleep=ms=>new Promise(r=>setTimeout(r,ms)),wait=ms=>sleep(calm?0:ms);
const P={
  folder:'<path d="M3 6h6l2 3h10v10H3z"/>',play:'<path class="f" d="M7 4l13 8-13 8z"/>',pause:'<path class="f" d="M6 4h4.500v16H6zM13.500 4H18v16h-4.500z"/>',
  undo:'<path d="M9 5L4 10l5 5M4 10h11a5 5 0 0 1 0 10h-4"/>',strip:'<path d="M1 8h5v8H1zM9 8h7v8H9zM19 8h4v8h-4z"/>',sheet:'<path d="M4 3h4v7H4zM10 3h4v7h-4zM16 3h4v7h-4zM4 14h4v7H4zM10 14h4v7h-4zM16 14h4v7h-4z"/>',
  mix:'<path d="M2 6h5l9 12h5M2 18h5l2.500-3.300M13.500 9.300L16 6h5M18 3l3 3-3 3M18 15l3 3-3 3"/>',look:'<circle cx="12" cy="12" r="9"/><path class="f" d="M12 3a9 9 0 0 1 0 18z"/>',
  out:'<path d="M12 3v12M7 10l5 5 5-5M4 20h16"/>',bin:'<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5"/>',
  'z-in':'<circle cx="10.500" cy="10.500" r="6.500"/><path d="M15.500 15.500L21 21M10.500 7.500v6M7.500 10.500h6"/>','z-out':'<circle cx="10.500" cy="10.500" r="6.500"/><path d="M15.500 15.500L21 21M7.500 10.500h6"/>','z-none':'<circle cx="10.500" cy="10.500" r="6.500"/><path d="M15.500 15.500L21 21"/>',
  speed:'<path d="M5 17a7 7 0 0 1 14 0M12 17l4-4"/><circle class="f" cx="12" cy="17" r="1.200"/>',other:'<path d="M20 12a8 8 0 1 1-2.500-5.800M20 2.500V7h-4.500"/>',lock:'<path d="M6 11h12v9H6zM8.500 11V8a3.500 3.500 0 0 1 7 0v3"/>',unlock:'<path d="M6 11h12v9H6zM8.500 11V7a3.500 3.500 0 0 1 6.800-1"/>',
  keys:'<path d="M8 8.500a4 4 0 1 1 5.800 3.600c-1.200.6-1.800 1.300-1.800 2.900"/><path class="f" d="M10.900 17.500h2.200v2.200h-2.200z"/>',
  close:'<path d="M5 5l14 14M19 5L5 19"/>',ok:'<path d="M4 12.500l5.500 5.500L20 7"/>',
  sky:'<circle cx="12" cy="12" r="4"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M19 5l-2 2M7 17l-2 2"/>',
  gra:'<path class="f" d="M5 5h2v2H5zM11 4h2v2h-2zM17 6h2v2h-2zM8 10h2v2H8zM14 11h2v2h-2zM4 14h2v2H4zM10 16h2v2h-2zM18 15h2v2h-2zM6 19h2v2H6zM15 19h2v2h-2z"/>',vig:'<path d="M3 3h18v18H3z"/><circle cx="12" cy="12" r="5.500"/>'};
const svg=(n,c='')=>`<svg class="${c}" viewBox="0 0 24 24" aria-hidden="true">${P[n]}</svg>`;
/* every action has a key; the letters are read as typed, so any keyboard layout works */
const KEY={play:'space',undo:'u',look:'l',mix:'n',render:'r',strip:'s',sheet:'s',zoom:'z',speed:'v',other:'m',lock:'h',bin:'delete',keys:'?'};
const B=(a,n,name,c='',sp='')=>`<button class="i ${c}" data-a="${a}" aria-label="${name}" title="${name}${KEY[a]?' ('+KEY[a]+')':''}"${sp?` data-speed="${sp}"`:''}>${svg(n)}</button>`;
const HELP=[[['play','space',' '],['next shot','← →','ArrowRight'],['move shot','⇧← ⇧→','ArrowRight',1]],
  [['remove','del','Delete'],['zoom','z'],['speed','v'],['another moment','m'],['hold','h'],['trim start','b ⇧b','b'],['trim end','e ⇧e','e']],
  [['strip or sheet','s'],['look','l'],['new draft','n'],['undo','u']],[['render','r'],['another folder','o']]];


/* the server */
const TOKEN=document.querySelector('meta[name=token]').content;
async function api(path,data){
  const r=await fetch('/'+path,{method:'POST',headers:{'Content-Type':'application/json','X-Cuts-Token':TOKEN},body:JSON.stringify(data||{})});
  const j=await r.json().catch(()=>({error:'something went wrong'}));if(!r.ok)throw new Error(j.error||'something went wrong');return j}
let sayT=0;
function say(e){const b=$('say');b.textContent=e.message||e;b.classList.add('on');clearTimeout(sayT);sayT=setTimeout(()=>b.classList.remove('on'),5000)}

/* a shot: clip, a = first source frame, n = frames in the reel, rate = zoom per frame */
let clips=[],shots=[],chunk=30,cur=null,pos=0,sel=null,T=0,extra=0,view='strip',playing=false,seed=0,past=[],busy=false,again=false,held=false,run=0,anim=0,drag=null,left=0,round=0,wake=()=>{};
const L={sky:0,contrast:1.15,grain:.015,vignette:.3};
const C=s=>clips[s.clip],most=s=>Math.max(1,Math.floor(C(s).sec*FPS/s.speed+1e-6)),least=s=>Math.min(8,most(s));
const live=()=>shots.filter(s=>s.keep),total=()=>live().reduce((x,s)=>x+s.n,0),px=f=>f/FPS*PPS;
const startOf=s=>{let f=0;for(const x of live()){if(x===s)return f;f+=x.n}return f};
const byId=i=>shots.find(s=>s.id===+i),state=s=>{app.dataset.s=s};
const amt=s=>s.zoom==='none'?0:s.rate*s.n;
const SPEEDS=[1,.75,.5,1.25,1.5];
const speedName=s=>String(Number(s.speed.toFixed(3))),speedLabel=s=>'Speed '+speedName(s)+'x',speedMark=s=>speedName(s)+'×';
const nextSpeed=v=>{const i=SPEEDS.findIndex(x=>Math.abs(x-v)<.0005);return SPEEDS[(i<0?0:i+1)%SPEEDS.length]};
const pack=s=>({clip:s.clip,part:s.part,keep:s.keep,lock:s.lock,early:s.early,start:s.a/FPS,dur:s.n/FPS,speed:s.speed,zoom:s.zoom,amt:s.rate*s.n,focus:s.focus});
const unpack=(o,id)=>{const n=Math.max(1,Math.round(o.dur*FPS));return{id,clip:o.clip,part:o.part,keep:o.keep,lock:o.lock,early:o.early,a:o.start*FPS,n,speed:o.speed,span:n*o.speed,zoom:o.zoom,rate:o.amt/n,focus:o.focus}};
const edit_=()=>({seed,look:L,shots:shots.map(pack)});

/* the edit is kept in plan.json a moment after every change */
let saveT=0,saving=Promise.resolve();
const dirty=()=>{clearTimeout(saveT);saveT=setTimeout(flush,600)};
function flush(){if(!saveT)return saving;clearTimeout(saveT);saveT=0;const d=edit_();return saving=saving.then(()=>api('save',d)).catch(say)}

/* small copies: numbered jpegs, fetched in chunks */
const lru=max=>{const m=new Map;return{get(k){const v=m.get(k);if(v){m.delete(k);m.set(k,v)}return v},set(k,v){m.set(k,v);if(m.size>max){const o=m.keys().next().value;m.get(o).img?.close();m.delete(o)}return v},del(k){m.delete(k)},clear(){m.forEach(v=>v.img?.close());m.clear()}}};
const chunks=lru(140),pics=lru(56);
const get=async u=>{const r=await fetch(u);if(!r.ok)throw new Error('the small copy is missing, open the folder again');return r.arrayBuffer()};
const index=c=>clips[c].ix||=get(`/index/${c}`).then(b=>{const n=clips[c].n,s=new Uint32Array(b,0,n),o=new Float64Array(n+1);for(let i=0;i<n;i++)o[i+1]=o[i]+s[i];clips[c].hist=new Uint16Array(b,n*4);return o}).catch(e=>{clips[c]&&(clips[c].ix=null);throw e});
function part(c,k){const key=c+'/'+k;let v=chunks.get(key);if(!v){v={p:get(`/frames/${c}/${k}`).then(b=>new Blob([b]))};v.p.catch(()=>chunks.del(key));chunks.set(key,v)}return v.p}
/* until a clip is read, the nearest of its few frames stands in */
const near=(c,f)=>{const t=clips[c].keys.times;let k=0;for(let i=1;i<t.length;i++)if(Math.abs(t[i]-f/FPS)<Math.abs(t[k]-f/FPS))k=i;return k};
const name=(c,f)=>clips[c].ready?c+':'+f:c+':k'+near(c,f);
async function still(c,k){const o=clips[c],z=o.keys.sizes,b=await(o.kb||=get(`/keys/${c}`).then(b=>new Blob([b])).catch(e=>{o.kb=null;throw e}));let a=0;for(let i=0;i<k;i++)a+=z[i];return createImageBitmap(b.slice(a,a+z[k],'image/jpeg'))}
function pic(c,f){const key=name(c,f);let v=pics.get(key);if(v)return v;
  v={img:null};pics.set(key,v);v.p=(async()=>{if(!clips[c].ready){v.img=await still(c,near(c,f));return v}const o=await index(c),k=f/chunk|0,b=await part(c,k),z=o[k*chunk];v.img=await createImageBitmap(b.slice(o[f]-z,o[f+1]-z,'image/jpeg'));return v})();v.p.catch(()=>pics.del(key));return v}
const src=(s,p)=>Math.max(0,Math.min(C(s).n-1,Math.floor(s.a+Math.max(0,Math.min(s.n-1,Math.floor(p)))*s.speed+1e-4)));

/* picture: same framing, zoom and grade as lib/render.py */
const cv=document.createElement('canvas');cv.width=W;cv.height=H;cv.setAttribute('role','img');cv.setAttribute('aria-label','the reel');
/* on the graphics chip; the same sums in plain code below it, for computers without one */
const gl=cv.getContext('webgl',{antialias:false,depth:false}),cx=gl?null:cv.getContext('2d',{willReadFrequently:true});
let U=null;
function chip(){
  const sh=(t,s)=>{const o=gl.createShader(t);gl.shaderSource(o,s);gl.compileShader(o);return o},p=gl.createProgram();
  gl.attachShader(p,sh(gl.VERTEX_SHADER,'attribute vec2 a;uniform vec4 box;varying vec2 uv;void main(){uv=box.xy+a*box.zw;gl_Position=vec4(a.x*2.-1.,1.-a.y*2.,0.,1.);}'));
  gl.attachShader(p,sh(gl.FRAGMENT_SHADER,`precision highp float;varying vec2 uv;uniform sampler2D img,lut,grain;uniform vec3 mix3;uniform float vig,amount;uniform vec2 off;
    void main(){float g=dot(texture2D(img,uv).rgb,mix3);g=texture2D(lut,vec2((floor(g*255.+.001)+.5)/256.,.5)).r;
      vec2 q=gl_FragCoord.xy/vec2(${W/2}.,${H/2}.)-1.;g*=max(.3,1.-vig*dot(q,q)/2.);
      g+=(texture2D(grain,gl_FragCoord.xy/512.+off).r-.50196)*8.*amount;gl_FragColor=vec4(vec3(g),1.);}`));
  gl.linkProgram(p);gl.useProgram(p);U={};for(const k of['box','img','lut','grain','mix3','vig','amount','off'])U[k]=gl.getUniformLocation(p,k);
  gl.bindBuffer(gl.ARRAY_BUFFER,gl.createBuffer());gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([0,0,1,0,0,1,1,1]),gl.STATIC_DRAW);
  const a=gl.getAttribLocation(p,'a');gl.enableVertexAttribArray(a);gl.vertexAttribPointer(a,2,gl.FLOAT,false,0,0);
  [['img',gl.LINEAR,gl.CLAMP_TO_EDGE],['lut',gl.NEAREST,gl.CLAMP_TO_EDGE],['grain',gl.NEAREST,gl.REPEAT]].forEach(([k,f,w],i)=>{gl.activeTexture(gl.TEXTURE0+i);gl.bindTexture(gl.TEXTURE_2D,gl.createTexture());gl.uniform1i(U[k],i);
    for(const[n,v]of[[gl.TEXTURE_MIN_FILTER,f],[gl.TEXTURE_MAG_FILTER,f],[gl.TEXTURE_WRAP_S,w],[gl.TEXTURE_WRAP_T,w]])gl.texParameteri(gl.TEXTURE_2D,n,v)});
  gl.pixelStorei(gl.UNPACK_ALIGNMENT,1);const n=new Uint8Array(1<<18);for(let i=0;i<n.length;i++)n[i]=Math.max(0,Math.min(255,128+noise[Math.random()*65536|0]*255/8));
  gl.texImage2D(gl.TEXTURE_2D,0,gl.LUMINANCE,512,512,0,gl.LUMINANCE,gl.UNSIGNED_BYTE,n)}
const wipe=()=>{if(cx)cx.clearRect(0,0,W,H);else{gl.clearColor(0,0,0,0);gl.clear(gl.COLOR_BUFFER_BIT)}};
const noise=new Float32Array(1<<16);for(let i=0;i<noise.length;i++)noise[i]=Math.sqrt(-2*Math.log(1-Math.random()))*Math.cos(6.2832*Math.random());
if(gl){chip();cv.addEventListener('webglcontextlost',e=>{e.preventDefault();U=null});cv.addEventListener('webglcontextrestored',()=>{chip();draw()})}
const r2=new Float32Array(cx?W*H:0);if(cx)for(let y=0;y<H;y++)for(let x=0;x<W;x++)r2[y*W+x]=((x-W/2)/(W/2))**2+((y-H/2)/(H/2))**2;
const vg=new Float32Array(r2.length);let vgOf=-1;
function levels(s){
  if(!C(s).ready)return C(s).levels;const h=C(s).hist;if(!h)return[0,1];const rows=h.length/256,i0=Math.min(rows-1,Math.floor(s.a/3)),i1=Math.max(i0+1,Math.min(rows,Math.ceil((s.a+s.n*s.speed)/3))),k=s.clip+':'+i0+':'+i1;if(s.lk===k)return s.lv;
  const c=new Float64Array(256);let t=0;for(let r=i0;r<i1;r++)for(let i=0;i<256;i++){c[i]+=h[r*256+i];t+=h[r*256+i]}
  let a=0,lo=-1,hi=255;for(let i=0;i<256;i++){a+=c[i];if(lo<0&&a>=t*.01)lo=i;if(a>=t*.99){hi=i;break}}
  s.lk=k;return s.lv=[lo/255,Math.max(hi/255,lo/255+.2)]}
function lut(s){const[lo,hi]=levels(s),o=new Uint8ClampedArray(256);for(let i=0;i<256;i++){let x=i/255;x=.5*x+.5*Math.min(1,Math.max(0,(x-lo)/(hi-lo)));const y=Math.min(1,Math.max(0,(x-.5)*L.contrast+.5));o[i]=255*(.75*y+.25*y*y*(3-2*y))}return o}
function paintPic(img,s,p){
  const c=C(s),t=s.n>1?Math.min(1,Math.max(0,p/(s.n-1))):0,z=(1+amt(s))**(s.zoom==='in'?t:s.zoom==='out'?1-t:0);
  const wide=c.w/c.h>9/16,bw=wide?c.h*9/16:c.w,bh=wide?c.h:c.w*16/9,x=Math.min(c.w-bw/2,Math.max(bw/2,s.focus[0]*c.w)),y=Math.min(c.h-bh/2,Math.max(bh/2,s.focus[1]*c.h)),w=bw/z,h=bh/z;
  const r=.299+L.sky*.301,g=.587-L.sky*.287,b=.114-L.sky*.014;
  if(gl){if(!U)return;
    gl.activeTexture(gl.TEXTURE0);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGB,gl.RGB,gl.UNSIGNED_BYTE,img);
    gl.activeTexture(gl.TEXTURE1);gl.texImage2D(gl.TEXTURE_2D,0,gl.LUMINANCE,256,1,0,gl.LUMINANCE,gl.UNSIGNED_BYTE,new Uint8Array(lut(s).buffer));
    gl.uniform4f(U.box,(x-w/2)/c.w,(y-h/2)/c.h,w/c.w,h/c.h);gl.uniform3f(U.mix3,r,g,b);gl.uniform1f(U.vig,L.vignette);gl.uniform1f(U.amount,L.grain);gl.uniform2f(U.off,(Math.random()*512|0)/512,(Math.random()*512|0)/512);
    gl.drawArrays(gl.TRIANGLE_STRIP,0,4);return}
  cx.drawImage(img,x-w/2,y-h/2,w,h,0,0,W,H);
  if(vgOf!==L.vignette){vgOf=L.vignette;for(let i=0;i<W*H;i++)vg[i]=Math.max(.3,1-vgOf*r2[i]/2)}
  const im=cx.getImageData(0,0,W,H),d=im.data,K=lut(s),G=L.grain*255,o=Math.random()*65536|0;
  for(let i=0,q=0;i<W*H;i++,q+=4)d[q]=d[q+1]=d[q+2]=K[(d[q]*r+d[q+1]*g+d[q+2]*b)|0]*vg[i]+noise[(i*7+o)&65535]*G;
  cx.putImageData(im,0,0)}
function draw(){if(!cur||!clips.length)return;const v=pics.get(name(cur.clip,src(cur,pos)));if(v?.img)paintPic(v.img,cur,pos);else show()}
function show(){if(!cur||!clips.length)return;if(busy){again=true;return}busy=true;again=false;const s=cur,p=pos;
  pic(s.clip,src(s,p)).p.then(v=>{if(clips[s.clip]&&v.img)paintPic(v.img,s,p)},say).finally(()=>{busy=false;if(again)show()})}

/* time */
function find(t,l=live(),n=total()){t=Math.max(0,Math.min(n-1,t));for(const s of l){if(t<s.n)return[s,t];t-=s.n}return[cur,0]}
function at(t){T=Math.max(0,Math.min(total()-1,t));const[s,p]=find(T),c=cur!==s;cur=s;pos=p;if(c)spot();place()}
function place(){
  $('track').style.transform=`translateX(${extra-px(T)}px)`;
  const c=$('clock');const t=`<b>${(T/FPS).toFixed(1)}</b>&ensp;${(total()/FPS).toFixed(1)}`;if(c&&c.t!==t)c.innerHTML=c.t=t;
  tip()}
function glide(to,ms=320){cancelAnimationFrame(anim);const from=T,x0=extra,t0=performance.now();if(calm)ms=1;
  return new Promise(done=>{const f=now=>{const k=Math.min(1,Math.max(0,(now-t0)/ms)),e=1-(1-k)**3;extra=x0*(1-e);at(from+(to-from)*e);if(k<1)anim=requestAnimationFrame(f);else{show();done()}};anim=requestAnimationFrame(f)})}
let clock=0,last=0,shown='';
function stop(){if(playing){playing=false;icons();wake()}}
function go(mode){playing=mode;last=performance.now();shown='';icons();wake();requestAnimationFrame(tick)}
function play(){if(!live().length)return;pick(null);cancelAnimationFrame(anim);extra=0;if(T>=total()-2)at(0);clock=T;go('all')}
function solo(s){cancelAnimationFrame(anim);stop();cur=s;T=startOf(s);pos=0;extra=0;spot();place();clock=0;if(calm)return show();go('one')}
function tick(now){
  if(!playing)return;const dt=Math.min(100,Math.max(0,now-last))*FPS/1000,one=playing==='one';last=now;let t=clock+dt,s,p;const l=live(),n=total();
  if(one){s=cur;p=t;if(p>=s.n){playing=false;pos=0;icons();wake();return show()}}
  else{if(t>=n)t=0;[s,p]=find(t,l,n)}
  const k=s.id+':'+Math.floor(p);if(k===shown){clock=t;requestAnimationFrame(tick);return}   // nothing new to show: the reel has 30 frames a second
  const f=src(s,p),v=pic(s.clip,f);
  if(v.img){clock=t;shown=k;if(one)pos=p;else{T=t;const c=cur!==s;cur=s;pos=p;if(c)spot();place()}paintPic(v.img,s,p)}
  for(let j=1;j<=10;j++){if(one){if(p+j<s.n)pic(s.clip,src(s,p+j))}else{const[a,b]=find((t+j)%n,l,n);pic(a.clip,src(a,b))}}
  if(!one)for(const j of[30,60]){const[a,b]=find((t+j)%n,l,n);if(!C(a).ready)continue;index(a.clip).catch(()=>{});part(a.clip,src(a,b)/chunk|0).catch(()=>{})}
  requestAnimationFrame(tick)}

/* building the two views */
const tw=()=>$('track').clientHeight*9/16||63;
const bg=(s,f)=>{const c=C(s),i=Math.max(0,Math.min(c.thumbs-1,Math.round(f/FPS/c.step)));return`background-image:url(/thumbs/${s.clip}?${c.v});background-size:${c.thumbs*100}% 100%;background-position:${c.thumbs>1?i/(c.thumbs-1)*100:0}% 0`};
function size(el,s){
  el.style.width=px(s.n)+'px';const x=px(s.a/s.speed),box=el.querySelector('.in'),w=tw();
  if(!(+box.dataset.a<=x&&+box.dataset.b>=Math.min(x+px(s.n),px(most(s))-1))){
    const i0=Math.max(0,Math.floor((x-400)/w)),i1=Math.min(Math.ceil(px(most(s))/w),Math.ceil((x+px(s.n)+400)/w));let h='';
    for(let i=i0;i<Math.max(i1,i0+1);i++)h+=`<span class="tile" style="${bg(s,(i+.5)*w/PPS*FPS*s.speed)}"></span>`;
    box.innerHTML=h;box.style.left=i0*w+'px';box.dataset.a=i0*w;box.dataset.b=i1*w}
  box.style.transform=`translateX(${-x}px)`}
function strip(on=true){
  $('track').innerHTML=live().map(s=>`<div class="sh ${on?'ready':''} ${s===sel?'sel':''}" data-id="${s.id}"><div class="clip"><div class="in"></div></div>${s===sel?'<i class="h l"></i><i class="h r"></i>':''}${s.lock?'<span class="lk"></span>':''}</div>`).join('');
  [...$('track').children].forEach(e=>size(e,byId(e.dataset.id)));$('film').classList.toggle('has',!!sel)}
function sheet(){
  const b=$('sheet'),n=live().length,w=innerWidth-32,h=innerHeight-132;let c=3,t=0;
  for(c=3;c<60;c++){t=Math.min(180,(w-(c-1)*4)/c);if(Math.ceil(n/c)*(t*16/9+4)<=h)break}
  if(t<50){c=Math.max(3,Math.floor(w/56));t=(w-(c-1)*4)/c}
  b.style.overflow=Math.ceil(n/c)*(t*16/9+4)>h+4?'hidden auto':'visible';
  b.style.gridTemplateColumns=`repeat(${Math.min(c,n)},${Math.floor(t)}px)`;
  b.innerHTML=live().map(s=>`<div class="cell ${s===sel?'sel':''}" data-id="${s.id}"><span class="tile" style="${bg(s,s.a+s.n*s.speed/2)}"></span>${s.lock?'<span class="lk"></span>':''}</div>`).join('')}
function spot(){ // the shot that is playing, in the sheet
  if(view!=='sheet'){if(cv.parentNode!==$('pic'))$('pic').prepend(cv);return}
  const b=$('sheet');b.querySelectorAll('.pop').forEach(p=>p.remove());
  for(const c of b.children){const on=+c.dataset.id===cur.id;c.classList.toggle('on',on);
    if(on){const p=document.createElement('div');p.className='pop';
      const x=(c.offsetLeft-b.firstChild.offsetLeft)/Math.max(1,b.clientWidth-2*b.firstChild.offsetLeft-c.offsetWidth),y=(c.offsetTop-b.firstChild.offsetTop)/Math.max(1,b.lastChild.offsetTop-b.firstChild.offsetTop);
      p.style.transformOrigin=`${x*100}% ${y*100}%`;p.append(cv);c.append(p)}}}
function paint(){view==='strip'?strip():sheet();spot();icons();place();if(!playing)draw()}
function icons(){
  const f=document.activeElement?.dataset?.a;
  $('tools').innerHTML=B('undo','undo','undo')+B('look','look','look')+B('mix','mix','new draft')+B('render','out','render');
  $('row').innerHTML=`<span class="t" id="clock"></span>${B('play',playing?'pause':'play',playing?'pause':'play','p')}<span class="v">${B('strip','strip','strip')}${B('sheet','sheet','sheet')}</span>`;
  const q=a=>app.querySelector(`[data-a=${a}]`);q('undo').disabled=!past.length;const m=q('mix');m.disabled=left>0;if(left){m.title='reading the clips';m.style.setProperty('--r',(1-left/clips.length)*100+'%')}q('look').setAttribute('aria-pressed',$('look').classList.contains('on'));q('keys').setAttribute('aria-pressed',$('keys').classList.contains('on'));
  q('strip').setAttribute('aria-pressed',view==='strip');q('sheet').setAttribute('aria-pressed',view==='sheet');place();
  if(f&&document.activeElement===document.body)q(f)?.focus({preventScroll:true})}

/* the icons over the clicked shot; the trash sits on its right edge */
function tip(){
  const t=$('tip');if(!sel||app.dataset.s!=='edit'||drag?.moved){t.classList.remove('on');return}
  let r,right,y;if(view==='strip'){r=el(sel)?.getBoundingClientRect();right=r?r.right:innerWidth/2+px(startOf(sel)+sel.n-T)+extra;y=$('film').getBoundingClientRect().top+4}
  else{const p=$('sheet').querySelector('.cell.sel');if(!p)return;r=(p.querySelector('.pop')||p).getBoundingClientRect();right=r.right;y=0}
  t.classList.add('on');const w=t.offsetWidth,h=t.offsetHeight;
  if(view==='sheet')y=r.top-h-6>=6?r.top-h-6:Math.min(innerHeight-h-6,r.bottom+6);
  t.style.left=Math.max(6,Math.min(innerWidth-w-6,right-w))+'px';t.style.top=Math.max(6,Math.min(innerHeight-h-6,y))+'px'}
function pick(s){if(sel===s)return;sel=s;
  if(s)$('tip').innerHTML=B('zoom','z-'+s.zoom,{in:'zooms in',out:'zooms out',none:'no zoom'}[s.zoom])+B('speed','speed',speedLabel(s),'speed',speedMark(s))+B('other','other','another moment')+B('lock',s.lock?'lock':'unlock',s.lock?'held':'hold')+B('bin','bin','remove','bin'),$('tip').querySelector('[data-a=other]').disabled=most(s)-s.n<5;
  if(view==='strip'){[...$('track').children].forEach(e=>{const on=s&&+e.dataset.id===s.id;e.classList.toggle('sel',!!on);e.querySelectorAll('.h').forEach(h=>h.remove());if(on)e.insertAdjacentHTML('beforeend','<i class="h l"></i><i class="h r"></i>')});$('film').classList.toggle('has',!!s)}
  else[...$('sheet').children].forEach(e=>e.classList.toggle('sel',!!s&&+e.dataset.id===s.id));
  tip()}
const repick=()=>{const s=sel;sel=null;pick(s)};
const mine=s=>{s.early=false};         // touched: the picks leave it alone
const save=()=>{past.push({seed,cur:cur.id,o:shots.map(s=>({...s}))});if(past.length>200)past.shift();dirty()};
const box=()=>view==='strip'?$('track'):$('sheet'),el=s=>box().querySelector(`[data-id="${s.id}"]`);
const rects=()=>{const m=new Map;box().querySelectorAll('[data-id]').forEach(e=>m.set(e.dataset.id,e.getBoundingClientRect()));return m};
function flow(old,ms=420,step=0){if(calm)return;let i=0;box().querySelectorAll('[data-id]').forEach(e=>{const o=old.get(e.dataset.id),r=e.getBoundingClientRect();
  if(r.right<-200||r.left>innerWidth+200)if(!o||o.right<-200||o.left>innerWidth+200)return;
  const from=o?`translate(${o.x+o.width/2-r.x-r.width/2}px,${o.y+o.height/2-r.y-r.height/2}px) scale(${o.height/r.height})`:'scale(.6)';
  if(o&&Math.abs(o.x-r.x)<1&&Math.abs(o.y-r.y)<1&&Math.abs(o.height-r.height)<1)return;
  e.animate([{transform:from,opacity:o?1:0},{transform:'none',opacity:1}],{duration:ms,easing:EASE,delay:step*i++,fill:'backwards'})})}
async function ask(f){if(held)return;held=true;app.classList.add('wait');try{await f()}catch(e){say(e)}finally{held=false;app.classList.remove('wait')}}

const DO={
  play(){playing?stop():play()},
  strip(){turn('strip')},sheet(){turn('sheet')},
  zoom(){save();mine(sel);sel.zoom={in:'out',out:'none',none:'in'}[sel.zoom];if(!sel.rate)sel.rate=.04/FPS;repick();solo(sel)},
  speed(){const s=sel;if(!s)return;const old=rects();save();mine(s);const z=amt(s),to=nextSpeed(s.speed),cf=C(s).sec*FPS,span=s.span??s.n*s.speed;let n=Math.max(1,Math.round(span/to)),maxN=Math.max(1,Math.floor((cf-s.a)/to+1e-6));n=Math.min(n,maxN);
    while(n>1&&s.a+n*to>cf+1e-9)n--;if(s.a+n*to>cf)s.a=Math.max(0,cf-n*to);
    s.speed=to;s.n=n;s.span=n*to;if(s.zoom!=='none')s.rate=z/n;repick();paint();flow(old,260);
    const b=$('tip').querySelector('[data-a=speed]');if(b&&!calm)b.animate([{transform:'scale(.94)'},{transform:'scale(1)'}],{duration:180,easing:EASE});
    solo(s)},
  other(){const s=sel;ask(async()=>{const o=await api('moment',pack(s));if(!shots.includes(s)||app.dataset.s!=='edit')return;save();mine(s);s.a=o.start*FPS;s.focus=o.focus;paint();if(!calm)el(s)?.animate([{opacity:0},{opacity:1}],400);if(sel===s)solo(s)})},
  lock(){save();mine(sel);sel.lock=!sel.lock;paint();repick()},
  async bin(){if(live().length<2)return;const s=sel,e=el(s);save();const at0=startOf(s),turnNo=past.length;mine(s);s.keep=false;pick(null);stop();
    if(view==='strip'){if(!calm){const w=e.offsetWidth;e.style.overflow='hidden';await e.animate([{width:w+'px',opacity:1,transform:'none'},{width:w+'px',opacity:0,transform:'translateY(46px) rotate(4deg)',offset:.5},{width:'0px',opacity:0,transform:'translateY(46px)',paddingRight:0}],{duration:420,easing:EASE,fill:'forwards'}).finished}if(past.length!==turnNo||app.dataset.s!=='edit')return;extra=0;at(Math.min(at0,total()-1));paint();show()}
    else{const o=rects();at(Math.min(at0,total()-1));paint();flow(o,360);show()}},
  undo(){const p=past.pop();if(!p)return;stop();const o=rects();sel=null;seed=p.seed;shots=p.o;cur=byId(p.cur);if(!cur.keep)cur=live()[0];pos=0;T=startOf(cur);extra=0;paint();flow(o);show();dirty()},
  site(){api('site').catch(say)},
  look(){$('keys').classList.remove('on');$('look').classList.toggle('on');icons()},
  keys(){$('look').classList.remove('on');$('keys').classList.toggle('on');icons()},
  mix(){ask(async()=>{stop();pick(null);const no=past.length,r=await api('draft',edit_());if(app.dataset.s!=='edit'||past.length!==no)return;save();seed=r.seed;
    shots=r.shots.map((o,i)=>o.lock?{...shots[i]}:unpack(o,shots[i].id));cur=live()[0];pos=0;T=0;extra=0;paint();
    if(!calm)box().querySelectorAll('[data-id]').forEach((e,i)=>{if(!byId(e.dataset.id).lock)e.animate([{transform:'scaleY(.05)',opacity:.2},{transform:'none',opacity:1}],{duration:420,delay:Math.min(i,20)*22,easing:EASE,fill:'backwards'})});show()})},
  render(){render()},halt(){api('stop').catch(say)},show(){api('show').catch(say)},
  open(){ask(async()=>{const r=await api('open');if(!r.cancel)load(r.total)})},
  async home(){round++;if(app.dataset.s!=='load')await flush();api('stop',{leave:true}).catch(()=>{});boot()},
  back(){run++;edit()}};
function turn(to){if(view===to)return;const o=rects(),was=playing==='all';stop();sel=null;extra=0;view=to;app.dataset.v=to;$('film').classList.remove('has');paint();flow(o,560,2);$('tip').classList.remove('on');if(was)play();else show()}

/* startup, folder, skeleton, render */
const ink=p=>{$('ink').style.strokeDasharray=p+' 200'},frame=p=>document.querySelectorAll('#frame path').forEach(e=>e.style.strokeDasharray=p+' 200');
function begin(){run++;$('word').classList.remove('on');document.querySelectorAll('#mark *').forEach(e=>e.getAnimations().forEach(a=>a.cancel()));frame(0);ink(100);$('piece').style.cssText='';state('start')}
async function boot(){
  const id=++run;stop();$('look').classList.remove('on');$('keys').classList.remove('on');$('tip').classList.remove('on');sel=null;view='strip';app.dataset.v=view;$('sheet').innerHTML='';$('pic').prepend(cv);state('boot');$('after').innerHTML='';
  $('piece').style.cssText='opacity:0;transition:none;transform:none';$('word').classList.remove('on');ink(0);frame(0);$('open-folder').innerHTML=svg('folder');
  await wait(250);if(id!==run)return;
  if(!calm)document.querySelectorAll('#frame path').forEach(e=>e.animate([{strokeDasharray:'0 200'},{strokeDasharray:'100 200'}],{duration:1000,easing:'cubic-bezier(.6,0,.2,1)'}));frame(100);await wait(1100);if(id!==run)return;
  if(!calm)document.querySelectorAll('.blade').forEach((b,i)=>b.animate([{strokeDashoffset:73},{strokeDashoffset:0,offset:.5},{strokeDashoffset:-73}],{duration:320,delay:i*110,easing:'ease-in-out'}));
  await wait(290);if(id!==run)return;frame(0);ink(100);
  if(!calm)$('piece').animate([{transform:'none',opacity:1},{transform:'translate(9px,0)',opacity:1,offset:.25},{transform:'translate(20px,90px) rotate(50deg)',opacity:0}],{duration:620,easing:'cubic-bezier(.5,0,.8,.6)'});
  $('word').classList.add('on');await wait(1250);if(id===run)begin()}
async function load(n){
  const id=++run;round++;left=0;stop();clips=[];shots=[];past=[];chunks.clear();pics.clear();cur=null;sel=null;T=0;extra=0;view='strip';app.dataset.v=view;$('look').classList.remove('on');$('sheet').innerHTML='';$('pic').prepend(cv);wipe();
  const w=px(40);$('track').innerHTML=`<div class="sh" style="width:${w}px"><div class="clip"><div class="in"></div></div></div>`.repeat(n);icons();ink(0);state('load');
  const e=[...$('track').children],seen=new Set;let x=0,want=0,over=false;
  const slide=()=>{if(id!==run||over)return;x+=(want-x)*.06;$('track').style.transform=`translateX(${-x}px)`;requestAnimationFrame(slide)};slide();
  let r;const t0=performance.now();
  try{for(;;){r=await api('status');if(id!==run)return;
    for(const[i,k,v]of r.early||[])if(!seen.has(i)&&e[i]){seen.add(i);e[i].querySelector('.in').innerHTML=`<span class="tile" style="background-image:url(/early/${i}?${v});background-size:${k*100}% 100%"></span>`.repeat(3);e[i].classList.add('ready')}
    ink(r.done/n*100);want=Math.max(0,r.done-1)*w;if(!r.running)break;await sleep(150)}
    if(r.error)throw new Error(r.error);
    await wait(Math.max(0,900-(performance.now()-t0)));const p=await api('project');if(id!==run)return;
    clips=p.clips;chunk=p.chunk;seed=p.seed;shots=p.shots.map(unpack);if(!live().length)shots.forEach(s=>s.keep=true);cur=live()[0];left=clips.filter(c=>!c.ready).length;Object.assign(L,p.look);sliders();
  }catch(err){over=true;if(id===run){say(err);begin()}return}
  over=true;strip(false);icons();T=Math.min(total()-1,x/PPS*FPS);place();
  [...$('track').children].forEach((c,i)=>setTimeout(()=>c.classList.add('ready'),calm?0:Math.min(i,40)*12));
  pic(cur.clip,src(cur,0));await wait(200);if(id!==run)return;await glide(0,900);if(id!==run)return;edit();reading();await wait(700);if(id===run&&!left&&!shots.some(s=>s.early)&&!calm&&!playing&&!sel&&!drag&&app.dataset.s==='edit'&&!document.hidden)play()}
/* the clips are read behind the edit; it says what is needed next, and when to keep still */
const nap=ms=>new Promise(r=>{wake=r;setTimeout(r,ms)});
async function reading(){
  const id=++round,on=()=>id===round&&clips.length;
  while(on()){
    const want=clips.flatMap((c,i)=>c.ready?[]:[i]),l=live(),i=Math.max(0,l.indexOf(cur)),soon=[...new Set(l.slice(i,i+3).map(s=>s.clip))];
    let r;try{r=await api('reading',{near:soon,busy:!!(playing||drag),want})}catch{await nap(1000);continue}
    if(!on())return;
    for(const k in r.ready)arrive(+k,r.ready[k]);
    if(left!==r.left){left=r.left;icons()}
    if(!left)break;await nap(400)}
  while(on()&&shots.some(s=>s.early)){
    const still=()=>on()&&!playing&&!drag&&!held&&!sel&&app.dataset.s==='edit';
    if(!still()){await nap(400);continue}
    let r;try{r=await api('picks')}catch(e){return say(e)}
    if(!still())continue;settle(r)}}
function arrive(i,d){
  Object.assign(clips[i],d,{ix:null,hist:null});
  const im=new Image;im.onload=()=>{if(clips[i]?.v!==d.v)return;box().querySelectorAll('[data-id]').forEach(e=>{const s=byId(e.dataset.id);if(s?.clip!==i)return;
    if(view==='strip'){delete e.querySelector('.in').dataset.a;size(e,s)}else e.querySelector('.tile').style.cssText=bg(s,s.a+s.n*s.speed/2)})};im.src=`/thumbs/${i}?${d.v}`;
  if(cur?.clip===i&&!playing)draw()}
function settle(r){ // the real picks take the place of every shot that wasn't touched
  const by=new Map(r.shots.map(o=>[o.clip+':'+o.part,o])),swap=l=>l.map(s=>{if(!s.early)return s;const o=by.get(s.clip+':'+s.part);return o?unpack(o,s.id):{...s,early:false}});
  const old=rects(),ids=new Set(shots.filter(s=>s.early).map(s=>s.id)),c=cur.id;seed=r.seed;shots=swap(shots);past.forEach(p=>p.o=swap(p.o));
  if(!live().length)shots.forEach(s=>s.keep=true);cur=byId(c);if(!cur.keep)cur=live()[0];pos=Math.min(pos,cur.n-1);T=startOf(cur)+pos;extra=0;paint();
  flow(old);if(!calm)box().querySelectorAll('[data-id]').forEach((e,i)=>{if(ids.has(+e.dataset.id))e.animate([{opacity:.25},{opacity:1}],{duration:420,delay:Math.min(i,20)*22,easing:EASE,fill:'backwards'})});
  show();if(past.length)dirty()}
function edit(){state('edit');ink(100);paint();show()}
async function render(){
  if(held||app.dataset.s!=='edit')return;stop();pick(null);$('look').classList.remove('on');$('keys').classList.remove('on');const id=++run;let r;
  if(view==='sheet'){view='strip';app.dataset.v='strip';paint()}
  try{await api('render',edit_())}catch(e){say(e);return}
  $('piece').style.cssText='';ink(0);$('after').innerHTML='';$('halt').innerHTML=B('halt','close','stop');state('render');
  try{for(;;){await sleep(250);r=await api('status');if(id!==run)return;if(r.total){ink(r.done/r.total*100);if(r.done){[cur,pos]=find(r.done-1);show()}}if(!r.running)break}
    if(r.error==='stopped')return DO.back();if(r.error)throw new Error(r.error)}catch(e){if(id===run){say(e);edit()}return}
  state('done');$('after').innerHTML=svg('ok','ok')+`<div>${B('back','strip','back to the strip')}${B('show','folder','show the reel')}</div>`;
  const k=$('after').querySelector('path');if(calm)k.style.strokeDashoffset=0;else k.animate([{strokeDashoffset:30},{strokeDashoffset:0}],{duration:450,delay:250,easing:'ease-out',fill:'forwards'})}

/* hands */
app.addEventListener('click',e=>{const m=e.target.closest('[data-k]');if(m){DO.keys();document.body.dispatchEvent(new KeyboardEvent('keydown',{key:m.dataset.k,shiftKey:'up'in m.dataset,bubbles:true,cancelable:true}));return}
  const b=e.target.closest('[data-a]');if(b)return b.disabled||held||DO[b.dataset.a]?.();
  const s=app.dataset.s;if($('keys').classList.contains('on')&&!e.target.closest('#keys'))return DO.keys();if(s==='boot')begin();
  else if(s==='edit'&&view==='strip'&&e.target.closest('#pic')&&!$('keys').classList.contains('on'))DO.play();
  else if(s==='edit'&&!e.target.closest('#film,#sheet,#look,#tip'))pick(null)});
const bubble=(x,s)=>{const b=$('size');b.style.display='block';b.textContent=(s.n/FPS).toFixed(2);b.style.left=x-b.offsetWidth/2+'px';b.style.top=$('film').getBoundingClientRect().top+10+'px'};
$('film').addEventListener('pointerdown',e=>{if(app.dataset.s!=='edit'||e.button||held)return;run++;cancelAnimationFrame(anim);stop();$('film').setPointerCapture(e.pointerId);
  const h=e.target.closest('.h'),el=e.target.closest('.sh'),s=el&&byId(el.dataset.id);
  drag={x:e.clientX,last:e.clientX,t:performance.now(),vel:0,T0:T,el,s,base:0,a:s?.a,n:s?.n,kind:h?(h.classList.contains('l')?'left':'right'):s&&s===sel?'move':'scrub'};
  if(h){save();mine(s);drag.moved=true;tip()}wake()});
$('film').addEventListener('pointermove',e=>{const d=drag;if(!d||d.sheet)return;const dx=e.clientX-d.x,s=d.s;if(!d.moved&&Math.abs(dx)<5)return;
  if(!d.moved){d.moved=true;if(d.kind==='move'){save();mine(s);d.el.classList.add('lift')}tip()}
  const f=Math.round(dx/PPS*FPS);
  if(d.kind==='scrub'){const now=performance.now();d.vel=.7*d.vel+.3*(e.clientX-d.last)/Math.max(1,now-d.t);d.last=e.clientX;d.t=now;if(sel)pick(null);at(d.T0-dx/PPS*FPS);show()}
  if(d.kind==='right'){s.n=Math.max(least(s),Math.min(Math.floor((C(s).sec*FPS-s.a)/s.speed+1e-6),d.n+f));s.span=s.n*s.speed;size(d.el,s);cur=s;pos=s.n-1;show();place();bubble(d.el.getBoundingClientRect().right-10,s)}
  if(d.kind==='left'){const k=Math.min(d.n-least(s),Math.max(-Math.floor(d.a/s.speed+1e-6),f));s.a=Math.max(0,d.a+k*s.speed);s.n=d.n-k;s.span=s.n*s.speed;size(d.el,s);extra=px(k);cur=s;pos=0;show();place();bubble(d.el.getBoundingClientRect().left+8,s)}
  if(d.kind==='move'){let x=dx-d.base;const swap=(o,dir)=>{const w=d.el.offsetWidth;d.base+=dir*o.offsetWidth;x=dx-d.base;const i=shots.indexOf(s);shots.splice(i,1);shots.splice(shots.indexOf(byId(o.dataset.id))+(dir>0?1:0),0,s);
      dir>0?o.after(d.el):o.before(d.el);if(!calm)o.animate([{transform:`translateX(${dir*w}px)`},{transform:'none'}],{duration:220,easing:EASE})};
    for(let o;(o=d.el.nextElementSibling)&&x>o.offsetWidth/2;)swap(o,1);for(let o;(o=d.el.previousElementSibling)&&x<-o.offsetWidth/2;)swap(o,-1);
    d.el.style.transform=`translate(${x}px,-8px)`}
});
const up=e=>{const d=drag;if(!d||d.sheet)return;drag=null;wake();$('size').style.display='none';
  if(d.kind==='scrub'&&d.moved){let vel=d.vel*(performance.now()-d.t<60?1:0);const go=()=>{if(drag||playing||Math.abs(vel)<.03)return show();vel*=.94;at(T-vel*16/PPS*FPS);show();anim=requestAnimationFrame(go)};if(!calm)go();return}
  if(!d.moved){if(e.type==='pointerup')if(d.s){pick(d.s);glide(startOf(d.s))}else pick(null);return}
  if(d.kind==='move'){const t=d.el.style.transform;d.el.style.transform='';d.el.classList.remove('lift');if(!calm)d.el.animate([{transform:t},{transform:'none'}],{duration:220,easing:EASE})}
  if(d.kind!=='move'&&d.s.n===d.n)past.pop();else dirty();
  repick();icons();glide(startOf(d.s))};
$('film').addEventListener('pointerup',up);$('film').addEventListener('pointercancel',up);
$('film').addEventListener('wheel',e=>{if(app.dataset.s!=='edit'||drag)return;e.preventDefault();stop();if(sel)pick(null);cancelAnimationFrame(anim);extra=0;at(T+(Math.abs(e.deltaX)>Math.abs(e.deltaY)?e.deltaX:e.deltaY)/PPS*FPS);show()},{passive:false});

const sh=$('sheet');let lastTap=0;
sh.addEventListener('pointerdown',e=>{if(e.button||held)return;const c=e.target.closest('.cell');if(!c){pick(null);return}const s=byId(c.dataset.id);drag={sheet:true,x:e.clientX,y:e.clientY,s,el:c,can:e.pointerType==='mouse'||s===sel}});
const carry=e=>{const d=drag;if(!d?.sheet||!d.can)return;const dx=e.clientX-d.x,dy=e.clientY-d.y;if(!d.moved&&Math.hypot(dx,dy)<6)return;
  if(!d.moved){d.moved=true;save();mine(d.s);stop();d.ox=0;d.oy=0;d.el.classList.add('lift');tip()}
  d.el.style.transform=`translate(${dx-d.ox}px,${dy-d.oy}px)`;
  const o=document.elementFromPoint(e.clientX,e.clientY)?.closest('.cell');if(!o||o===d.el||e.type==='pointermove'&&performance.now()<(d.hold||0))return;d.hold=performance.now()+180;
  const m=rects(),L0=d.el.offsetLeft,T0=d.el.offsetTop,to=shots.indexOf(byId(o.dataset.id)),from=shots.indexOf(d.s);shots.splice(from,1);shots.splice(to,0,d.s);from<to?o.after(d.el):o.before(d.el);
  d.ox+=d.el.offsetLeft-L0;d.oy+=d.el.offsetTop-T0;d.el.style.transform=`translate(${dx-d.ox}px,${dy-d.oy}px)`;m.delete(String(d.s.id));
  if(!calm)for(const c of sh.children){const a=m.get(c.dataset.id);if(!a)continue;const b=c.getBoundingClientRect();if(Math.abs(a.x-b.x)+Math.abs(a.y-b.y)>1)c.animate([{transform:`translate(${a.x-b.x}px,${a.y-b.y}px)`},{transform:'none'}],{duration:220,easing:EASE})}};
addEventListener('pointermove',carry);
addEventListener('pointerup',e=>{const d=drag;if(!d?.sheet)return;if(d.moved)carry(e);drag=null;
  if(d.moved){const t=d.el.style.transform;d.el.style.transform='';d.el.classList.remove('lift');if(!calm)d.el.animate([{transform:t},{transform:'none'}],{duration:220,easing:EASE});T=startOf(cur)+pos;icons();spot();draw();tip();dirty();return}
  stop();const two=performance.now()-lastTap<350&&cur===d.s;lastTap=performance.now();cur=d.s;pos=0;T=startOf(cur);spot();pick(d.s);place();show();if(two){turn('strip');pick(cur)}});
addEventListener('pointercancel',()=>{if(drag?.sheet){drag=null;paint()}});
sh.addEventListener('scroll',tip);

const sliders=()=>$('look').innerHTML=[['sky','sky','darker sky',0,1,.05],['contrast','look','contrast',.8,1.6,.05],['grain','gra','grain',0,.08,.005],['vignette','vig','dark edges',0,.8,.05]].map(([k,i,t,a,b,s])=>`<label title="${t}"><span class="i">${svg(i)}</span><input type="range" data-k="${k}" aria-label="${t}" min="${a}" max="${b}" step="${s}" value="${L[k]}"></label>`).join('');
$('look').oninput=e=>{L[e.target.dataset.k]=+e.target.value;if(!playing)draw();dirty()};
addEventListener('keydown',e=>{const s=app.dataset.s,k=e.key;if(s==='boot'&&(k==='Enter'||k===' '||k==='Escape')){e.preventDefault();return begin()}
  const low=k.toLowerCase(),plain=!(e.ctrlKey||e.metaKey||e.altKey);
  if(s==='start'&&low==='o'&&plain&&!held)return DO.open();if(s==='done'&&k==='Escape')return DO.back();
  if(s!=='edit'||held||drag)return;if((e.ctrlKey||e.metaKey)&&low==='z'){e.preventDefault();return DO.undo()}
  const arrow=k==='ArrowRight'||k==='ArrowLeft';if(!plain||e.target.tagName==='INPUT'&&(k===' '||k!=='Escape'&&k.length>1))return;
  const many=arrow||low==='b'||low==='e';if(e.repeat&&!many){if(k===' ')e.preventDefault();return}
  const open=$('keys').classList.contains('on');if(k==='?'){e.preventDefault();return DO.keys()}if(open&&k!=='Shift'){DO.keys();if(k==='Escape')return}
  const hit=a=>{const b=app.querySelector(`[data-a=${a}]`);if(b&&!b.disabled)return DO[a]()};
  const shot=f=>{if(!sel){stop();const c=cur;if(view==='strip')at(startOf(c));pick(c)}f()};      // nothing selected: the shot in the picture
  if(k===' '){e.preventDefault();DO.play()}
  else if((k==='Delete'||k==='Backspace')&&sel){e.preventDefault();const x=sel;DO.bin().then(()=>{if(!x.keep&&!shots.find(o=>o.id===x.id)?.keep&&!sel&&!drag&&!playing&&app.dataset.s==='edit')pick(cur)})}
  else if(k==='Escape'){if($('look').classList.contains('on'))DO.look();else pick(null)}
  else if(low==='z')shot(()=>hit('zoom'));else if(low==='v')shot(()=>hit('speed'));else if(low==='m')shot(()=>hit('other'));else if(low==='h')shot(()=>hit('lock'));
  else if(low==='b'||low==='e')shot(()=>trim(low==='b',e.shiftKey?-3:3,e.repeat));
  else if(low==='s')turn(view==='strip'?'sheet':'strip');
  else if({l:1,n:1,u:1,r:1}[low])hit({l:'look',n:'mix',u:'undo',r:'render'}[low]);
  else if(low==='o')DO.home();
  else if(arrow){e.preventDefault();const l=live(),dir=k==='ArrowRight'?1:-1;if(e.shiftKey)return shot(()=>shift(dir));
    const n=l[l.indexOf(sel||cur)+dir];if(n){stop();if(view==='strip'){pick(n);glide(startOf(n),220)}else{cur=n;pos=0;T=startOf(n);spot();pick(n);place();show()}}}});
/* the same trims and moves as by hand, a tenth of a second or one place at a time */
function trim(start,by,more){
  const s=sel,n=s.n,a=s.a;let k;
  if(start)k=Math.min(n-least(s),Math.max(-Math.floor(a/s.speed+1e-6),by));else k=n-Math.max(least(s),Math.min(Math.floor((C(s).sec*FPS-a)/s.speed+1e-6),n-by));
  if(!k)return;stop();cancelAnimationFrame(anim);if(!more)save();else dirty();mine(s);if(start)s.a=Math.max(0,a+k*s.speed);s.n=n-k;s.span=s.n*s.speed;
  extra=0;cur=s;T=startOf(s)+(start?0:s.n-1);pos=start?0:s.n-1;paint();repick();show()}
function shift(dir){
  const s=sel,l=live(),o=l[l.indexOf(s)+dir];if(!o)return;stop();cancelAnimationFrame(anim);save();mine(s);const old=rects();
  shots.splice(shots.indexOf(s),1);shots.splice(shots.indexOf(o)+(dir>0?1:0),0,s);extra=0;cur=s;pos=0;T=startOf(s);paint();repick();flow(old,220);show()}
addEventListener('keyup',e=>{if(e.key===' '&&app.dataset.s==='edit')e.preventDefault()});
/* the folder's real path only reaches the server, through the window's own drop event */
addEventListener('dragover',e=>{e.preventDefault();app.classList.add('over')});addEventListener('dragleave',()=>app.classList.remove('over'));
addEventListener('dragenter',flush);addEventListener('drop',e=>{e.preventDefault();app.classList.remove('over')});
window.cutsDropped=r=>r.error?say(r.error):load(r.total);
addEventListener('resize',()=>{if(app.dataset.s==='edit'&&!drag)paint()});
document.addEventListener('visibilitychange',()=>{if(document.hidden){stop();flush()}});
const releaseGL=()=>{if(!gl)return;try{gl.finish();gl.getExtension('WEBGL_lose_context')?.loseContext()}catch{}};
addEventListener('pagehide',releaseGL);addEventListener('beforeunload',releaseGL);
addEventListener('contextmenu',e=>e.preventDefault());
$('help').innerHTML=B('keys','keys','shortcuts');
$('keys').innerHTML=HELP.map(g=>`<div>${g.map(([t,k,key,up])=>`<button data-k="${key||k}"${up?' data-up':''}>${t}<span>${k}</span></button>`).join('')}</div>`).join('');
sliders();boot();
})();
