import {calculate, buildStrategies, evaluate} from './signals.mjs';

export const BAR = 900000;
export const strategies = buildStrategies();
export const markets = {bull:'牛市', bear:'熊市', choppy:'盤整', risk:'高風險'};
export const names = {long:'做多', short:'做空', stop:'停損', target:'停利', liquidation:'強平'};

export function parseBars(raw) {
  const bars = raw.map(row => {
    const [time,open,high,low,close,volume] = row.slice(0,6).map(Number);
    if (!Number.isSafeInteger(time) || time%BAR || ![open,high,low,close,volume].every(Number.isFinite)
        || low<=0 || low>Math.min(open,close) || high<Math.max(open,close) || volume<0
        || !['0','1'].includes(row[8])) throw Error('OKX K 線格式異常');
    return {time,open,high,low,close,volume,closed:row[8]==='1'};
  });
  bars.sort((a,b)=>a.time-b.time);
  bars.forEach((bar,i)=>{
    if (i && bar.time-bars[i-1].time!==BAR) throw Error('K 線不連續');
    if (!bar.closed && i!==bars.length-1) throw Error('有未確認的歷史 K 線');
  });
  return bars;
}

export function newAccount(cash) {
  return {cash, lots:[], closed:[], lastEntry:0, count:0, realized:0, wins:0, peak:cash, drawdown:0};
}
export function portfolio(config, firstOpen) {
  const accounts = Object.fromEntries(strategies.map(s=>[s.id,newAccount(config.initial_cash)]));
  return {accounts, firstOpen, nextOpen:firstOpen, pendingClose:null, enabled:true};
}
export function equity(account,price) {
  return account.lots.reduce((v,lot)=>v+lot.margin+lot.dir*lot.qty*(price-lot.price),account.cash);
}

function settle(account, bar, config, gapOnly) {
  if (!account.lots.length) return;
  account.lots = account.lots.filter(lot=>{
    const {dir,stop,target,liq,qty,margin,fee,price} = lot;
    const adverse = dir===1 ? bar.low : bar.high;
    const favorable = dir===1 ? bar.high : bar.low;
    let reason, raw=bar.open;
    if (liq && dir*(raw-liq)<=0) reason='liquidation';
    else if (dir*(raw-stop)<=0) reason='stop';
    else if (dir*(raw-target)>=0) reason='target';
    else if (gapOnly) return true;
    else if (dir*(adverse-stop)<=0) { reason='stop'; raw=stop; }
    else if (dir*(favorable-target)>=0) { reason='target'; raw=target; }
    else return true;
    const exit=raw*(1-dir*config.slippage_rate);
    const exitFee=exit*qty*config.fee_rate;
    const proceeds=margin+dir*qty*(exit-price)-exitFee;
    const recovered=liq ? Math.max(0,proceeds) : proceeds;
    const pnl=recovered-margin-fee;
    account.cash+=recovered;
    account.realized+=pnl;
    account.wins+=Number(pnl>0);
    account.closed.push({...lot,exitTime:bar.time,exit,exitFee,pnl,reason});
    return false;
  });
}

function enter(account,spec,signal,previous,bar,config) {
  if (bar.time-account.lastEntry < 5*BAR || account.cash<=0) return;
  const current=evaluate(signal,previous,spec,config);
  if (!current.long && !current.short) return;
  const before=evaluate(previous,null,spec,config);
  const dir=current.long && !before.long ? 1 : current.short && !before.short ? -1 : 0;
  if (!dir) return;
  const aligned=signal.entry_regime===(dir===1?'bull':'bear');
  const tier={B:[1,1,1], C:[1.5,2,2.5], D:[2,2.5,3]}[spec.layer][spec.components.length-2];
  const lev=tier-(spec.layer==='D' && !aligned ? .5 : 0);
  const price=bar.open*(1+dir*config.slippage_rate);
  const qty=account.cash*config.trade_cash_fraction*lev/price;
  const fee=qty*price*config.fee_rate;
  const margin=qty*price/lev;
  if (margin+fee>account.cash || margin<=0) return;
  account.cash-=margin+fee;
  account.lastEntry=bar.time;
  account.count++;
  account.lots.push({time:bar.time,signalTime:signal.time,dir,price,qty,fee,margin,lev,
    regime:signal.entry_regime,rsi:signal.rsi,cci:signal.cci,ratio:signal.volume_ratio,
    macd:signal.macd-signal.macd_signal,sar:signal.psar,bbLow:signal.bb_lower,bbHigh:signal.bb_upper,
    stop:price*(1-dir*config.max_stop_loss_pct),target:price*(1+dir*config.take_profit_pct),
    liq:lev>1 ? price*(1-dir/lev)/(1-dir*(.005+config.fee_rate)) : null});
}

// Execute one open only once. The active bar supplies its open, never its signal.
// Finish its intrabar exits only on confirmation, including after reconnect.
export function advance(book,bars,config,rows) {
  const start=book.pendingClose ?? book.nextOpen;
  if (start>bars.at(-1).time) return;
  const index=bars.findIndex(b=>b.time===start);
  if (index<2) throw Error('等待補齊交易區間');
  for(let i=index;i<bars.length;i++) {
    const bar=bars[i];
    if (i && (bar.time-bars[i-1].time!==BAR || !bars[i-1].closed || !bars[i-2].closed))
      throw Error('等待上一根收盤');
    const execute=book.nextOpen===bar.time;
    if (!execute && book.pendingClose!==bar.time) throw Error('帳本時間不連續');
    for (const spec of strategies) {
      const account=book.accounts[spec.id];
      if (execute) {
        settle(account,bar,config,true);
        if (book.enabled) enter(account,spec,rows[i-1],rows[i-2],bar,config);
      }
      if (bar.closed) {
        settle(account,bar,config,false);
        const value=equity(account,bar.close);
        account.peak=Math.max(account.peak,value);
        account.drawdown=Math.min(account.drawdown,value/account.peak-1);
      }
    }
    book.pendingClose=bar.closed ? null : bar.time;
    book.nextOpen=bar.time+BAR;
  }
}
export function indicators(bars,config) {
  return calculate(bars.filter(b=>b.closed),config);
}
