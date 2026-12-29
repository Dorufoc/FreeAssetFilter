import {stageSize,setupCanvas,loadFonts,loadImage,clamp,lerp as L,seg,ease,bezier,TAU} from './motion.js';
import {DUR,events as E,EXT,BOX,DROPTIMES} from './timeline.js';
window.READY=false;
window.DUR=DUR;
const {W,H}=stageSize(),ctx=setupCanvas(document.querySelector('#film'),W,H,{alpha:false,willReadFrequently:true});
const PI=Math.PI, U=Math.min(W/1920,H/1080), C='#102346',A='#065bc9',B='#365275',F='#fff';
const names='font archive silk0 silk1 silk2 silk3 silk4 logo media cover fluid aurora mp4 mov mkv speed sea moon sun album code dark ball synced choice success'.split(' ');
const [take,images]=await Promise.all([
  fetch('assets/takes.json').then(r=>r.json()),
  Promise.all(names.map(n=>loadImage('assets/'+n+'.png'))),
  loadFonts(['600 124px "Segoe UI Variable Display"','600 124px "Segoe UI"','400 100px "Microsoft YaHei UI"','700 100px "Microsoft YaHei UI"'])
]);
const I=Object.fromEntries(names.map((n,i)=>[n,images[i]]));
[I.blue,I.red,I.purple]=await Promise.all([0,1,2].map(n=>loadImage('assets/land'+n+'.jpg')));
const cache=new Map();
async function live(tag,sec,clock=false){
  const a=take[tag],d=clock?sec-a[0][1]:sec;
  let lo=0,hi=a.length-1;
  while(lo<hi){const j=(lo+hi)>>1;if(a[j][0]<d)lo=j+1;else hi=j;}
  if(lo>0&&Math.abs(a[lo-1][0]-d)<Math.abs(a[lo][0]-d))lo--;
  const key=a[lo][2];
  if(!cache.has(key)){
    if(cache.size>12)cache.delete(cache.keys().next().value);
    cache.set(key,loadImage('assets/live/'+key));
  }
  return cache.get(key);
}
const save=()=>ctx.save(),restore=()=>ctx.restore();
const rad=(x,y,r)=>{ctx.beginPath();ctx.arc(x,y,Math.max(0,r),0,TAU)};
const path=(x,y,w,h,r=0)=>{ctx.beginPath();ctx.roundRect(x,y,w,h,r)};
const rect=(x,y,w,h,color,r=0)=>{ctx.fillStyle=color;path(x,y,w,h,r);ctx.fill()};
const at=(x,y,z=1,angle=0)=>{ctx.translate(x,y);ctx.scale(z,z);ctx.rotate(angle)};
const fade=a=>ctx.globalAlpha*=clamp(a);
const soft=bezier(.46,0,.14,1);
const p=(t,a,b,f=soft)=>f(seg(t,a,b)),q=(t,a,b)=>p(t,a,b,ease.outQuart);
const curve=(t,a,b)=>p(t,a,b,ease.inOutSine);
function keys(t,arr){
 let prev=arr[0];
 for(const next of arr.slice(1)){
  if(t<=next[0])return prev.slice(1).map((v,i)=>L(v,next[i+1],p(t,prev[0],next[0])));
  prev=next;
 }
 return prev.slice(1);
}

const ui='"Segoe UI Variable Display","Segoe UI","Microsoft YaHei UI",sans-serif';
const chinese='"Microsoft YaHei UI","Microsoft YaHei",sans-serif';
const win=(t,a,b,d=.4)=>q(t,a,a+d)*(1-p(t,b-d,b));
function label(str,x,y,size,color=C,align='left',font=chinese,wt=400){
 ctx.font=wt+' '+size+'px '+font;ctx.fillStyle=color;ctx.textAlign=align;ctx.textBaseline='middle';ctx.fillText(str,x,y);
}
function latin(str,x,y,size,color=C,align='left',weight=600){
 label(str,x,y,size,color,align,ui,weight)
}
function line(str,x,y,size,t,start,color=C,align='left',weight=400){
 const k=q(t,start,start+.62);
 if(k<=0)return;
 save();fade(k);label(str,x,y+(1-k)*size*.52,size,color,align,chinese,weight);restore()
}
function gradient(x,y,w,h,...colors){
 const g=ctx.createLinearGradient(x,y,x+w,y+h);
 colors.forEach((c,i)=>g.addColorStop(i/(colors.length-1),c));return g
}
const azure=(x,y,w,h)=>gradient(x,y,w,h,'#163ec5','#006fe0','#0086b1');
function glow(x,y,r,c,alpha=1,aspect=1){
 save();fade(alpha);at(x,y);ctx.scale(1,aspect);
 const g=ctx.createRadialGradient(0,0,0,0,0,r);g.addColorStop(0,c);g.addColorStop(1,c+'00');
 rect(-r,-r,r*2,r*2,g);restore()
}
function stroke(col,width,amt=1){
 save();fade(amt);ctx.strokeStyle=col;ctx.lineWidth=width;ctx.lineCap='round';ctx.lineJoin='round';ctx.stroke();restore()
}
function shadow(x,y,w,h,r=24,color='#223e8547',blur=55,dy=26){
 save();ctx.shadowBlur=blur*U;ctx.shadowOffsetY=dy*U;ctx.shadowColor=color;
 rect(x+1,y+1,w-2,h-2,'#15243a',r);restore()
}
function edge(x,y,w,h,r=20){
 path(x+.85,y+.85,w-1.7,h-1.7,r);stroke('#f7fbff69',1.7)
}
// Parallax is driven by shot time only. No audio envelope is applied to the camera or type.
function silk(u,left=false,dx=0,dy=0,z=1,alpha=1){
 save();fade(alpha);
 if(left){ctx.translate(1920,0);ctx.scale(-1,1)}
 for(let j=0;j<5;j++){
  const move=(1-u)*(44+j*43);
  ctx.drawImage(I['silk'+j],1920+dx-1920*z+move,1080+dy-1080*z+move*(.34+.07*j),1920*z,1080*z)
 }
 restore()
}
function background(t){
 
 rect(0,0,1920,1080,gradient(100,0,1540,1050,'#eaf6ff','#d5e5ff','#c8d9ff'));
 glow(795,320,1020,'#ffffff',.91);
 glow(50,1060,1000,'#a8eefe',.68);
 const wide=p(t,32.04,32.83)*(1-p(t,35.53,36.23));
 const center=p(t,35.35,36.18)*(1-p(t,38.52,39.92))+p(t,55.54,56.93);
 const open=p(t,.12,3.74),end=p(t,56,58.8);
 const u=t<5?open:t<30?1-curve(t,5,30):t<39?curve(t,30,39):t<55?1-curve(t,39,55):end;
 const dx=85+209*center+835*wide;
 const dy=110+260*center+140*wide;
 silk(u,false,dx,dy,1.12+(.21*(1-open)),.94-.15*center);
 if(wide+center>0)silk(u,true,421-184*wide,385-117*wide,1.24,.87*clamp(wide+center));
 if(wide>0)glow(1270,529,895,'#f5faff',.97*wide,1.2);
 if(center>0){
  glow(970,420,998,'#ffffff',.85*center);
  glow(875,850,751,'#d1deff',.53*center)
 }
 const media=p(t,5.35,7.25)*(1-p(t,29.81,30.26));
 if(media>0){
  save();fade(media);rect(0,0,1920,1080,gradient(0,0,1800,1040,'#142850','#111936','#071530'));
  silk(seg(t,6,29),false,40,343,1.23,.32);
  const a=seg(t,6.5,20.4);
  glow(1490-475*a,336,1180,t<20.4?'#faaa79':'#6592ff',.43,1.07);
  glow(110,1020,1210,'#755eb9',.35);
  if(t<20.4)glow(96,154,920,'#ae637a',.2);
  restore()
 }
}
function pointer(x,y,dt=100,z=1,down=false){
 save();at(x,y,z);
 if(dt>=0&&dt<.42){
  const k=dt/.42;rad(0,0,10+52*k);ctx.strokeStyle='rgba(95,196,255,'+(1-k)+')';ctx.lineWidth=4*(1-k);ctx.stroke();
 }
 ctx.scale(.86,.86);
 ctx.shadowBlur=9*U;ctx.shadowOffsetY=4*U;ctx.shadowColor='#000a';
 ctx.beginPath();ctx.moveTo(0,0);ctx.lineTo(7,46);ctx.lineTo(18,34);ctx.lineTo(29,54);ctx.lineTo(37,49);ctx.lineTo(26,30);ctx.lineTo(43,28);ctx.closePath();ctx.lineJoin='round';ctx.lineWidth=4.5;ctx.strokeStyle='#0d1320';ctx.stroke();ctx.fillStyle='#fff';ctx.fill();restore()
}
function app(name,x,y,w,media,opacity=1){
 const h=w*1496/2327;
 save();fade(opacity);shadow(x,y,w,h,17);path(x,y,w,h,17);ctx.clip();
 ctx.drawImage(I[name],x,y,w,h);
 if(media){const [u,v,a,b]=BOX,z=w/2327;ctx.drawImage(media,x+u*z,y+v*z,a*z,b*z)}
 edge(x,y,w,h,17);restore()
}
function crop(img,box,x,y,w,r=13){
 const [sx,sy,sw,sh]=box,h=w*sh/sw;
 save();path(x,y,w,h,r);ctx.clip();ctx.drawImage(img,sx,sy,sw,sh,x,y,w,h);restore()
}

function icon(id,x,y,c){
 save();at(x,y);
 const draw=(s,w=4.2)=>{ctx.lineWidth=w;ctx.lineCap='round';ctx.lineJoin='round';ctx.strokeStyle=c;ctx.stroke(new Path2D(s))};
 if(id===0){
  draw('M-27 20 A31 31 0 1 1 27 20 L-27 20 Z M0 -22 v6 M-17 -15 l4 5 M-24 1 h6 M24 1 h-6 M0 5 L16 -14');
  rad(0,5,5.5);ctx.fillStyle=c;ctx.fill()
 }else if(id===1){
  draw('M0 -28 V26 M-15 26 H15 M-26 -15 L26 -22 M-22 -15 L-34 7 H-10 Z M22 -21 L10 1 H34 Z M-34 7 Q-22 25 -10 7 M10 1 Q22 19 34 1',3.8)
 }else{
  draw('M-20 20 C-40 -21 3 -14 24 -29 C33 -2 24 34 -12 24 M-29 30 Q-12 10 12 -6')
 }
 restore()
}
// This is vector editorial artwork based on the same option names and order as the app.
function selector(x,y,w,h,selection,audio=false){
 const gap=audio?6:13, size=(w-gap*2)/3;
 const sy=y-h/2, radius=audio?19:42, active=x+gap+selection*size, ah=h-gap*2;
 save();ctx.shadowColor=audio?'#0e10264a':'#3858ae43';ctx.shadowBlur=(audio?23:66)*U;ctx.shadowOffsetY=(audio?10:29)*U;
 const base=audio?'#ffffff20':gradient(x,sy,w*.19,h*1.35,'#ffffffea','#e8f2ffe8','#dce7ffef');
 rect(x,sy,w,h,base,radius);restore();
 path(x+1,sy+1,w-2,h-2,radius);stroke(audio?'#ffffff53':'#ffffffed',audio?1.5:2.6);
 for(let i=1;i<3;i++)rect(x+gap+size*i-1,y-h*.17,2,h*.34,audio?'#ffffff37':'#6e85ad46',1);
 function labels(col){
   for(let i=0;i<3;i++){
    const mid=x+gap+(i+.5)*size;
    if(!audio)icon(i,mid-82,y,col);
    label((audio?['流体','极光','模糊封面']:['性能','均衡','省电'])[i],mid+(audio?0:50),y+(audio?-1:-2),audio?32:62,col,'center')
   }
 }
 labels(audio?F:'#263b62');
 const fill=audio?gradient(active,y-40,size,ah,'#ffffff','#daeaff'):gradient(active,y-ah*.5,size,ah,'#007eea','#0967d6','#254bc2');
 save();ctx.shadowBlur=(audio?9:24)*U;ctx.shadowColor='#064bc84c';ctx.shadowOffsetY=(audio?3:11)*U;
 rect(active,sy+gap,size,ah,fill,radius-gap*.68);restore();
 path(active,sy+gap,size,ah,radius-gap*.68);stroke('#ffffff61',1.7);
 save();ctx.clip();labels(audio?'#19376a':F);restore()
}
const atlas=[
 ['sea','图片','JPG'],['mp4','视频','MP4'],['album','文档','PDF'],['code','代码','PY'],
 ['sun','图片','JPG'],['aurora','音频','MP3'],['font','字体','TTF'],['mkv','视频','MKV'],
 ['moon','图片','JPG'],['mov','视频','MOV'],['archive','压缩包','ZIP'],['fluid','音频','MP3']
];
function previewCard(i,x,y,w,captions=true,angle=0){
 const [key,title,ext]=atlas[(i%12+12)%12];
 save();at(x,y,w/500,angle);
 const sw=500,sh=274;
 shadow(-250,-137,sw,sh,19,"#0f357642",38,18);
 rect(-250,-137,sw,sh,'#101826',16);path(-250,-137,sw,sh,16);ctx.clip();
 const [sx,sy,pw,ph]=key==='album'?[849,194,1396,781]:['mp4','mov','mkv'].includes(key)?[878,182,1339,754]:BOX;
 if(I['v_'+key])ctx.drawImage(I['v_'+key],89,0,1339,754,-250,-137,500,274);
 else ctx.drawImage(I[key],sx,sy,pw,ph,-250,-137,500,274);
 if(captions>0){
  fade(captions);
  const g=ctx.createLinearGradient(0,9,0,124);
  g.addColorStop(0,'#00091500');g.addColorStop(1,'#020911ed');rect(-250,9,500,130,g);
  label(title,-218,90,35,F);latin(ext,-85,89,38,'#d7f5ff','left')
 }
 edge(-250,-137,sw,sh,16);restore()
}

async function intro(t){
 [I.v_mp4,I.v_mov,I.v_mkv]=await Promise.all(['mp4','mov','mkv'].map(tag=>live(tag,t)));
 const leave=p(t,2.94,3.67),intro=q(t,-.19,1.29);
 save();fade(1-leave);
 save();at(1494+82*(1-intro)+840*leave,545,1,-.088);
 const step=137*t+211*q(t,0,1.78);
 // The two lanes keep moving; the number and the wordmark share a fixed baseline.
 for(let j=0;j<2;j++){
  for(let i=-5;i<=5;i++){
    const y=i*306+(j?step-150:-step);
    if(Math.abs(y)>=957)continue;
    const xx=j?256:-255, lineY=545+.99613*y-.08789*xx+96;
    const visible=curve(lineY,58,151)*(1-curve(lineY,962,1030))*(1-p(t,2.96,3.23));
    previewCard(i+(j?6:0),xx,y,478,visible);
  }
 }
 restore();
 save();fade(1-p(t,2.97,3.32));at(-590*leave,0);
 ctx.drawImage(I.logo,129,166,103,103);latin('Sopeek',257,210,89,C);
 const n=q(t,-.3,.86);
 save();fade(n*2);at(0,46*(1-n));
 latin('100+',103,464,233,azure(94,343,476,198));
 label('种格式',649,501,88,C,'left',chinese,400);
 restore();
 line('一个窗口预览',125,683,110,t,-.24,C,'left',700);
 line('图片、音视频、文档、代码…',132,852,44,t,.53,B);
 restore();restore()
}
function start(t,media){
 const k=p(t,2.96,3.72),zoom=p(t,4.22,5.12),z=p(t,5.45,6.54);
 const w=L(L(1478,2780,zoom),1610,z);
 const x=L(L(742,170,zoom),155,z)+1220*(1-k),y=L(L(86,27,zoom),22,z);
 save();fade(1-p(t,4.23,4.76));
 line('点开',120,428,114,t,3.22);
 line('一首歌',113,582,136,t,3.31,A,'left',700);
 restore();
 app(t<E.play?'media':'cover',x,y,w,media);
 const cursor=keys(t,[[3.42,223,888],[4.31,328,508],[4.66,419,428],[5.32,542,388],[5.55,542,388],[6.21,750,760]]);
 save();fade(q(t,3.59,3.91)*(1-p(t,5.77,6.22)));
 pointer(x+cursor[0]*w/2327,y+cursor[1]*w/2327,t-E.play,1.07);restore()
}
function audio(t,im){
 const first=t<E.fluid,fluid=!first&&t<E.aurora;
 const enter=p(t,6.54,7.46),exit=p(t,19.51,20.4);
 const hero=p(t,10.37,11.54)*(1-p(t,16.85,18.13));
 const show=Math.max(hero,exit);
 if(enter<1){
  save();fade(1-p(t,6.54,7.06));app('cover',155-434*enter,22,1610,im);restore()
 }
 const w=L(L(1049.6,1145,enter),1950+86*curve(t,11.3,17.64),show);
 const ht=w*851/1517;
 const x=L(L(700.9,1286-w/2,enter),960-w/2,show);
 const y=L(L(147.9,540-ht/2,enter),540-ht/2,show);
 const text=first?['让音乐','有了颜色']:fluid?['封面配色','流动起来']:['极光随','节拍起伏'];
 const st=first?6.98:fluid?8.4:17.61;
 save();fade(p(t,6.96,7.42)*(1-p(show,0,.116)));
 save();if(first)fade(1-p(t,8.14,8.4));
 line(text[0],97,368,98,t,st,F);
 line(text[1],94,498,107,t,st+.08,gradient(93,490,443,10,'#ffdcac','#ffb69d'),'left',700);
 restore();
 const v=2-2*p(t,8.19,8.67)+p(t,13.01,13.49);
 selector(99,705,541,94,v,true);
 restore();
 shadow(x,y,w,ht,27,'#070c2699',82,30);
 crop(im,[0,0,1517,851],x,y,w,27);edge(x,y,w,ht,27);
 if(hero>0){
  save();fade(p(hero,.73,1));
  rect(0,0,1920,296,gradient(0,0,0,296,'#27111cab','#29111c00'));
  save();if(fluid)fade(1-p(t,12.93,13.2));
  line(fluid?'流体背景':'极光频谱',105,127,74,t,fluid?10.88:13.18,F);restore();
  selector(1288,132,541,94,v,true);
  restore()
 }
}
const vidTags=['mp4','mov','mkv'],tints=['#88effd','#ffca80','#dcc3ff'];
async function cinema(t,tag,im){
 const ix=vidTags.indexOf(tag),entry=[E.cinema,E.mov,E.mkv][ix];
 const k=p(t,21.12,21.97),men=p(t,25.98,26.85),c=tints[ix];
 const ww=L(1218,1320,men),x=L(601,546,men),hh=ww*851/1517,y=536-hh/2;
 save();fade(p(t,21.18,21.87));
 line('视频预览',103,308,77,t,21.12,F);
 const u=q(t,entry,entry+.44);
 save();fade(u);latin(tag.toUpperCase(),96,455+28*(1-u),151,c);restore();
 save();fade(1-p(t,25.92,26.25));
 for(let j=0;j<3;j++){
   const active=j===2-ix,bx=104+j*140,by=608;
   crop(I[tag],[45+141*j,286,133,193],bx,by,119,10);
   if(active){path(bx,by,119,172,10);stroke(c,2.8)}
 }
 const [mx,my]=keys(t,[[21.17,515,814],[22,461,656],[22.24,461,656],[22.8,317,656],[24.6,317,656],[25.2,173,656],[25.97,173,656]]);
 if(t<25.98)pointer(mx,my,t-entry,1);
 restore();
 save();fade(p(t,26.25,26.72));line('倍速播放',105,623,59,t,26.25,F);
 latin('0.5× – 3×',101,725,80,c);restore();
 shadow(x,y,ww,hh,24,'#04091c96',74,28);
 crop(im,[0,0,1517,851],x,y,ww,24);edge(x,y,ww,hh,24);restore();
 if(k<1){
   const trip=await Promise.all(vidTags.map((n,i)=>i===0?im:live(n,.53+t-20.4)));
   save();fade(1-p(t,21.19,21.88));
   for(let j=0;j<3;j++){
    save();
    const px=320+j*640+590*k*(j-1);
    path(px-318,-5,636,1090);ctx.clip();
    const size=2340-214*curve(t,20.4,21.95);
    ctx.drawImage(trip[j],px-size/2,540-size*.25,size,size*851/1517);
    rect(px-319,618,638,462,gradient(0,618,0,462,'#02081a00','#02081af4'));
    latin(vidTags[j].toUpperCase(),px,876+74*(1-q(t,20.38+j*.048,20.9+j*.05)),119,tints[j],'center');
    restore()
   }
   restore()
 }
 if(men>.002){
   const [bx,by]=take.speedbutton, [sx,sy,sw,sh]=take.speedmenu;
   const f=ww/1517, px=x+(bx+32-789)*f,py=y+(by+32-182)*f;
   const nx=x+(sx-789)*f,ny=y+(sy-182)*f,kk=q(t,E.speed,E.speed+.25);
   if(t>=E.speed){
     save();fade(kk);ctx.drawImage(I.speed,nx,ny+35*(1-kk),sw*f,sh*f);restore()
   }
   const go=p(t,27.1,27.79);
   pointer(L(173,px,men)+40*go,L(656,py,men)-236*go,t-E.speed);
 }
}


function formats(t){
 const out=p(t,29.71,30.2);
 save();fade(1-out);at(-240*out,0);
 const arrive=q(t,28.07,28.9);
 save();at(390,540+49*(1-arrive));fade(arrive);
 latin('16',-12,-84,325,gradient(-150,-238,280,190,'#b2e7ff','#6dc5ff','#999eff'),'center');
 label('种视频格式',0,145,80,F,'center');restore();
 for(let j=0;j<16;j++){
   const col=j%4,row=Math.floor(j/4),entry=28.11+.064*(col+row),now=q(t,entry,entry+.57);
   save();fade(now);
   at(811+col*245,271+row*176+69*(1-now));
   latin(EXT[j],0,0,67,[0,2,3].includes(j)?'#93defe':F,'left',500);
   rect(0,76,190*now,1.5,'#c4e0ff53');restore()
 }
 restore()
}
// A staggered, isometric stack pulls together once during the Rust close-up.
function chip(t,x,y,z){
 save();at(x,y,z);
 glow(-50,40,613,'#c6eeff',.97);
 const f=curve(t,32.52,35.77);
 for(let j=3;j>=0;j--){
  const drop=q(t,32.21+(3-j)*.12,33.55+(3-j)*.12);
  const delta=(j-1.5)*(77-27*f)-84*(1-drop);
  save();at(0,delta);ctx.scale(1,.66);ctx.rotate(-PI*.25);
  if(j===3)shadow(-236,-220,466,466,65,'#1435925e',99,50);
  const colors=[['#24bff6','#126cee','#2930ae'],['#f9ffff','#9bf0ff','#1871e5'],['#5f99ef','#274bdd','#082291'],['#d2efff','#519afa','#204dde']][j];
  rect(-248,-248,496,496,gradient(-232,0,433,210,'#0071ea','#98d9ff','#384ccd','#0979e2','#0b36a8'),68);
  at(19,-19);rect(-248,-248,496,496,gradient(-225,-225,394,471,...colors),68);
  stroke('#d4f8ffe0',3);
  path(-226,-226,452,452,54);stroke('#dcfbff7a',2.3);
  if(!j){
    save();path(-246,-246,492,492,65);ctx.clip();
    const pos=L(-483,474,curve(t,32.52,35.74));
    rect(-270,-270,540,540,gradient(pos-190,-250,264,21,'#ffffff00','#e8ffff49','#ffffff00'));
    restore();ctx.rotate(PI*.25);ctx.scale(1,1.26);
    latin('Rust',0,-19,163,F,'center',600);
    latin('spk_core',0,112,45,'#d1f5ff','center',400)
  }
  restore()
 }
 restore()
}
function kernel(t){
 const grow=p(t,32.34,33.16),leave=p(t,35.57,36.08);
 save();fade(1-leave);
 chip(t,L(955,476,grow)-300*leave,538+81*(1-grow),L(1.34,1.109,grow));
 save();fade(p(t,32.73,33.15));at(925+249*(1-grow),-99*leave);
 line('Rust 原生内核',0,226,92,t,32.58,C,'left',700);
 line('扫描 1,488 个文件',5,374,64,t,32.79,B);
 const scale=q(t,32.76,33.45);
 save();fade(scale);at(-6,537+45*(1-scale));
 latin('6.7',0,0,241,azure(0,-103,350,210));latin('ms',351,46,115,A);restore();
 line('本机预热后，101 次扫描耗时中位数',5,731,43,t,33.02,B);
 line('101 次文件清单一致，支持自动回退',5,842,45,t,33.45,C);
 restore();restore()
}
function profiles(t){
 const leave=p(t,38.1,38.67);
 const selection=2-p(t,36.48,36.92)-p(t,37.08,37.52);
 save();fade(q(t,35.8,36.21)*(1-leave));
 line('三档性能，适配不同设备',960,294,96,t,35.8,C,'center');
 selector(322,546,1276,195,selection);
 line('按需切换，兼顾流畅与续航',960,795,53,t,36.04,B,'center');restore()
}

function gallery(t){
 if(t<33){
  const enter=p(t,29.76,30.27),away=p(t,32.08,32.57);
  const id=t<30.9?0:t<31.68?1:2;
  const name=['sea','album','code'][id],last=[30,30.9,31.68][id];
  const w=1590+144*curve(t,29.9,32.48);
  const x=960-w/2+1250*(1-enter)-1100*away,y=192+60*(1-enter);
  save();fade(enter*(1-away));app(name,x,y,w);
  const [cx,cy]=keys(t,[[29.8,288,859],[30.1,392,784],[30.55,392,784],[30.9,390,580],[31.32,390,580],[31.68,542,575],[32.35,898,508]]);
  pointer(x+cx*w/2327,y+cy*w/2327,t-last);
  for(let i=0;i<3;i++)label(['图片','画册','代码'][i],665+i*295,92,61,i===id?A:B,'center');
  const offset=p(t,30.76,31.14)+p(t,31.54,31.92);
  rect(614+295*offset,148,102,6,A,3);restore()
 }else{
  const enter=p(t,38.18,38.75),away=p(t,39.02,39.74),w=1470*(1-.915*away);
  const x=960-w/2+455*away,y=67+421*(1-enter)+405*away;
  save();fade(enter*(1-away));
  app('dark',x,y,w);
  const [cx,cy]=keys(t,[[38.26,858,659],[38.54,1751,341],[39.03,2145,47]]);
  pointer(x+cx*w/2327,y+cy*w/2327,t-39.04,1.12);restore()
 }
}
const fileData=[['blue','青屿.jpg'],['red','落日.jpg'],['purple','月升.jpg'],['album','画册.pdf']];
function fileArt(i,x,y,zz,ang=0,opacity=1,nameAlpha=1){
 save();fade(opacity);at(x,y,zz,ang);
 shadow(-160,-100,320,180,9);
 if(i<3)crop(I[fileData[i][0]],[0,0,2400,1350],-160,-100,320,8);
 else crop(I.album,[849,194,1396,781],-160,-100,320,8);
 edge(-160,-100,320,180,9);
 fade(nameAlpha);label(fileData[i][1],0,121,34,C,'center');restore()
}


async function desktop(t){
 const intro=p(t,39.12,39.78),drop=p(t,42.67,43.17),stage=1-p(t,48.69,49.53);
 const settle=p(t,40.23,41.46);
 const count=DROPTIMES.filter(d=>t>=d).length;
 const numberIn=count===0?0:q(t,DROPTIMES[count-1],DROPTIMES[count-1]+.48);
 save();fade(intro*stage);
 const cx=L(1390,1532,settle),cy=L(507,459,settle);
 glow(1380,509,710,'#e7faff',.56);
 save();fade(1-p(t,41.54,41.94));
 line('全局浮窗',136,304,142,t,39.42,azure(129,223,616,205),'left',700);
 line('收起主窗，继续选文件',138,469,66,t,39.59,C);restore();
 save();fade(q(t,41.73,42.16)*(1-p(t,46.5,46.98)));
 line('拖进浮窗',133,247,104,t,41.75,C);
 line('松手就入池',129,395,111,t,41.87,A,'left',700);
 restore();
 const large=L(3.87,1.9,settle);
 const r=L(cx+large*60,1726,drop),top=L(cy-large*60,116,drop),s=L(large,1.16,drop);
 let tile=I.ball;
 const ballIn=q(t,39.3,39.93);
 if(t>=41.92&&t<E.open)tile=await live('stretch',(t-41.92)*.70);
 else if(t>=E.open&&t<E.two)tile=await live('expand',(t-E.open)*.63);
 else if(t>=E.two&&t<E.three)tile=await live('two',(t-E.two)*.71);
 else if(t>=E.three&&t<E.four)tile=await live('three',(t-E.three)*.71);
 else if(t>=E.four&&t<E.close)tile=await live('four',(t-E.four)*.71);
 else if(t>=E.close)tile=await live('close',(t-E.close)*.9);


 const scale=s*(.83+.17*ballIn),ay=top,tx=r-tile.width*scale;
 if(count){
  const end=DROPTIMES[count-1];
  save();fade(numberIn);
  if(count===4){
   line('文件已收齐',123,251,103,t,46.77);
   latin('04',104,481,252,azure(101,384,321,210));
   label('个文件',445,516,80,C);
   for(let i=0;i<4;i++){
     const v=q(t,end+.09+i*.08,end+.64+i*.08);
     save();fade(v);previewCard([0,4,8,2][i],226+i*219,770+117*(1-v),195,false);restore()
   }
  }else{
   latin('0'+count,875,284+25*(1-numberIn),154,A,'center');
   label('已入池',875,411,44,C,'center')
  }
  restore()
 }
 // Live window frames are all right/top anchored, including during the stretch.
 save();ctx.shadowColor='#15368450';ctx.shadowBlur=46*U;ctx.shadowOffsetY=20*U;
 if(t<41.92){
   // Re-trace the small 120 px double-ring glyph for the macro shot; the
   // stretching panel and all subsequent states are the recorded originals.
   at(tx+60*scale,ay+60*scale,scale);
   rad(0,0,48.9);ctx.fillStyle=gradient(0,-49,0,98,'#1e222de8','#11151dee');ctx.fill();
   stroke(gradient(0,-49,0,98,'#ffffff4b','#f7fbff09','#00000099'),1.45);
   ctx.shadowColor='transparent';
   rad(7,0,10.8);stroke(F,2.5);
   ctx.beginPath();ctx.arc(-7,0,10.8,.77,TAU-.77);stroke(F,2.5);
   ctx.beginPath();ctx.arc(-7,0,10.8,-.47,.47);stroke(F,2.5);
 }else ctx.drawImage(tile,tx,ay,tile.width*scale,tile.height*scale);
 restore();
 let cursor=null;
 for(const i of [3,2,1,0]){
   const target=DROPTIMES[i],begin=i===0?41.28:target-.87;
   if(t>=target)continue;
   const lift=q(t,40.22+i*.084,40.97+i*.084);
   if(lift<=0)continue;
   const gone=DROPTIMES.slice(0,i).reduce((sum,d)=>sum+p(t,d-.15,d+.29),0);
   const fromX=296+(i-gone)*(332-16*drop)-57*drop;
   const k=curve(t,begin,target),grab=q(t,begin-.17,begin+.08);
   const fy0=736+(1-lift)*221;
   const ex=i===0?L(1445,1471,drop):1379,ey=i===0?L(464,227,drop):302+i*135;
   const fx=L(fromX,ex,k);
   const fy=L(fy0,ey,k)-(i===0?62:-6)*Math.sin(PI*k)-43*grab*(1-k);
   fileArt(i,fx,fy,(.88+.09*grab-.61*k**3),0,lift*(1-p(k,.45,.814)),1-p(k,.04,.24));
   if(t>=begin-.32&&t<target)cursor=[fx+22,fy+12,t-begin,grab>.5];
 }
 if(t<40.96){
   const [mx,my]=keys(t,[[39.64,1480,841],[40.47,786,848],[40.94,318,748]]);
   save();fade(q(t,39.88,40.31));pointer(mx,my);restore()
 }else if(cursor){
    const i=DROPTIMES.findIndex(v=>v>t),prev=DROPTIMES[i-1];
    if(i>0&&t<prev+.32){
      const k=p(t,prev,prev+.32);
      pointer(L(i===1?1493:1401,cursor[0],k),L(i===1?239:314+135*(i-1),cursor[1],k),t-prev,1.18);
    }else pointer(cursor[0],cursor[1],cursor[2],1.15,cursor[3])
 }else if(count===4){
   const pos=keys(t,[[46.8,1401,719],[47.39,1390,708],[48.59,1654,175],[49.2,1591,317]]);
   pointer(pos[0],pos[1],t-E.close,1.16)
 }else if(count)pointer(count===1?1493:1401,count===1?239:314+135*(count-1),t-DROPTIMES[count-1]);
 restore()
}

function deliver(t){
 const enter=p(t,48.77,49.62),focus=p(t,49.82,51.14),box=q(t,E.export,E.export+.59),hide=p(t,55.98,56.56);
 const w=L(1358,3060,focus),x=L(281,-498,focus),y=L(189,-1003,focus)+819*(1-enter);
 save();fade(1-hide);
 save();fade(1-box);app('synced',x,y,w);
 if(t<E.export){
   save();fade(win(t,49.03,50.54,.35));
   rect(0,0,1920,180,gradient(0,0,0,180,'#e6f4ff','#e6f4ffdf','#e6f4ff00'));
   line('4 个文件已同步到主窗',960,99,68,t,49.13,C,'center');restore();
   for(let j=0;j<4;j++){
    const z=w/2327,alpha=win(t,49.29+.16*j,50.83+.115*j,.28);
    save();fade(alpha);path(x+(798+j*103)*z,y+1064*z,99*z,157*z,10);stroke('#78ccff',3.5,.98);restore()
   }
   const [ax,ay]=keys(t,[[49.18,1030,1148],[50.07,1156,1245],[51.55,1439,1427]]);
   save();fade(q(t,49.22,49.78));pointer(x+ax*w/2327,y+ay*w/2327,t-E.export);restore();
 }
 restore();
 if(box>0){
  const success=t>=E.success,show=success?q(t,E.success,E.success+.5):box;
  const pic=success?I.success:I.choice;
  const scale=1.16,cx=1298,cy=540+61*(1-show);
  save();fade(box);
  save();fade(show);
  ctx.shadowBlur=61*U;ctx.shadowColor='#0719516b';ctx.shadowOffsetY=33*U;
  ctx.drawImage(pic,cx-.5*pic.width*scale,cy-.5*pic.height*scale,pic.width*scale,pic.height*scale);
  restore();
  if(!success){
   line('选好一组',124,322,100,t,E.export);
   line('批量导出',120,462,118,t,E.export+.13,A,'left',700);
   const [mx,my]=keys(t,[[51.6,1388,878],[52.29,1650,883],[52.97,1464,710],[54.18,cx+90,cy+48]]);
   pointer(mx,my,t-54.22,1.08)
  }else{
   line('4 个文件',118,429,105,t,E.success);
   line('已导出',116,577,124,t,E.success+.08,A,'left',700)
  }
  for(let j=0;j<4;j++){
    const z=q(t,51.71+j*.12,52.36+j*.12);
    const go=p(t,53.85+j*.084,54.31+j*.084);
    save();fade(z*(1-go));
    previewCard([0,4,8,2][j],180+164*j+326*go,703+93*(1-z)-124*go,151,false);restore()
  }
  restore()
 }
 restore()
}
function finish(t){
 const k=p(t,56.07,57.17),intro=p(t,55.95,56.69);
 save();fade(intro);
 const x=L(960,586,k),y=L(540,423,k),size=L(385,227,k);
 save();ctx.shadowColor='#1c56a92b';ctx.shadowBlur=36*U;ctx.shadowOffsetY=17*U;
 ctx.drawImage(I.logo,x-size/2,y-size/2,size,size);restore();
 save();fade(q(t,56.61,57.31));
 latin('Sopeek',x+size/2+43,401,207,C,'left',600);restore();
 line('开源的 Windows 文件预览与管理工具',960,647,55,t,56.79,C,'center');
 save();fade(q(t,57.01,57.49));latin('github.com/Dorufoc/FreeAssetFilter',960,771,48,A,'center',500);restore();
 restore()
}
async function render(t){
  save();ctx.scale(U,U);
  try{
    background(Math.min(t,E.finish));
    if(t<3.74)await intro(t);
    if(t>=2.93&&t<6.54){
      if(t<3.74){save();fade(p(t,2.93,3.74))}
      await start(t,t>=E.play?await live('cover',t,true):null);
      if(t<3.74)restore()
    }
    if(t>=6.54&&t<E.cinema){
      const tag=t<E.fluid?'cover':t<E.aurora?'fluid':'aurora';
      audio(t,await live(tag,t,true));
    }
    if(t>=E.cinema&&t<E.formats){
      const [tag,a]=t<E.mov?['mp4',E.cinema]:t<E.mkv?['mov',E.mov]:['mkv',E.mkv];
      await cinema(t,tag,await live(tag,t-a+.08));
    }
    if(t>=E.formats&&t<30.28)formats(t);
    if(t>=29.76&&t<32.54)gallery(t);
    if(t>=32.4&&t<36.1)kernel(t);
    if(t>=35.86&&t<38.74)profiles(t);
    if(t>=38.18&&t<39.68)gallery(t);
    if(t>=39.04&&t<49.45)await desktop(t);
    if(t>=48.81&&t<56.58)deliver(t);
    if(t>=55.95)finish(t);
  }finally{restore()}
}
window.render=render;
await render(0);
window.READY=true;
