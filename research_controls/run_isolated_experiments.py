"""Teacher-requested frozen-config controls; no network or deployment writes."""
from __future__ import annotations
from pathlib import Path
import sys, json, hashlib, math, shutil, platform, time
from datetime import datetime, timezone
from dataclasses import asdict, replace

ROOT=Path(__file__).resolve().parents[3]
WORK=Path(__file__).resolve().parent
OUT=ROOT/'outputs/rolling_revision_20261204'
PROJECT=Path('C:/Users/user/Documents/GitHub/bitcoin-backtest-project')
RUN=Path('C:/Users/user/Documents/Codex/2026-10-30/github-plugin-github-openai-curated-remote-2/outputs/backtest-with-rolling')
MAIN=RUN/'automatic_backtest'; ROLL=RUN/'walk_forward'
DATA=PROJECT/'BTC_USDT_OKX_1h_6y_2026-10-01.csv'
SNAP=WORK/'source_snapshot'
RAW=WORK/'raw'

def digest(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for block in iter(lambda:f.read(4*1024*1024),b''):h.update(block)
    return h.hexdigest()

def manifest(paths):return {str(p.resolve()):digest(p) for p in paths}

def dump(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(rm._native(obj),ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')

def transaction_costs(trades,opens,config):
    fees=float(trades.entry_fee.sum()+trades.exit_fee.sum()) if len(trades) else 0.
    if len(opens):fees+=float(opens.entry_fee.sum())
    slip=rm._trade_slippage(trades,config.slippage_rate)+rm._trade_slippage(opens,config.slippage_rate,False)
    realized=float(trades.net_pnl.sum()) if len(trades) else 0.
    unreal=float(opens.unrealized_pnl.sum()) if len(opens) else 0.
    return {'fees':fees,'slippage_cost':slip,'total_transaction_cost':fees+slip,
            'realized_pnl':realized,'unrealized_pnl':unreal,'total_net_pnl':realized+unreal,
            'gross_before_costs':realized+unreal+fees+slip}

def evaluate_main(data,config,starts):
    curves={s:[] for s in starts};gross={s:[] for s in starts};locked={s:[] for s in starts}
    costs={s:[] for s in starts};tim={s:[] for s in starts};closed={s:0 for s in starts};opened={s:0 for s in starts}
    aggregate_active={};timestamps={};per=[]
    for n,spec in enumerate(engine.build_strategy_specs(),1):
        for sample,start in starts.items():
            trades,eq=engine.run_backtest(data,spec,config,start)
            opens=eq.attrs['open_positions']
            assert not trades.side.eq('short').any() and not opens.side.eq('short').any()
            assert int(eq.short_entries_count.iloc[-1])==0
            c=transaction_costs(trades,opens,config)
            assert math.isclose(config.initial_cash+c['total_net_pnl'],eq.equity.iloc[-1],abs_tol=1e-6)
            stats=engine.metrics(trades,eq,config.initial_cash)
            per.append({'strategy':spec.strategy_id,'sample':sample,**stats,**c,
                'mean_gross_exposure_pct':float((eq.position_notional/eq.equity).mean()*100),
                'mean_locked_principal_pct':float((eq.entry_notional_locked/eq.equity).mean()*100)})
            timestamps[sample]=pd.DatetimeIndex(eq.timestamp)
            curves[sample].append(eq.equity.to_numpy());gross[sample].append(eq.position_notional.to_numpy())
            locked[sample].append(eq.entry_notional_locked.to_numpy());costs[sample].append(c)
            active=eq.position_count.to_numpy()>0
            tim[sample].append(float(active.mean()*100));aggregate_active[sample]=aggregate_active.get(sample,False)|active
            closed[sample]+=len(trades);opened[sample]+=len(opens)
            suffix='' if sample=='full' else '_oos'
            dest=RAW/'long_only_main';dest.mkdir(parents=True,exist_ok=True)
            trades.to_csv(dest/f'trades_{spec.strategy_id}{suffix}.csv.gz',index=False,compression={'method':'gzip','compresslevel':1,'mtime':0})
            opens.to_csv(dest/f'open_positions_{spec.strategy_id}{suffix}.csv',index=False)
            cols=['timestamp','equity','cash','position_count','position_notional','position_value','entry_notional_locked','long_position_count','short_position_count','entries_count','short_entries_count','unrealized_pnl']
            eq[cols].to_csv(dest/f'equity_{spec.strategy_id}{suffix}.csv.gz',index=False,compression={'method':'gzip','compresslevel':1,'mtime':0})
        if n%5==0:print(f'long-only main {n}/45',flush=True)
    result={}
    for sample in starts:
        total_eq=np.sum(curves[sample],axis=0);total_gross=np.sum(gross[sample],axis=0)
        total_locked=np.sum(locked[sample],axis=0);avg=total_eq/45
        r={**rm.performance(avg,timestamps[sample],config.initial_cash),
            'costs':{k:float(np.mean([c[k] for c in costs[sample]])) for k in costs[sample][0]},
            'closed_trades_all_45':closed[sample],'closed_trades_mean_account':closed[sample]/45,
            'open_positions_all_45':opened[sample],
            'mean_gross_exposure_pct':float((total_gross/total_eq).mean()*100),
            'mean_locked_principal_pct':float((total_locked/total_eq).mean()*100),
            'mean_strategy_time_in_market_pct':float(np.mean(tim[sample])),
            'any_strategy_time_in_market_pct':float(aggregate_active[sample].mean()*100),
            'period_start_utc':timestamps[sample][0].isoformat(),
            'period_end_utc_exclusive':(timestamps[sample][-1]+pd.Timedelta(hours=1)).isoformat(),
            'terminal_liquidation':False,'strategy_count':45}
        result[sample]=r
        pd.DataFrame({'timestamp':timestamps[sample],'equity':avg,'gross_exposure_pct':total_gross/total_eq*100,
            'locked_principal_pct':total_locked/total_eq*100}).to_csv(OUT/f'long_only_{sample}_aggregate_equity.csv',index=False)
    pd.DataFrame(per).to_csv(OUT/'long_only_per_strategy_summary.csv',index=False)
    return result

def original_main(sample,report):
    ids=pd.read_csv(MAIN/'summary.csv').query('sample == @sample').strategy.tolist()
    values=[];gross=[];locked=[];times=None
    suffix='' if sample=='full' else '_oos'
    for sid in ids:
        eq=pd.read_csv(MAIN/f'equity_{sid}{suffix}.csv',usecols=['timestamp','equity','position_notional','position_value','entry_notional_locked'])
        ts=pd.DatetimeIndex(pd.to_datetime(eq.timestamp,utc=True))
        if times is None:times=ts
        else:assert times.equals(ts)
        values.append(eq.equity.to_numpy());gross.append(eq.position_notional.to_numpy());locked.append(eq.entry_notional_locked.to_numpy())
    eqsum=np.sum(values,axis=0);g=np.sum(gross,axis=0);lk=np.sum(locked,axis=0)
    stats=rm.performance(eqsum/45,times,10000)
    assert math.isclose(stats['total_return_pct'],report['metrics']['total_return_pct'],abs_tol=1e-8)
    return {**stats,'costs':report['costs'],'closed_trades_all_45':report['activity']['closed_trades'],
        'closed_trades_mean_account':report['activity']['closed_trades']/45,
        'open_positions_all_45':report['activity']['open_positions'],
        'mean_gross_exposure_pct':float((g/eqsum).mean()*100),
        'mean_locked_principal_pct':float((lk/eqsum).mean()*100),
        'legacy_report_mean_individual_position_value_pct_not_gross_notional':report['activity']['mean_gross_exposure_pct'],
        'period_start_utc':times[0].isoformat(),'period_end_utc_exclusive':(times[-1]+pd.Timedelta(hours=1)).isoformat(),
        'terminal_liquidation':False,'strategy_count':45},times

def fixed_benchmark(data,times,config,weight,liquidate=False):
    f=data.set_index('timestamp').loc[times]
    initial=config.initial_cash;budget=initial*weight;cash=initial-budget
    raw_entry=float(f.open.iloc[0]);entry=engine.buy_fill(raw_entry,config)
    qty=budget/(entry*(1+config.fee_rate));fee=qty*entry*config.fee_rate
    slip=qty*(entry-raw_entry);v=cash+qty*f.close.to_numpy(dtype=float)
    gross=qty*f.close.to_numpy(dtype=float)
    if liquidate:
        raw_exit=float(f.close.iloc[-1]);exit_price=engine.sell_fill(raw_exit,config)
        fee+=qty*exit_price*config.fee_rate;slip+=qty*(raw_exit-exit_price)
        v[-1]=cash+qty*exit_price*(1-config.fee_rate);gross[-1]=0
    stats={**rm.performance(v,times,initial),'initial_btc_budget_fraction_including_fee':weight,
        'initial_cash_fraction':1-weight,'btc_quantity':qty,'cash_reserve':cash,
        'mean_gross_exposure_pct':float(np.mean(gross/v)*100),'terminal_liquidation':liquidate,
        'closed_trades':int(liquidate),'open_positions':int(not liquidate),
        'fees':fee,'slippage_cost':slip,'total_transaction_cost':fee+slip,
        'period_start_utc':times[0].isoformat(),'period_end_utc_exclusive':(times[-1]+pd.Timedelta(hours=1)).isoformat()}
    return stats,pd.DataFrame({'timestamp':times,'equity':v,'btc_mark_value':gross,'cash_reserve':cash,'gross_exposure_pct':gross/v*100})

def row(period,obj,r):
    costs=r.get('costs',r)
    return {'period':period,'object':obj,
        **{k:r.get(k) for k in ['total_return_pct','annualized_return_pct','max_drawdown_pct','sharpe_hourly_annualized','mean_gross_exposure_pct','mean_locked_principal_pct','closed_trades_all_45','closed_trades_mean_account','closed_trades','open_positions_all_45','open_positions','initial_btc_budget_fraction_including_fee','terminal_liquidation']},
        **{k:costs.get(k) for k in ['fees','slippage_cost','total_transaction_cost']},
        'period_start_utc':r['period_start_utc'],'period_end_utc_exclusive':r['period_end_utc_exclusive']}

def main():
    start_time=time.perf_counter();OUT.mkdir(parents=True,exist_ok=True);SNAP.mkdir(parents=True,exist_ok=True)
    meta=json.loads((MAIN/'run_metadata.json').read_text(encoding='utf-8-sig'))
    rolling_meta=json.loads((ROLL/'walk_forward_metadata.json').read_text(encoding='utf-8-sig'))
    report=json.loads((RUN/'report_metrics.json').read_text(encoding='utf-8-sig'))
    sources=['btc_exhaustive_backtest.py','walk_forward_btc_backtest.py','backtest_indicators.py','backtest_diagnostics.py','report_metrics.py']
    for name in sources:
        if name in rolling_meta['source_sha256']:assert digest(PROJECT/name)==rolling_meta['source_sha256'][name],name
        shutil.copy2(PROJECT/name,SNAP/name)
    original_paths=[DATA,*[PROJECT/n for n in sources],*sorted(MAIN.glob('*.csv')),*sorted(ROLL.glob('*.csv')),MAIN/'run_metadata.json',ROLL/'walk_forward_metadata.json']
    protected=manifest(original_paths);dump(WORK/'protected_original_sha256_before.json',protected)
    assert digest(DATA)==meta['data_sha256']==rolling_meta['data_sha256']
    config=engine.Config(**meta['config']);long_config=replace(config,shorts_enabled=False)
    assert len(asdict(config))==39 and [k for k in asdict(config) if asdict(config)[k]!=asdict(long_config)[k]]==['shorts_enabled']
    assert asdict(config)==rolling_meta['config']
    dump(OUT/'experiments_config.json',{'original':asdict(config),'long_only':asdict(long_config),'changed_fields':['shorts_enabled']})
    raw=engine.load_ohlcv(DATA);window=engine.resolve_trade_window(raw,config)
    raw=raw.iloc[:window['trade_end_index_exclusive']].copy()
    data=engine.prepare_data(raw,long_config)
    trade_start=window['trade_start_index'];oos_start=trade_start+int((len(raw)-trade_start)*(1-meta['oos_ratio']))
    # Confirm bundled runtime still reproduces the historical engine result before controls.
    bt,be=engine.run_backtest(engine.prepare_data(raw,config),engine.build_strategy_specs()[0],config,trade_start)
    observed=engine.metrics(bt,be,config.initial_cash)
    expected=pd.read_csv(MAIN/'summary.csv').query("strategy=='A_MACD' and sample=='full'").iloc[0]
    for k in ['total_return_pct','max_drawdown_pct','sharpe_hourly_annualized','round_trips']:
        assert math.isclose(float(observed[k]),float(expected[k]),abs_tol=1e-8),k
    print('Frozen-config, source/data hashes and A_MACD preflight passed',flush=True)
    evidence={'created_at_utc':datetime.now(timezone.utc).isoformat(),'teacher_items':['P1-4','P2-1'],
        'main_original':{},'main_long_only':{},'benchmarks':{},
        'source_run':str(RUN),'data_file':str(DATA),'data_sha256':digest(DATA),
        'source_sha256':{n:digest(PROJECT/n) for n in sources},
        'long_only_change':{'changed_fields':['shorts_enabled'],'original':True,'control':False,'config_field_count':39},
        'methods':{
            'main_aggregation':'Mean equity of 45 independent accounts with equal initial capital 10000; no transfers or rebalancing between accounts. Closed-trade count is all 45 accounts; costs are per average 10000 account.',
            'exposure_basis':'Mean over hourly closes of SUM(position_notional) / SUM(account equity). position_notional=(long_qty+short_qty)*close is absolute gross marked long+short BTC notional; position_value is collateral/accounting asset value and is not gross exposure. Rolling uses its one continuous account.',
            'fixed_btc_cash_rule':'For each period, set initial BTC budget fraction to original bidirectional account/portfolio mean gross exposure fraction for that same period. Budget includes entry fee. Remaining initial cash earns zero; buy at first period open with 0.1% fee and 0.02% adverse slippage; hold fixed BTC quantity and fixed cash reserve. No rebalancing, no final liquidation. This exposure-calibrated retrospective reference is not an investable ex ante validation and does not optimize return, Sharpe or MDD.',
            'exposure_matching_limit':'The initial budget fraction equals the strategy historical mean exposure. The benchmark realized average exposure drifts with BTC price and is reported separately; this is not exact matching at every timestamp or of the realized average.',
            'long_only':'Fresh execution with shorts_enabled=False only; all other 38 fields frozen. Signals, cash availability, fills, stops and fees recomputed. Never remove short trades from old output.',
            'rolling':'Existing 12-month train / 3-month test, 8 folds, 45 candidates, at least 30 closed trades; finite net-cost training Sharpe then total return then strategy ID. Rerank all candidates with long-only config. Train resets to 10000; one test account carries cash; train/test boundaries liquidate including last fold. No parameter search.',
            'comparison_liquidation':'Main original/long-only and added fixed BTC/cash and full BTC benchmarks mark open holdings at final close without hypothetical exit fees. Rolling strategies retain mandatory quarterly/terminal liquidation; the original reported full BTC benchmark with final liquidation is retained separately, plus added no-liquidation full BTC benchmark for the new passive references.'},
        'runtime':{'python':sys.executable,'python_version':platform.python_version(),'numpy':np.__version__,'pandas':pd.__version__},
        'checks':{'data_and_source_match_original_run':True,'original_A_MACD_reproduced':True,'only_config_field_changed_is_shorts_enabled':True}}
    rows=[]
    for sample in ['full','oos']:
        orig,times=original_main(sample,report['main'][sample]);evidence['main_original'][sample]=orig
        weight=orig['mean_gross_exposure_pct']/100
        evidence['benchmarks'][sample]={}
        for label,w in [('fixed_btc_cash',weight),('fixed_25pct_btc_cash',0.25),('full_btc_no_liquidation',1.)]:
            stats,curve=fixed_benchmark(raw,times,config,w)
            evidence['benchmarks'][sample][label]=stats
            curve.to_csv(OUT/f'benchmark_{sample}_{label}_equity.csv',index=False)
            rows.append(row(sample,label,stats))
        rows.append(row(sample,'bidirectional_45_accounts',orig))
    print('Original same-period exposures and passive controls completed',flush=True)
    evidence['main_long_only']=evaluate_main(data,long_config,{'full':trade_start,'oos':oos_start})
    for sample,r in evidence['main_long_only'].items():rows.append(row(sample,'long_only_45_accounts',r))
    dump(OUT/'experiments_evidence_partial.json',evidence)
    print('Starting full long-only retrospective walk-forward (360 training evaluations)',flush=True)
    rolling=wf.run_walk_forward(raw,long_config,12,3,30,workers=2)
    roll_dest=RAW/'long_only_walk_forward';roll_dest.mkdir(parents=True,exist_ok=True)
    for k in ['equity','trades','folds','ranking','summary','buy_hold_equity']:
        rolling[k].to_csv(roll_dest/f'walk_forward_{k}.csv',index=False)
    dump(roll_dest/'walk_forward_metadata.json',rolling['metadata'])
    sr=rolling['summary'].iloc[0].to_dict();eq=rolling['equity'];times=pd.DatetimeIndex(eq.timestamp)
    sr.update(mean_gross_exposure_pct=float((eq.position_notional/eq.equity).mean()*100),
        mean_locked_principal_pct=float((eq.entry_notional_locked/eq.equity).mean()*100),
        period_start_utc=times[0].isoformat(),period_end_utc_exclusive=(times[-1]+pd.Timedelta(hours=1)).isoformat(),terminal_liquidation=True)
    assert not rolling['trades'].side.eq('short').any() and len(rolling['ranking'])==360 and len(rolling['folds'])==8
    evidence['rolling_long_only']={'metrics':sr,'folds':rolling['folds'].to_dict('records'),'metadata':rolling['metadata']}
    rolling['folds'].to_csv(OUT/'long_only_rolling_folds.csv',index=False)
    rolling['ranking'].to_csv(OUT/'long_only_rolling_ranking.csv',index=False)
    rows.append(row('rolling','long_only_reselected',sr))
    oe=pd.read_csv(ROLL/'walk_forward_equity.csv');ot=pd.DatetimeIndex(pd.to_datetime(oe.timestamp,utc=True))
    assert times.equals(ot)
    original_roll=pd.read_csv(ROLL/'walk_forward_summary.csv').query("object=='walk_forward'").iloc[0].to_dict()
    original_roll.update(mean_gross_exposure_pct=float((oe.position_notional/oe.equity).mean()*100),
        mean_locked_principal_pct=float((oe.entry_notional_locked/oe.equity).mean()*100),
        period_start_utc=ot[0].isoformat(),period_end_utc_exclusive=(ot[-1]+pd.Timedelta(hours=1)).isoformat(),terminal_liquidation=True)
    evidence['rolling_original']=original_roll;rows.append(row('rolling','bidirectional_reselected',original_roll))
    evidence['benchmarks']['rolling']={}
    for label,w,liq in [('fixed_btc_cash',original_roll['mean_gross_exposure_pct']/100,False),('fixed_25pct_btc_cash',0.25,False),('full_btc_no_liquidation',1.,False),('full_btc_original_final_liquidation',1.,True)]:
        stats,curve=fixed_benchmark(raw,ot,config,w,liq)
        evidence['benchmarks']['rolling'][label]=stats;rows.append(row('rolling',label,stats))
        curve.to_csv(OUT/f'benchmark_rolling_{label}_equity.csv',index=False)
    # Same original fraction applied also to long-only context; no re-fit to improve its result.
    final_protected=manifest(original_paths)
    assert final_protected==protected,'Original source/data/output changed during experiment'
    evidence['checks'].update(original_csv_source_data_unchanged=True,long_only_contains_no_short_fills=True,
        long_only_rolling_all_360_candidates_rerun=True,long_only_rolling_8_folds=True,
        all_periods_match_original_timestamps=True,bookkeeping_reconciled=True)
    dump(WORK/'protected_original_sha256_after.json',final_protected)
    evidence['protected_files_count']=len(protected)
    evidence['execution_command']='& "'+sys.executable+'" -B -X utf8 -u "'+str(Path(__file__).resolve())+'"'
    evidence['harness_sha256']=digest(Path(__file__))
    evidence['raw_outputs_directory']=str(RAW)
    evidence['elapsed_seconds']=time.perf_counter()-start_time
    dump(OUT/'experiments_evidence.json',evidence)
    pd.DataFrame(rows).to_csv(OUT/'experiments_summary.csv',index=False,encoding='utf-8-sig')
    output_paths=[p for p in OUT.glob('*.csv') if p.name.startswith(('long_only','benchmark','experiments_summary'))]+[OUT/'experiments_evidence.json',OUT/'experiments_config.json',Path(__file__)]+list(SNAP.glob('*.py'))+list(RAW.rglob('*.*'))
    dump(OUT/'experiments_output_sha256.json',manifest(sorted(output_paths)))
    method='教師 P1-4 / P2-1 隔離補算\n\n'+json.dumps(rm._native(evidence['methods']),ensure_ascii=False,indent=2)+'\n\n命令\n'+evidence['execution_command']+'\n\n資料SHA256\n'+digest(DATA)+'\n\n來源run\n'+str(RUN)+'\n\n無fetch、無新參數搜尋；原CSV、資料與程式前後雜湊全部相等。\n'
    (OUT/'experiments_method_and_command.txt').write_text(method,encoding='utf-8')
    print(pd.DataFrame(rows)[['period','object','total_return_pct','max_drawdown_pct','sharpe_hourly_annualized','mean_gross_exposure_pct','total_transaction_cost']].to_string(index=False),flush=True)
    print(f'COMPLETE {evidence["elapsed_seconds"]:.1f}s; {OUT}',flush=True)

if __name__=='__main__':
    # Copy source occurs in main; imports use immutable project files and -B prevents pycache writes.
    sys.path.insert(0,str(PROJECT))
    import numpy as np
    import pandas as pd
    import btc_exhaustive_backtest as engine
    import walk_forward_btc_backtest as wf
    import report_metrics as rm
    main()
