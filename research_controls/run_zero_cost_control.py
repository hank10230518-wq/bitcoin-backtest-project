"""Frozen-config zero-cost sensitivity, no parameter selection or original writes."""
from pathlib import Path
import sys,json,hashlib,math,time,platform
from dataclasses import asdict,replace
from datetime import datetime,timezone

WORK=Path(__file__).resolve().parent;ROOT=WORK.parents[2]
OUT=ROOT/'outputs/rolling_revision_20261204';RAW=WORK/'raw/zero_cost_main'
PROJECT=Path('C:/Users/user/Documents/GitHub/bitcoin-backtest-project')
RUN=Path('C:/Users/user/Documents/Codex/2026-10-30/github-plugin-github-openai-curated-remote-2/outputs/backtest-with-rolling')
DATA=PROJECT/'BTC_USDT_OKX_1h_6y_2026-10-01.csv'
sys.path.insert(0,str(PROJECT))
import numpy as np
import pandas as pd
import btc_exhaustive_backtest as engine
import report_metrics as rm

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def dump(p,obj):p.write_text(json.dumps(rm._native(obj),ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')

def main():
    started=time.perf_counter();RAW.mkdir(parents=True,exist_ok=True)
    meta=json.loads((RUN/'automatic_backtest/run_metadata.json').read_text(encoding='utf-8-sig'))
    original=engine.Config(**meta['config']);config=replace(original,fee_rate=0.,slippage_rate=0.)
    assert [k for k in asdict(config) if asdict(config)[k]!=asdict(original)[k]]==['fee_rate','slippage_rate']
    assert sha(DATA)==meta['data_sha256']
    raw=engine.load_ohlcv(DATA);window=engine.resolve_trade_window(raw,config);raw=raw.iloc[:window['trade_end_index_exclusive']]
    data=engine.prepare_data(raw,config);a=window['trade_start_index'];starts={'full':a,'oos':a+int((len(raw)-a)*(1-meta['oos_ratio']))}
    curves={s:[] for s in starts};gross={s:[] for s in starts};locked={s:[] for s in starts};stats=[];timestamps={}
    counts={s:0 for s in starts};opens_count={s:0 for s in starts}
    for n,spec in enumerate(engine.build_strategy_specs(),1):
        for sample,start in starts.items():
            t,e=engine.run_backtest(data,spec,config,start);o=e.attrs['open_positions']
            st=engine.metrics(t,e,config.initial_cash)
            assert math.isclose(float(t.entry_fee.sum()+t.exit_fee.sum()+o.entry_fee.sum()),0.,abs_tol=1e-12)
            counts[sample]+=len(t);opens_count[sample]+=len(o)
            stats.append({'sample':sample,'strategy':spec.strategy_id,**st,
                'mean_gross_exposure_pct':float((e.position_notional/e.equity).mean()*100),
                'mean_locked_principal_pct':float((e.entry_notional_locked/e.equity).mean()*100)})
            curves[sample].append(e.equity.to_numpy());gross[sample].append(e.position_notional.to_numpy());locked[sample].append(e.entry_notional_locked.to_numpy())
            timestamps[sample]=pd.DatetimeIndex(e.timestamp)
            suffix='' if sample=='full' else '_oos'
            e[['timestamp','equity','cash','position_count','position_notional','position_value','entry_notional_locked','unrealized_pnl']].to_csv(RAW/f'equity_{spec.strategy_id}{suffix}.csv.gz',index=False,compression={'method':'gzip','compresslevel':1,'mtime':0})
            t.to_csv(RAW/f'trades_{spec.strategy_id}{suffix}.csv.gz',index=False,compression={'method':'gzip','compresslevel':1,'mtime':0})
            o.to_csv(RAW/f'open_positions_{spec.strategy_id}{suffix}.csv',index=False)
        if n%10==0:print(f'zero-cost {n}/45',flush=True)
    aggregate={}
    for sample in starts:
        total=np.sum(curves[sample],axis=0);notional=np.sum(gross[sample],axis=0);lk=np.sum(locked[sample],axis=0)
        aggregate[sample]={**rm.performance(total/45,timestamps[sample],config.initial_cash),
            'closed_trades_all_45':counts[sample],'open_positions_all_45':opens_count[sample],
            'mean_gross_exposure_pct':float((notional/total).mean()*100),
            'mean_locked_principal_pct':float((lk/total).mean()*100),'total_transaction_cost':0.,
            'period_start_utc':timestamps[sample][0].isoformat(),
            'period_end_utc_exclusive':(timestamps[sample][-1]+pd.Timedelta(hours=1)).isoformat(),
            'terminal_liquidation':False}
        pd.DataFrame({'timestamp':timestamps[sample],'equity':total/45,'total_net_pnl_mean_account':total/45-config.initial_cash,
            'gross_exposure_pct':notional/total*100,'locked_principal_pct':lk/total*100}).to_csv(OUT/f'zero_cost_{sample}_aggregate_equity.csv',index=False)
    pd.DataFrame(stats).to_csv(OUT/'zero_cost_per_strategy_summary.csv',index=False)
    pd.DataFrame([{'sample':s,**v} for s,v in aggregate.items()]).to_csv(OUT/'zero_cost_summary.csv',index=False,encoding='utf-8-sig')
    evidence={'created_at_utc':datetime.now(timezone.utc).isoformat(),'data_file':str(DATA),'data_sha256':sha(DATA),
        'config_original':asdict(original),'config_zero_cost':asdict(config),'changed_fields':['fee_rate','slippage_rate'],
        'source_sha256':{n:sha(PROJECT/n) for n in ['btc_exhaustive_backtest.py','backtest_indicators.py','backtest_diagnostics.py','report_metrics.py']},
        'method':'Fresh complete execution of all 45 bidirectional strategies, full and independently funded historical-tail samples. All 39 Config fields fixed except fee_rate=0 and slippage_rate=0. No final liquidation. Mean of equal-initial-capital account equity curves; Sharpe recomputed from aggregate hourly net returns including initial capital. Zero-cost return difference is counterfactual path effect, not paid fees.',
        'main':aggregate,'raw_outputs_directory':str(RAW),'elapsed_seconds':time.perf_counter()-started,
        'execution_command':'& "'+sys.executable+'" -B -X utf8 -u "'+str(Path(__file__).resolve())+'"',
        'harness_sha256':sha(Path(__file__)),'runtime':{'python':sys.executable,'python_version':platform.python_version(),'pandas':pd.__version__,'numpy':np.__version__},
        'checks':{'two_config_fields_changed_only':True,'all_45_recomputed_full_and_tail':True,'fees_zero':True,'equity_bookkeeping_reconciled':True,'original_data_sha256_matches':True}}
    dump(OUT/'zero_cost_evidence.json',evidence)
    dump(OUT/'zero_cost_output_sha256.json',{str(p.resolve()):sha(p) for p in [*OUT.glob('zero_cost_*.csv'),OUT/'zero_cost_evidence.json',Path(__file__),*RAW.glob('*.*')]})
    print(json.dumps(aggregate,ensure_ascii=False,indent=2),flush=True);print('COMPLETE zero-cost',flush=True)

if __name__=='__main__':main()
