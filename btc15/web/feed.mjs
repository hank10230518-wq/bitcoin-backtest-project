import {BAR,parseBars} from './engine.mjs';
const base='https://www.okx.com/api/v5/market/';
async function query(path) {
  const response=await fetch(base+path,{cache:'no-store',signal:AbortSignal.timeout(8000)});
  if (!response.ok) throw Error('OKX 行情暫時無法連線');
  const body=await response.json();
  if(body.code!=='0'|| !body.data?.length) throw Error('OKX 未回傳行情');
  return body.data;
}
const candlePath='?instId=BTC-USDT&bar=15m&limit=300';
export async function refresh(prior, from) {
  const recent=await query('candles'+candlePath);
  const fresh=parseBars(recent);
  const current=fresh.at(-1);
  if (current.time!==Math.floor(Date.now()/BAR)*BAR || current.closed)
    throw Error('正在等候 OKX 發布新 K 線');
  const history=new Map(prior.filter(b=>b.closed).map(b=>[b.time,b]));
  for(const bar of fresh) history.set(bar.time,bar);
  const earliest=Math.min(current.time-1500*BAR,from==null?Infinity:from-1500*BAR);
  let cursor=fresh[0].time;
  while(cursor>earliest) {
    if(history.has(cursor-BAR)) {cursor-=BAR;continue;}
    const page=parseBars(await query('history-candles'+candlePath+'&after='+cursor));
    if(page.at(-1).time!==cursor-BAR || !page.at(-1).closed) throw Error('OKX 歷史行情缺漏');
    for(const bar of page) history.set(bar.time,bar);
    cursor=page[0].time;
  }
  return [...history.values()].filter(b=>b.time>=earliest && b.time<=current.time).sort((a,b)=>a.time-b.time);
}

export function quotes(onQuote) {
  let latest=0, pending=false;
  function accept(tick) {
    if (+tick.ts<=latest || !Number.isFinite(+tick.last) || +tick.last<=0 || Math.abs(Date.now()-Number(tick.ts))>60000) return;
    latest=+tick.ts;
    onQuote({price:+tick.last,open:+tick.open24h,high:+tick.high24h,low:+tick.low24h,vol:+tick.vol24h,time:latest});
  }
  async function fallback() {
    if (pending || Date.now()-latest<3200) return;
    pending=true;
    try {accept((await query('ticker?instId=BTC-USDT'))[0]);}
    catch { /* The page displays the last successful timestamp. */ }
    finally {pending=false;}
  }
  function connect() {
    const socket=new WebSocket('wss://ws.okx.com:8443/ws/v5/public');
    socket.onopen=()=>socket.send(JSON.stringify({op:'subscribe',args:[{channel:'tickers',instId:'BTC-USDT'}]}));
    socket.onmessage=event=>{
      if(event.data==='pong') return;
      const tick=JSON.parse(event.data).data?.[0];
      if (tick?.instId==='BTC-USDT') accept(tick);
    };
    const ping=setInterval(()=>{if(socket.readyState===1) socket.send('ping');},20000);
    socket.onclose=()=>{clearInterval(ping);setTimeout(connect,12000);};
  }
  fallback();
  setInterval(fallback,3000);
  try {connect();} catch { /* REST fallback remains active. */ }
}
