const canvas=document.querySelector('#chart');
const ctx=canvas.getContext('2d');
const up='#37d6a2',down='#fc6579',muted='#8996a9',gold='#ffbf47';
let data=[], count=96, hover=null;
const enabled=id=>document.getElementById(id).getAttribute('aria-pressed')==='true';
const price=n=>n.toLocaleString('en-US',{minimumFractionDigits:1,maximumFractionDigits:1});
const time=t=>new Date(t+28800000).toISOString().slice(11,16);

export function chart(bars,rows) {
  data=bars.slice(-240).map((bar,i)=>({...rows[bars.length-Math.min(240,bars.length)+i],...bar}));
  draw();
}
function draw() {
  const width=canvas.clientWidth,height=canvas.clientHeight;
  if (!width || !height || !data.length) return;
  const scale=window.devicePixelRatio||1;
  canvas.width=width*scale;
  canvas.height=height*scale;
  ctx.scale(scale,scale);
  ctx.font='12px Segoe UI, sans-serif';
  const size=Math.min(count,Math.max(28,Math.floor(width/5)));
  const bars=data.slice(-size);
  const right=width-75, bottom=height-24, panel=bottom*.79, dx=right/bars.length;
  const bb=enabled('bb'),sar=enabled('sar');
  const bounds=bars.flatMap(b=>[b.high,b.low,bb?b.bb_upper:null,bb?b.bb_lower:null,sar?b.psar:null]).filter(Number.isFinite);
  const span=Math.max(Math.max(...bounds)-Math.min(...bounds),1);
  const top=Math.max(...bounds)+span*.08;
  const y=p=>panel*(top-p)/(span*1.16);
  const x=i=>dx*(i+.5);
  const maxVol=Math.max(1,...bars.map(b=>b.volume));
  function line(x1,y1,x2,y2,color) {
    ctx.strokeStyle=color;ctx.beginPath();ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();
  }
  ctx.textBaseline='middle';
  for(let n=0;n<=4;n++) {
    const value=top-span*1.16*n/4;
    const py=Math.max(9,y(value));
    line(0,py,right,py,'#262e39');
    ctx.fillStyle=muted;ctx.fillText(price(value),right+8,py);
  }
  const stride=Math.ceil(70/dx);
  for(let i=1;i<bars.length;i+=stride) {
    line(x(i),0,x(i),bottom,'#212834');
    ctx.fillStyle=muted;ctx.fillText(time(bars[i].time),Math.max(0,x(i)-16),height-9);
  }
  if (bb) {
    for(const key of ['bb_upper','bb_lower','bb_middle']) {
      ctx.beginPath();ctx.strokeStyle=key==='bb_middle'?'#dca954':'#708cf5';
      ctx.globalAlpha=.78;
      bars.forEach((b,i)=>{if(Number.isFinite(b[key]))ctx.lineTo(x(i),y(b[key]));});
      ctx.stroke();ctx.globalAlpha=1;
    }
  }
  bars.forEach((b,i)=>{
    const color=b.close>=b.open?up:down;
    const w=Math.max(1,dx*.64);
    line(x(i),y(b.high),x(i),y(b.low),color);
    ctx.fillStyle=color;
    ctx.fillRect(x(i)-w/2,Math.min(y(b.open),y(b.close)),w,Math.max(1,Math.abs(y(b.open)-y(b.close))));
    ctx.globalAlpha=.56;
    ctx.fillRect(x(i)-w/2,bottom,w,-b.volume/maxVol*bottom*.17);
    ctx.globalAlpha=1;
    if (sar && Number.isFinite(b.psar)) {ctx.fillStyle=gold;ctx.fillRect(x(i)-1.5,y(b.psar)-1.5,3,3);}
  });
  const last=bars.at(-1);
  const level=y(last.close),color=last.close>=last.open?up:down;
  ctx.setLineDash([4,4]);line(0,level,right,level,color);
  ctx.fillStyle=color;ctx.fillRect(right,level-10,74,20);
  ctx.fillStyle='#0b1118';ctx.fillText(price(last.close),right+7,level);
  const selected=hover===null?bars.length-1:Math.max(0,Math.min(bars.length-1,Math.floor(hover/dx)));
  const b=bars[selected];
  if (hover!==null) line(x(selected),0,x(selected),bottom,'#b2bbcc');
  ctx.setLineDash([]);
  document.getElementById('ohlc').innerHTML='<span>'+time(b.time)+'</span>'+['開','高','低','收'].map((label,i)=>
    '<span>'+label+' <em class="'+(b.close>=b.open?'up':'down')+'">'+price([b.open,b.high,b.low,b.close][i])+'</em></span>').join('');
}
for(const id of ['sar','bb']) {
  document.getElementById(id).onclick=event=>{
    event.currentTarget.setAttribute('aria-pressed',String(!enabled(id)));draw();
  };
}
document.getElementById('zoomIn').onclick=()=>{count=Math.max(24,Math.floor(Math.min(count,canvas.clientWidth/5)*.7));draw();};
document.getElementById('zoomOut').onclick=()=>{count=Math.min(240,Math.ceil(count*1.5));draw();};
canvas.onpointermove=event=>{hover=event.clientX-canvas.getBoundingClientRect().left;draw();};
canvas.onpointerleave=()=>{hover=null;draw();};
new ResizeObserver(draw).observe(canvas);
