"""Portable replay of delivered controls using only local, hash-checked candles.

python reproduce_controls.py --output-dir replay_output [--workers 2]
No download or parameter-search code is called.
"""
from pathlib import Path
import argparse,sys,json,hashlib,math
from dataclasses import replace

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE/'source_snapshot'))
import numpy as np
import pandas as pd
import btc_exhaustive_backtest as engine
import walk_forward_btc_backtest as wf
import report_metrics as rm
import run_isolated_experiments as h
import run_zero_cost_control as z

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output-dir',type=Path,default=HERE/'replay_output')
    p.add_argument('--workers',type=int,default=2)
    p.add_argument('--csv',type=Path,default=HERE/'BTC_USDT_OKX_1h_6y_2026-10-01.csv')
    a=p.parse_args();out=a.output_dir.resolve();out.mkdir(parents=True,exist_ok=True)
    expected=json.loads((HERE/'reference/experiments_evidence.json').read_text(encoding='utf-8'))
    assert hashlib.sha256(a.csv.read_bytes()).hexdigest()==expected['data_sha256']
    for n,v in expected['source_sha256'].items():assert hashlib.sha256((HERE/'source_snapshot'/n).read_bytes()).hexdigest()==v
    config=engine.Config(**json.loads((HERE/'reference/experiments_config.json').read_text(encoding='utf-8'))['original'])
    long=replace(config,shorts_enabled=False)
    for name,value in {'OUT':out,'RAW':out/'raw','engine':engine,'wf':wf,'rm':rm,'np':np,'pd':pd}.items():setattr(h,name,value)
    raw=engine.load_ohlcv(a.csv);w=engine.resolve_trade_window(raw,config);raw=raw.iloc[:w['trade_end_index_exclusive']]
    start=w['trade_start_index'];oos=start+int((len(raw)-start)*.7)
    observed=h.evaluate_main(engine.prepare_data(raw,long),long,{'full':start,'oos':oos})
    for sample,r in observed.items():
        for k in ['total_return_pct','max_drawdown_pct','sharpe_hourly_annualized']:
            assert math.isclose(r[k],expected['main_long_only'][sample][k],abs_tol=1e-8),(sample,k)
    rolling=wf.run_walk_forward(raw,long,12,3,30,a.workers)
    for k in ['equity','trades','folds','ranking','summary','buy_hold_equity']:
        rolling[k].to_csv(out/f'long_only_walk_forward_{k}.csv',index=False)
    for k in ['total_return_pct','max_drawdown_pct','sharpe_hourly_annualized']:
        assert math.isclose(float(rolling['summary'].iloc[0][k]),expected['rolling_long_only']['metrics'][k],abs_tol=1e-8),k
    for period,original in [(s,r) for s,r in expected['main_original'].items()]+[('rolling',expected['rolling_original'])]:
        times=pd.date_range(original['period_start_utc'],original['period_end_utc_exclusive'],freq='h',inclusive='left')
        for label,reference in expected['benchmarks'][period].items():
            if label=='calibrated_mean_exposure_btc_cash':
                frame=raw.set_index('timestamp').loc[times]
                A=frame.close.to_numpy(dtype=float)/(engine.buy_fill(float(frame.open.iloc[0]),config)*(1+config.fee_rate))
                low,high=0.,1.;target=original['mean_gross_exposure_pct']/100
                for _ in range(80):
                    fraction=(low+high)/2
                    if np.mean(fraction*A/(1-fraction+fraction*A))<target:low=fraction
                    else:high=fraction
                fraction=(low+high)/2
            elif label=='fixed_btc_cash':fraction=original['mean_gross_exposure_pct']/100
            elif label=='fixed_25pct_btc_cash':fraction=.25
            else:fraction=1.
            stats,curve=h.fixed_benchmark(raw,times,config,fraction,bool(reference['terminal_liquidation']))
            for k in ['total_return_pct','max_drawdown_pct','sharpe_hourly_annualized','mean_gross_exposure_pct']:
                assert math.isclose(stats[k],expected['benchmarks'][period][label][k],abs_tol=1e-8),(period,label,k)
            curve.to_csv(out/f'benchmark_{period}_{label}_equity.csv',index=False)
    z.OUT=out;z.RAW=out/'raw/zero_cost_main';z.PROJECT=HERE/'source_snapshot';z.RUN=HERE/'reference';z.DATA=a.csv
    z.main()
    zero=json.loads((out/'zero_cost_evidence.json').read_text(encoding='utf-8'))
    zero_expected=json.loads((HERE/'reference/zero_cost_evidence.json').read_text(encoding='utf-8'))
    for period,r in zero['main'].items():
        for k in ['total_return_pct','max_drawdown_pct','sharpe_hourly_annualized']:
            assert math.isclose(r[k],zero_expected['main'][period][k],abs_tol=1e-8),(period,k)
    (out/'replay_checks.json').write_text(json.dumps({'all_controls_reproduced':True,'absolute_tolerance':1e-8,'network_used':False},indent=2),encoding='utf-8')
    print('SUCCESS: delivered long-only, passive benchmarks and zero-cost controls reproduced.')

if __name__=='__main__':main()
