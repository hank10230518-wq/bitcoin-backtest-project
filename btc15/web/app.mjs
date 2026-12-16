import {BAR,strategies,markets,names,parseBars,indicators,advance,portfolio,equity,newAccount} from './engine.mjs';
import {evaluate} from './signals.mjs';
import {refresh,quotes} from './feed.mjs';
import {chart} from './chart.mjs';

const $=id=>document.getElementById(id);
const fmt=(n,d=2)=>Number.isFinite(n)?n.toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d}):'—';
const signed=n=>(n>0?'+':'')+fmt(n);
const color=n=>n>0?'up':n<0?'down':'';
const money=(n,end='')=>'<em class="'+color(n)+'">'+signed(n)+end+'</em>';
const stamp=t=>new Date(t+28800000).toISOString().slice(5,16).replace('T',' ');
const clock=t=>new Date(t+28800000).toISOString().slice(11,19);
const label=s=>s.layer+' · '+s.components.join(' + ');
const specFor=id=>strategies.find(s=>s.id===id);
const storageKey='btc-lab-15-v1-20261216';
const read=()=>JSON.parse(localStorage.getItem(storageKey)||'null');
const config=await fetch('config.json').then(r=>r.json());
const results=await fetch('results.json').then(r=>r.json());
let bars=parseBars(await fetch('history.json').then(r=>r.json()));
let rows=indicators(bars,config);
let spec=specFor(results[0].id), tab='lots', group='all';
let book=read(),tick=null, synced=0, fetching=false, retryAt=0;
const current=()=>book?.accounts[spec.id]??newAccount(config.initial_cash);
const mark=()=>tick && Date.now()-tick.time<60000 ? tick.price : bars.at(-1).close;
const notice=text=>{$('notice').hidden=!text;$('notice').textContent=text;};
const table=(titles,lines)=>'<table><thead><tr>'+titles.map(t=>'<th>'+t+'</th>').join('')+
  '</tr></thead><tbody>'+lines.map(cells=>'<tr>'+cells.map(v=>'<td>'+v+'</td>').join('')+'</tr>').join('')+'</tbody></table>';
const link=s=>'<button data-id="'+s.id+'">'+label(s)+'</button>';
function showPage(name) {
  for(const button of document.querySelectorAll('[data-page]')) {
    const active=button.dataset.page===name;
    button.classList.toggle('selected',active);
    $(button.dataset.page).hidden=!active;
  }
}
function selectStrategy(id) {
  spec=specFor(id);
  $('strategy').value=id;
  render();
}
$('strategy').innerHTML=['D','C','B'].map(layer=>'<optgroup label="'+({D:'D · 成交量與市況',C:'C · 成交量',B:'B · 指標組合'})[layer]+'">'+
  strategies.filter(s=>s.layer===layer).map(s=>'<option value="'+s.id+'">'+label(s)+'</option>').join('')+'</optgroup>').join('');
$('strategy').value=spec.id;
$('strategy').onchange=event=>selectStrategy(event.target.value);
document.addEventListener('click',event=>{
  const target=event.target.closest('button');
  if(!target) return;
  const {page,id,tab:chosen,filter}=target.dataset;
  if(page) showPage(page);
  if(id) {selectStrategy(id);showPage('market');window.scrollTo(0,0);}
  if(chosen) {
    tab=chosen;
    document.querySelectorAll('[data-tab]').forEach(b=>b.classList.toggle('selected',b===target));
    ledger();
  }
  if(filter) {
    group=filter;
    document.querySelectorAll('[data-filter]').forEach(b=>b.classList.toggle('selected',b===target));
    rankings();
  }
});
function prices() {
  const fresh=tick && Date.now()-tick.time<60000;
  const last=bars.at(-1), day=bars.slice(-96);
  const price=mark();
  const change=(price/(fresh?tick.open:day[0].open)-1)*100;
  $('price').textContent=fmt(price);
  $('change').innerHTML=money(change,'%')+' · 24h';
  $('high').textContent=fmt(fresh?tick.high:Math.max(...day.map(b=>b.high)));
  $('low').textContent=fmt(fresh?tick.low:Math.min(...day.map(b=>b.low)));
  $('vol').textContent=fmt(fresh?tick.vol:day.reduce((v,b)=>v+b.volume,0),1);
  $('quoteTime').textContent=fresh?'報價 '+clock(tick.time):'K 線 '+stamp(last.time);
  const value=equity(current(),price);
  $('equity').textContent=fmt(value);
  $('pnl').innerHTML=money(value-config.initial_cash);
  $('cash').textContent=fmt(current().cash);
}
function ledger() {
  const a=current();
  if (tab==='all') {
    $('ledger').innerHTML=table(['策略','權益 USDT','已實現','持倉','平倉','勝率'],results.map(r=>{
      const item=book?.accounts[r.id]??newAccount(config.initial_cash);
      return [link(specFor(r.id)),fmt(equity(item,mark())),money(item.realized),item.lots.length,item.closed.length,
        item.closed.length?fmt(100*item.wins/item.closed.length)+'%':'—'];
    }));
    return;
  }
  const trades=a[tab];
  if(!trades.length) {
    $('ledger').innerHTML='<div class="empty"><span>≡</span>'+(tab==='lots'?'目前沒有持倉':'尚無平倉紀錄')+'</div>';
    return;
  }
  const open=tab==='lots';
  $('ledger').innerHTML=table(['進場時間 / 條件','方向','成交價',open?'停利':'出場價',open?'停損':'平倉原因',open?'浮動損益':'淨損益'],
    [...trades].reverse().map(t=>[
      stamp(t.time)+'<small>'+spec.components.join(' + ')+' · '+markets[t.regime]+' · CCI '+fmt(t.cci,1)+' · 量比 '+fmt(t.ratio)+'</small>',
      '<em class="'+color(t.dir)+'">'+(t.dir>0?'多':'空')+' '+t.lev+'×</em>',fmt(t.price),
      fmt(open?t.target:t.exit),open?fmt(t.stop):names[t.reason],money(open?(mark()-t.price)*t.qty*t.dir-t.fee:t.pnl)
    ]));
}
function signals() {
  const row=rows.at(-1);
  const before=rows.at(-2);
  const state=evaluate(row,before,spec,config);
  const prior=evaluate(before,rows.at(-3),spec,config);
  const icon=value=>value?'<em class="up">符合</em>':'<em class="down">未達</em>';
  const values={MACD:row.macd-row.macd_signal,RSI:row.rsi,BB:row.bb_middle,SAR:row.psar};
  const checks=spec.components.map(key=>[key==='BB'?'布林中線':key==='MACD'?'MACD 差值':key,fmt(values[key]),icon(row[key+'_long']),icon(row[key+'_short'])]);
  checks.push(['CCI',fmt(row.cci),icon(row.entry_quality_ok),icon(row.entry_quality_short_ok)]);
  if(spec.volume_filter)checks.push(['量比',fmt(row.volume_ratio)+'×',icon(row.volume_entry_ok),icon(row.volume_entry_ok)]);
  $('checks').innerHTML=table(['條件','收盤值','做多','做空'],checks);
  $('stamp').textContent=stamp(row.time+BAR);
  $('background').textContent='前根市況 · '+markets[row.entry_regime]+'　MFI '+fmt(before.mfi);
  const until=current().lastEntry+5*BAR;
  const side=state.long?'long':state.short?'short':null;
  let verdict=side?(prior[side]?'條件持續成立，等待重新觸發':names[side]+'條件首次成立'):'等待進場條件';
  if(spec.regime_filter && row.entry_regime==='risk') verdict='高風險市況，D 組暫停進場';
  else if(row.time+BAR<until) verdict='進場冷卻至 '+stamp(until);
  else if(!side && (row.entry_regime==='bear'||row.entry_regime==='bull')) {
    const gate=row.entry_regime==='bear'?'countertrend_long_ok':'countertrend_short_ok';
    if(!row[gate]) verdict+=' · 逆勢確認未達';
  }
  $('verdict').textContent=verdict;
}
function render() {
  prices();signals();ledger();chart(bars,rows);
  const size=spec.components.length-2;
  $('lev').textContent=spec.layer==='B'?'1×':spec.layer==='C'?(1.5+.5*size)+'×':(1.5+.5*size)+'× / 順勢 '+(2+.5*size)+'×';
  $('toggle').textContent=book?.enabled?'暫停新進場':book?'恢復自動模擬':'啟動自動模擬';
  $('toggle').classList.toggle('running',Boolean(book?.enabled));
  $('active').textContent=book?.enabled?(synced?'運行中':'等待同步'):book?'已暫停':'尚未啟動';
  $('active').className=book?.enabled && synced?'up':'';
  if(book) $('state').textContent=book.enabled?'33 組獨立模擬中。收盤確認後，按下一根開盤價模擬成交。':'已暫停 33 組新進場。持倉仍依收盤 K 線檢查停利與停損。';
}
async function locked(task) {
  if(navigator.locks)return navigator.locks.request(storageKey,task);
  return task();
}
function updateStatus() {
  const valid=synced && Date.now()-synced<45000 && bars.at(-1).time===Math.floor(Date.now()/BAR)*BAR;
  $('toggle').disabled=!valid && !book?.enabled;
  $('health').textContent=valid?'OKX 已連線':fetching?'行情同步中':'等待行情';
  $('health').className=valid?'up':'';
  $('timer').textContent=new Date(BAR-Date.now()%BAR).toISOString().slice(14,19);
  if(!valid && book?.enabled) {$('active').textContent='等待同步';$('active').className='';}
}
async function sync() {
  if(fetching) return;
  fetching=true;
  try {
    const from=read();
    const incoming=await refresh(bars,from?.pendingClose??from?.nextOpen);
    const currentBar=incoming.at(-1);
    if(currentBar.time!==Math.floor(Date.now()/BAR)*BAR) throw Error('等待當前 15 分鐘行情');
    const computed=indicators(incoming,config);
    await locked(()=>{
      const next=read();
      if(next && next.nextOpen<=currentBar.time) {
        advance(next,incoming,config,computed);
        localStorage.setItem(storageKey,JSON.stringify(next));
      }
      book=next;
    });
    bars=incoming;rows=computed;synced=Date.now();retryAt=0;
    notice('');render();
  } catch(error) {
    synced=0;retryAt=Date.now()+5000;
    notice('行情或帳本同步失敗，模擬等待重試。最後收盤 '+stamp(rows.at(-1).time+BAR)+'。'+error.message);
  } finally {fetching=false;updateStatus();}
}
$('toggle').onclick=async()=>{
  try {
    await locked(()=>{
      const existing=read();
      if(!existing?.enabled && (!synced || bars.at(-1).time!==Math.floor(Date.now()/BAR)*BAR)) throw Error('請等候行情同步');
      const next=existing??portfolio(config,bars.at(-1).time+BAR);
      if(existing) next.enabled=!existing.enabled;
      localStorage.setItem(storageKey,JSON.stringify(next));
      book=next;
      render();updateStatus();
    });
  } catch(error) {notice(error.message);}
};
window.onstorage=event=>{if(event.key===storageKey){book=read();render();}};
function rankings() {
  const chosen=results.filter(r=>group==='all'||r.id[0]===group).sort((a,b)=>b[$('sort').value]-a[$('sort').value]);
  const metric=(label,value)=>'<div class="panel"><label>'+label+'</label><strong>'+value+'</strong></div>';
  const mean=key=>chosen.reduce((sum,r)=>sum+r[key],0)/chosen.length;
  $('summary').innerHTML=metric('平均淨報酬',money(mean('ret'),'%'))+metric('平均勝率',fmt(mean('win'))+'%')+
    metric('獲利策略',chosen.filter(r=>r.ret>0).length+' / '+chosen.length)+metric('最深回撤',money(Math.min(...chosen.map(r=>r.dd)),'%'));
  $('ranking').innerHTML=table(['策略','期末權益 USDT','淨報酬','勝率','最大回撤','多單','空單'],chosen.map(r=>[
    link(specFor(r.id)),fmt(config.initial_cash*(1+r.ret/100)),money(r.ret,'%'),fmt(r.win)+'%',money(r.dd,'%'),r.long,r.short
  ]));
}
$('sort').onchange=rankings;
function download(name,data,type) {
  const a=document.createElement('a');
  a.href=URL.createObjectURL(new Blob([data],{type}));
  a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
}
$('download').onclick=()=>download('btc15-config.json',JSON.stringify(config,null,2),'application/json');
$('export').onclick=()=>{
  const data=[['策略','訊號收盤','進場時間','方向','槓桿','BTC數量','進場價','停損','停利','進場費','市況','CCI','RSI','量比','MACD差值','SAR','布林下軌','布林上軌','出場K線','出場價','出場費','原因','淨損益']];
  for(const s of strategies) {
    const a=book?.accounts[s.id];
    if(a) for(const t of [...a.closed,...a.lots]) data.push([s.id,new Date(t.signalTime+BAR).toISOString(),new Date(t.time).toISOString(),t.dir===1?'多':'空',t.lev,t.qty,t.price,t.stop,t.target,t.fee,markets[t.regime],t.cci,t.rsi,t.ratio,t.macd,t.sar,t.bbLow,t.bbHigh,t.exitTime?new Date(t.exitTime).toISOString():'',t.exit,t.exitFee,names[t.reason]??'持有中',t.pnl]);
  }
  download('btc15-ledger.csv','\ufeff'+data.map(r=>r.join(',')).join('\r\n'),'text/csv');
};
const panels=[
 ['進場指標',['MACD 快 / 慢 / 訊號','18 / 80 / 10'],['MACD 最小差距','0.4 bps'],['RSI 週期 2','多 ≤ 44 · 空 ≥ 79.6'],['布林通道','3 期 · 0.6 標準差'],['SAR 步長 / 上限','0.006 / 0.03'],['SAR 價差','92 bps'],['CCI 週期 10','多 ≤ −30 · 空 ≥ 75']],
 ['成交量與市況',['均量週期','91 根'],['C / D 最低量比','0.5×'],['逆勢量比與方向','1.2× 且同方向收盤變動'],['高風險空單','5× 且收跌'],['MFI 週期 2','牛 > 58.7 · 熊 < 53.5'],['市況量比','0.75×'],['上漲 / 下跌 / 持平門檻','35 / 24.8 / 45 bps']],
 ['下單規則',['虛擬本金','每組 1,000 USDT'],['進場','條件首次成立，下一根開盤'],['進場間隔','中間跳過 4 根 K 線'],['每筆保證金','可用現金的 3%'],['逐筆停利 / 停損','5% / 7.5%'],['單邊手續費 / 滑價','0.1% / 0.02%']],
 ['槓桿與執行',['B 組 · 指標','固定 1×'],['C 組 · 加入成交量','1.5× / 2× / 2.5×'],['D 組 · 加入市況','2× / 2.5× / 3×'],['D 組非順勢','減少 0.5×'],['D 組高風險','禁止進場'],['順勢','牛市做多、熊市做空']]
];
$('paramsBody').innerHTML=panels.map(([title,...items])=>'<section class="panel"><h2>'+title+'</h2>'+items.map(([k,v])=>'<div class="smline"><span>'+k+'</span><b>'+v+'</b></div>').join('')+'</section>').join('')+
 '<p>使用前一根市況及剛收盤的指標。槓桿依 2、3、4 個指標排列。每筆獨立，多空可同時持有。即時指標使用近期至少 1,500 根 K 線暖機，與全期回測的起算點不同。</p><p>以 OKX 現貨價格模擬槓桿。開盤先處理跳空，盤中高低點於收盤後結算，同根先判斷停損。簡化強平模型，未計資金費率及交易所最小下單量。</p>';
render();rankings();updateStatus();sync();
quotes(next=>{
  tick=next;prices();
  const bar=bars.at(-1);
  if(!bar.closed && Math.floor(tick.time/BAR)*BAR===bar.time) {
    bar.high=Math.max(bar.high,tick.price);bar.low=Math.min(bar.low,tick.price);bar.close=tick.price;
    chart(bars,rows);
  }
});
setInterval(()=>{
  updateStatus();
  if(Date.now()>=retryAt && (Date.now()-synced>15000 || bars.at(-1).time!==Math.floor(Date.now()/BAR)*BAR)) sync();
},1000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)sync();});
