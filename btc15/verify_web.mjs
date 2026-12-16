// Replay the original OKX candles through the website engine and compare 33 accounts.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {advance,parseBars,portfolio,indicators,strategies,equity} from './web/engine.mjs';
const config=JSON.parse(readFileSync(new URL('./web/config.json',import.meta.url)));
const report=JSON.parse(readFileSync(process.argv[3]));
assert.deepEqual(config,report.config);
const raw=readFileSync(process.argv[2],'utf8').trim().split(/\r?\n/).slice(1).map(line=>{
  const [stamp,...values]=line.split(',');
  return [Date.parse(stamp.replace(' ','T')),...values,null,null,'1'];
});
const bars=parseBars(raw);
const start=Date.parse('2022-01-01T00:00:00+08:00');
const accounts=portfolio(config,start);
const rows=indicators(bars,config);
const cut=bars.findIndex(b=>b.time===start)+1700;
const chunk=bars.slice(0,cut+1);
chunk[cut]={...chunk[cut],closed:false};
advance(accounts,chunk,config,rows.slice(0,cut));
const snapshot=JSON.stringify(accounts);
advance(accounts,chunk,config,rows.slice(0,cut));
assert.equal(JSON.stringify(accounts)===snapshot,true);
advance(accounts,bars,config,rows);
let mismatch=0;
for (const {id} of strategies) {
  const a=accounts.accounts[id];
  const result=[(equity(a,bars.at(-1).close)/config.initial_cash-1)*100,
    a.closed.filter(t=>t.dir===1).length,a.closed.filter(t=>t.dir===-1).length,a.wins,a.count];
  if(result.some((x,k)=>Math.abs(x-report.strategies[id][k])>1e-6)) {
    console.log(id,result,report.strategies[id]); mismatch++;
  }
}
console.log('strategies',strategies.length,'mismatches',mismatch);
assert.equal(mismatch,0);
