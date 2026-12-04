"""Deterministic retrospective exposure matching; no return/risk objective."""
from pathlib import Path
import sys,json,math,hashlib
WORK=Path(__file__).resolve().parent;ROOT=WORK.parents[2];OUT=ROOT/'outputs/rolling_revision_20261204'
sys.path.insert(0,str(WORK/'source_snapshot'))
import numpy as np
import pandas as pd
import btc_exhaustive_backtest as engine
import report_metrics as rm
import run_isolated_experiments as h
h.engine=engine;h.rm=rm;h.np=np;h.pd=pd

e=json.loads((OUT/'experiments_evidence.json').read_text(encoding='utf-8'))
config=engine.Config(**json.loads((OUT/'experiments_config.json').read_text(encoding='utf-8'))['original'])
raw=engine.load_ohlcv(Path(e['data_file']))
rows=[]
for period,original in [(s,r) for s,r in e['main_original'].items()]+[('rolling',e['rolling_original'])]:
    times=pd.date_range(original['period_start_utc'],original['period_end_utc_exclusive'],freq='h',inclusive='left')
    frame=raw.set_index('timestamp').loc[times]
    target=original['mean_gross_exposure_pct']/100
    entry=engine.buy_fill(float(frame.open.iloc[0]),config)
    A=frame.close.to_numpy(dtype=float)/(entry*(1+config.fee_rate))
    low,high=0.,1.
    for _ in range(80):
        f=(low+high)/2
        realized=np.mean(f*A/(1-f+f*A))
        if realized<target:low=f
        else:high=f
    fraction=(low+high)/2
    stats,curve=h.fixed_benchmark(raw,times,config,fraction)
    assert math.isclose(stats['mean_gross_exposure_pct'],target*100,abs_tol=1e-10)
    stats.update(target_mean_gross_exposure_pct=target*100,calibration='Bisection solves mean(f*A_t/(1-f+f*A_t)) = original same-period mean gross exposure; A_t=close_t/(first_open*(1+slippage_rate)*(1+fee_rate)). Fixed quantity, no rebalance, no terminal liquidation. Only exposure is targeted; return/MDD/Sharpe are never calibration inputs.',retrospective_calibration=True)
    label='calibrated_mean_exposure_btc_cash'
    e['benchmarks'][period][label]=stats
    curve.to_csv(OUT/f'benchmark_{period}_{label}_equity.csv',index=False)
    rows.append(h.row(period,label,stats))
    print(period,'initial BTC fraction',fraction,'mean exposure pct',stats['mean_gross_exposure_pct'],'return',stats['total_return_pct'],'MDD',stats['max_drawdown_pct'],'Sharpe',stats['sharpe_hourly_annualized'])
e['methods']['calibrated_mean_exposure_reference']='A separate retrospective matched-exposure diagnostic solves for one fixed initial BTC budget fraction f such that the passive portfolio realized hourly mean gross exposure exactly equals the original bidirectional portfolio mean exposure in that same period. It uses only the target exposure and observed price path, not performance objectives. After the first purchase, BTC quantity and cash are fixed: no rebalancing or final liquidation. It is not an ex ante strategy or untouched validation. The 25% fixed reference remains the simple pre-calculation locked rule; the original direct-average-as-initial-weight reference remains separately labelled.'
e['exact_exposure_calibration_script_sha256']=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
(OUT/'experiments_evidence.json').write_text(json.dumps(rm._native(e),ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
summary=pd.read_csv(OUT/'experiments_summary.csv')
summary=summary[~summary.object.eq('calibrated_mean_exposure_btc_cash')]
pd.concat([summary,pd.DataFrame(rows)],ignore_index=True).to_csv(OUT/'experiments_summary.csv',index=False,encoding='utf-8-sig')
(OUT/'experiments_method_and_command.txt').open('a',encoding='utf-8').write('\n精確事後平均曝險匹配診斷\n'+e['methods']['calibrated_mean_exposure_reference']+'\n')
