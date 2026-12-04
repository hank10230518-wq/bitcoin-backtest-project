"""Recompute report figures from actual output files; never alter engine outputs.

compute_report_metrics(main_dir, rolling_dir, data_path) is reusable by reports.
compare_document_targets adds comparisons to the independently extracted Word
targets, which may be supplied explicitly or placed beside this module.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


def performance(values, timestamps=None, initial_cash=10000.0):
    v=np.asarray(values,dtype=float)
    if not len(v) or not np.isfinite(v).all():
        raise ValueError('Equity must contain finite observations.')
    prior=np.r_[initial_cash,v[:-1]]
    returns=(v-prior)/prior
    std=float(returns.std(ddof=0))
    hours=len(v)
    if timestamps is not None:
        ts=pd.DatetimeIndex(timestamps)
        hours=(ts[-1]+pd.Timedelta(hours=1)-ts[0]).total_seconds()/3600
    return {
        'initial_equity':float(initial_cash),'final_equity':float(v[-1]),
        'total_return_pct':float((v[-1]/initial_cash-1)*100),
        'annualized_return_pct':float(((v[-1]/initial_cash)**(365.25*24/hours)-1)*100),
        'max_drawdown_pct':float((v/np.maximum(initial_cash,np.maximum.accumulate(v))-1).min()*100),
        'sharpe_hourly_annualized':float(np.sqrt(8760)*returns.mean()/std) if std else None,
        'bars':len(v),'elapsed_hours':hours,
    }


def buy_hold(data, times, config, liquidate=False):
    frame=data.set_index('timestamp').loc[pd.DatetimeIndex(times)]
    cash=float(config['initial_cash']);fee=float(config['fee_rate']);slip=float(config['slippage_rate'])
    raw_entry=float(frame.open.iloc[0]);entry=raw_entry*(1+slip)
    qty=cash/(entry*(1+fee));fees=qty*entry*fee
    values=frame.close.to_numpy(dtype=float)*qty
    slippage=qty*(entry-raw_entry)
    if liquidate:
        raw_exit=float(frame.close.iloc[-1]);exit_price=raw_exit*(1-slip)
        fees+=qty*exit_price*fee;slippage+=qty*(raw_exit-exit_price)
        values[-1]=qty*exit_price-qty*exit_price*fee
    stats=performance(values,times,cash)
    stats.update(fees=fees,slippage_cost=slippage,total_transaction_cost=fees+slippage,
                 terminal_liquidation=liquidate,gross_before_costs=values[-1]-cash+fees+slippage)
    return stats


def _read_csv(path, **kwargs):
    try:return pd.read_csv(path,**kwargs)
    except pd.errors.EmptyDataError:return pd.DataFrame()


def _trade_slippage(trades, slip, include_exit=True):
    if trades.empty:return 0.0
    d=np.where(trades.side.to_numpy()=='long',1.0,-1.0)
    entry=trades.entry_price.to_numpy(dtype=float)
    qty=trades.quantity.to_numpy(dtype=float)
    total=np.abs(entry-entry/(1+d*slip))*qty
    if include_exit:
        exit_price=trades.exit_price.to_numpy(dtype=float)
        total+=np.abs(exit_price-exit_price/(1-d*slip))*qty
    return float(total.sum())


def _native(value):
    if isinstance(value,dict):return {str(k):_native(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [_native(v) for v in value]
    if isinstance(value,(np.integer,)):return int(value)
    if isinstance(value,(np.floating,float)):return float(value) if math.isfinite(value) else None
    if isinstance(value,np.bool_):return bool(value)
    if isinstance(value,pd.Timestamp):return value.isoformat()
    return value


def compute_report_metrics(main_dir, rolling_dir, data_path):
    main_dir=Path(main_dir);rolling_dir=Path(rolling_dir);data_path=Path(data_path)
    meta=json.loads((main_dir/'run_metadata.json').read_text(encoding='utf-8-sig'))
    config=meta['config'];initial=float(config['initial_cash']);slip=float(config['slippage_rate'])
    summary=pd.read_csv(main_dir/'summary.csv')
    data=pd.read_csv(data_path);data['timestamp']=pd.to_datetime(data.timestamp,utc=True)
    result={'metadata':{'main_dir':str(main_dir.resolve()),'rolling_dir':str(rolling_dir.resolve()),
                       'data_path':str(data_path.resolve()),'data_sha256':hashlib.sha256(data_path.read_bytes()).hexdigest(),
                       'data_bars':len(data),'data_start_utc':data.timestamp.iloc[0].isoformat(),
                       'data_end_utc_exclusive':(data.timestamp.iloc[-1]+pd.Timedelta(hours=1)).isoformat(),
                       'config':config,'aggregation':'mean of independent equal-initial-capital equity series; no cross-account rebalance'},
            'main':{},'rolling':{},'overview_rows':[]}
    for sample in ('full','oos'):
        rows=summary.loc[summary['sample'].eq(sample)].copy()
        if rows.empty:continue
        ids=rows.strategy.tolist();curves=[];timestamps=None;trades_all=[];opens_all=[]
        sample_stats=[];annuals=[];cost_total={k:0.0 for k in ('fees','slippage_cost','gross_before_costs','realized_pnl','unrealized_pnl','total_net_pnl','total_transaction_cost')}
        locked_rates=[];exposure_rates=[];individual_tim=[];any_position=None
        for strategy in ids:
            suffix='_oos' if sample=='oos' else ''
            equity=pd.read_csv(main_dir/f'equity_{strategy}{suffix}.csv',usecols=[
                'timestamp','equity','position_count','entry_notional_locked','position_value'])
            ts=pd.DatetimeIndex(pd.to_datetime(equity.timestamp,utc=True))
            if timestamps is None:timestamps=ts
            elif not timestamps.equals(ts):raise ValueError(f'Unequal hourly timestamps: {strategy}/{sample}')
            values=equity.equity.to_numpy(dtype=float);curves.append(values)
            active=equity.position_count.to_numpy()>0
            any_position=active if any_position is None else any_position|active
            individual_tim.append(float(active.mean()*100))
            locked_rates.append(float((equity.entry_notional_locked/equity.equity).mean()*100))
            exposure_rates.append(float((equity.position_value/equity.equity).mean()*100))
            trades=_read_csv(main_dir/f'trades_{strategy}{suffix}.csv')
            opens=_read_csv(main_dir/f'open_positions_{strategy}{suffix}.csv')
            trades['strategy']=strategy;opens['strategy']=strategy
            trades_all.append(trades);opens_all.append(opens)
            fees=float(trades.entry_fee.sum()+trades.exit_fee.sum()) if not trades.empty else 0.0
            if not opens.empty:fees+=float(opens.entry_fee.sum())
            slippage=_trade_slippage(trades,slip)+_trade_slippage(opens,slip,False)
            realized=float(trades.net_pnl.sum()) if not trades.empty else 0.0
            unrealized=float(opens.unrealized_pnl.sum()) if not opens.empty else 0.0
            gross=float(trades.gross_pnl.sum()) if not trades.empty else 0.0
            if not opens.empty:gross+=float(opens.unrealized_gross_pnl.sum())
            gross+=slippage
            net=float(values[-1]-initial)
            if not math.isclose(net,realized+unrealized,abs_tol=1e-6):raise ValueError(f'PnL does not reconcile: {strategy}/{sample}')
            if not math.isclose(net,gross-fees-slippage,abs_tol=1e-6):raise ValueError(f'Costs do not reconcile: {strategy}/{sample}')
            for key,value in {'fees':fees,'slippage_cost':slippage,'gross_before_costs':gross,'realized_pnl':realized,
                              'unrealized_pnl':unrealized,'total_net_pnl':net,'total_transaction_cost':fees+slippage}.items():cost_total[key]+=value
            stats=performance(values,ts,initial)
            stats.update(strategy=strategy,layer=strategy[0],win_rate_pct=float((trades.net_pnl>0).mean()*100) if not trades.empty else 0.0)
            sample_stats.append(stats)
            if sample=='full':
                yr=[]
                for y in range(3):
                    start=ts[0]+pd.DateOffset(years=y);end=ts[0]+pd.DateOffset(years=y+1)
                    a=int(ts.searchsorted(start));b=int(ts.searchsorted(end))
                    prior=initial if a==0 else values[a-1]
                    yr.append(float((values[b-1]/prior-1)*100))
                annuals.append(yr)
        n=len(ids);aggregate=np.mean(np.stack(curves),axis=0)
        combined_trades=pd.concat(trades_all,ignore_index=True);combined_opens=pd.concat(opens_all,ignore_index=True)
        statframe=pd.DataFrame(sample_stats)
        layers=statframe.groupby('layer').agg(strategy_count=('strategy','size'),total_return_pct=('total_return_pct','mean'),
                  win_rate_pct=('win_rate_pct','mean'),max_drawdown_pct=('max_drawdown_pct','mean'),
                  sharpe_hourly_annualized=('sharpe_hourly_annualized','mean')).reset_index().to_dict('records')
        regimes=[]
        for regime,group in combined_trades.groupby('entry_regime'):
            regimes.append({'regime':regime,'closed_trades':len(group),'win_rate_pct':float((group.net_pnl>0).mean()*100),
                            'mean_account_net_pnl':float(group.net_pnl.sum()/n)})
        entry_count=len(combined_trades)+len(combined_opens)
        notional=float(combined_trades.notional_at_entry.sum())+(float(combined_opens.notional_at_entry.sum()) if not combined_opens.empty else 0)
        activity={'entries_count':entry_count,'closed_trades':len(combined_trades),'open_positions':len(combined_opens),
                  'entries_rejected_cash':int(rows.entries_rejected_cash.sum()),'mean_entry_notional':notional/entry_count,
                  'mean_closed_net_pnl':float(combined_trades.net_pnl.mean()),
                  'mean_closed_position_net_return_pct':float((combined_trades.net_pnl/combined_trades.notional_at_entry).mean()*100),
                  'mean_holding_hours':float(combined_trades.holding_hours.mean()),
                  'pooled_win_rate_pct':float((combined_trades.net_pnl>0).mean()*100),'mean_strategy_win_rate_pct':float(statframe.win_rate_pct.mean()),
                  'mean_locked_principal_pct':float(np.mean(locked_rates)),'mean_gross_exposure_pct':float(np.mean(exposure_rates)),
                  'mean_strategy_time_in_market_pct':float(np.mean(individual_tim)),
                  'any_strategy_time_in_market_pct':float(any_position.mean()*100),
                  'positive_strategy_count':int((statframe.total_return_pct>0).sum()),
                  'minimum_strategy_return_pct':float(statframe.total_return_pct.min()),'maximum_strategy_return_pct':float(statframe.total_return_pct.max())}
        annual=[]
        if annuals:
            arr=np.asarray(annuals)
            annual=[{'year':y+1,'mean_return_pct':float(arr[:,y].mean()),'positive_strategy_count':int((arr[:,y]>0).sum())} for y in range(3)]
        paired=[]
        for relation in ('C-A/B','D-C'):
            deltas=[]
            for row in sample_stats:
                sid=row['strategy']
                if relation=='C-A/B' and sid.startswith('C_'):
                    components=sid[2:].removesuffix('_VOL');base=('B_' if '_' in components else 'A_')+components
                elif relation=='D-C' and sid.startswith('D_'):base='C_'+sid[2:].removesuffix('_REGIME')
                else:continue
                other=statframe.loc[statframe.strategy.eq(base)].iloc[0]
                deltas.append([row['total_return_pct']-other.total_return_pct,row['max_drawdown_pct']-other.max_drawdown_pct,
                               row['sharpe_hourly_annualized']-other.sharpe_hourly_annualized])
            arr=np.asarray(deltas)
            if len(arr):paired.append({'relation':relation,'mean_return_delta_pp':float(arr[:,0].mean()),'higher_return_count':int((arr[:,0]>0).sum()),
                           'mean_mdd_delta_pp':float(arr[:,1].mean()),'higher_sharpe_count':int((arr[:,2]>0).sum()),'paired_count':len(arr)})
        result['main'][sample]={'metrics':performance(aggregate,timestamps,initial),'buy_hold':buy_hold(data,timestamps,config),
             'costs':{k:v/n for k,v in cost_total.items()},'activity':activity,'layers':layers,'regimes':regimes,
             'year_returns':annual,'paired':paired,'per_strategy':sample_stats,
             'period_start_utc':timestamps[0].isoformat(),'period_end_utc_exclusive':(timestamps[-1]+pd.Timedelta(hours=1)).isoformat()}
        for label,key in [('總報酬','total_return_pct'),('年化報酬','annualized_return_pct'),('最大回撤','max_drawdown_pct'),('Sharpe','sharpe_hourly_annualized')]:
            result['overview_rows'].append({'period':'三年主回測' if sample=='full' else '歷史尾段','metric':label,'value':result['main'][sample]['metrics'][key],'unit':'' if key.startswith('sharpe') else '%'})
    roll_eq=rolling_dir/'walk_forward_equity.csv'
    if roll_eq.is_file():
        equity=pd.read_csv(roll_eq);times=pd.DatetimeIndex(pd.to_datetime(equity.timestamp,utc=True))
        trades=pd.read_csv(rolling_dir/'walk_forward_trades.csv');folds=pd.read_csv(rolling_dir/'walk_forward_folds.csv')
        fees=float(trades.entry_fee.sum()+trades.exit_fee.sum());slippage=_trade_slippage(trades,slip)
        net=float(trades.net_pnl.sum());stats=performance(equity.equity,times,initial)
        stats.update(closed_trades=len(trades),boundary_liquidations=int(folds.test_boundary_liquidations.sum()),
                     open_positions=int(equity.position_count.iloc[-1]),win_rate_pct=float((trades.net_pnl>0).mean()*100),
                     time_in_market_pct=float((equity.position_count>0).mean()*100))
        result['rolling']={'metrics':stats,'buy_hold':buy_hold(data,times,config,True),
                           'costs':{'fees':fees,'slippage_cost':slippage,'total_transaction_cost':fees+slippage,'total_net_pnl':net,'gross_before_costs':net+fees+slippage},
                           'folds':folds.to_dict('records'),'period_start_utc':times[0].isoformat(),
                           'period_end_utc_exclusive':(times[-1]+pd.Timedelta(hours=1)).isoformat()}
        for label,key in [('總報酬','total_return_pct'),('年化報酬','annualized_return_pct'),('最大回撤','max_drawdown_pct'),('Sharpe','sharpe_hourly_annualized')]:
            result['overview_rows'].append({'period':'回溯滾動測試','metric':label,'value':stats[key],'unit':'' if key.startswith('sharpe') else '%'})
    # Stable presentation-facing rows: percentages are in percentage points.
    for sample,period in [('full','三年主回測'),('oos','歷史尾段')]:
        obj=result['main'][sample]
        for label,key in [('買入持有總報酬','total_return_pct'),('買入持有最大回撤','max_drawdown_pct'),('買入持有Sharpe','sharpe_hourly_annualized')]:
            result['overview_rows'].append({'period':period,'metric':label,'value':obj['buy_hold'][key],'unit':'' if key.startswith('sharpe') else '%'})
        for label,key in [('成本前毛損益','gross_before_costs'),('手續費','fees'),('重建滑價成本','slippage_cost'),('總交易成本','total_transaction_cost'),('總淨損益','total_net_pnl')]:
            result['overview_rows'].append({'period':period,'metric':label,'value':obj['costs'][key],'unit':'USDT／平均帳戶'})
        for label,key in [('合計進場數','entries_count'),('合計已平倉數','closed_trades'),('合計期末未平倉數','open_positions')]:
            result['overview_rows'].append({'period':period,'metric':label,'value':obj['activity'][key],'unit':'筆'})
    if result['rolling']:
        obj=result['rolling'];period='回溯滾動測試'
        for label,key in [('買入持有總報酬','total_return_pct'),('買入持有最大回撤','max_drawdown_pct'),('買入持有Sharpe','sharpe_hourly_annualized')]:
            result['overview_rows'].append({'period':period,'metric':label,'value':obj['buy_hold'][key],'unit':'' if key.startswith('sharpe') else '%'})
        for label,key in [('手續費','fees'),('重建滑價成本','slippage_cost'),('總交易成本','total_transaction_cost'),('總淨損益','total_net_pnl')]:
            result['overview_rows'].append({'period':period,'metric':label,'value':obj['costs'][key],'unit':'USDT'})
        for label,key in [('已平倉數','closed_trades'),('其中換窗平倉數','boundary_liquidations')]:
            result['overview_rows'].append({'period':period,'metric':label,'value':obj['metrics'][key],'unit':'筆'})
    return _native(result)


def compare_document_targets(main_dir, rolling_dir, data_path, targets_path=None):
    result=compute_report_metrics(main_dir,rolling_dir,data_path)
    target_path=Path(targets_path) if targets_path else Path(__file__).with_name('reference_targets.json')
    if not target_path.is_file():
        result.update(checks=[],summary={'checked':0,'matched':0,'mismatched':0,'unavailable':0,'note':'Document target JSON not provided.'})
        return result
    targets=json.loads(target_path.read_text(encoding='utf-8'))
    checks=[]
    def add(scope,metric,target,computed,source,decimals=None):
        if isinstance(target,str):
            parsed=target.strip().replace(',','').replace('−','-').replace('+','')
            if '/' in parsed and all(x.isdigit() for x in parsed.split('/')):parsed=parsed.split('/')[0]
            try:
                number=float(parsed)
                if decimals is None:decimals=len(parsed.split('.')[1]) if '.' in parsed else 0
                target=number
            except ValueError:pass
        numeric=isinstance(target,(int,float)) and not isinstance(target,bool)
        if numeric and decimals is None:decimals=0 if isinstance(target,int) else 2
        if computed is None:matches=None;status='unavailable'
        elif numeric:
            tolerance=0.5*10**(-decimals)+1e-10
            matches=abs(float(computed)-target)<=tolerance;status='match' if matches else 'mismatch'
        else:matches=computed==target;status='match' if matches else 'mismatch'
        checks.append({'scope':scope,'metric':metric,'target':target,'computed':computed,'decimals':decimals,'matches':matches,'status':status,'source':source})
    add('data','sha256',targets['data_sha256'],result['metadata']['data_sha256'],'Word appendix')
    for row in targets['config_table'][1:]:
        for key,value in re.findall(r'([A-Za-z_]\w*)＝([^；。]+)',row[1]):
            value=re.match(r'(?:True|False|[+-]?[\d,]+(?:\.\d+)?)',value.strip()).group(0)
            expected={'True':True,'False':False}.get(value.strip(),value.strip().replace(',',''))
            add('shared_config',key,expected,result['metadata']['config'].get(key),'Word table3-4')
    period_checks=[('data',52584,'2020-10-01T05:00:00+00:00','2026-10-01T05:00:00+00:00'),
                   ('full',26304,'2023-10-01T05:00:00+00:00','2026-10-01T05:00:00+00:00'),
                   ('oos',7892,'2025-11-06T09:00:00+00:00','2026-10-01T05:00:00+00:00'),
                   ('rolling',17520,'2024-10-01T05:00:00+00:00','2026-10-01T05:00:00+00:00')]
    for scope,bars,start,end in period_checks:
        if scope=='data':
            actual=result['metadata'];actual_bars=actual['data_bars'];actual_start=actual['data_start_utc'];actual_end=actual['data_end_utc_exclusive']
        else:
            actual=result['rolling'] if scope=='rolling' else result['main'][scope]
            actual_bars=actual.get('metrics',{}).get('bars');actual_start=actual.get('period_start_utc');actual_end=actual.get('period_end_utc_exclusive')
        add(scope,'bars',bars,actual_bars,'Word table3-6')
        add(scope,'period_start_utc',start,actual_start,'Word table3-6')
        add(scope,'period_end_utc_exclusive',end,actual_end,'Word table3-6')
    metric_cols=['total_return_pct','annualized_return_pct','max_drawdown_pct','sharpe_hourly_annualized']
    for row in targets['main_performance_table'][1:]:
        sample='full' if row[0]=='Full' else 'oos';obj='metrics' if row[1]=='45組匯總' else 'buy_hold'
        for key,value in zip(metric_cols,row[2:]):add(f'{sample}/{obj}',key,value,result['main'][sample][obj][key],'Word table4-1')
    layer_keys=['total_return_pct','win_rate_pct','max_drawdown_pct','sharpe_hourly_annualized']
    for row in targets['layer_average_table'][1:]:
        sample='full' if row[0]=='Full' else 'oos';record=next(r for r in result['main'][sample]['layers'] if r['layer']==row[1])
        add(f'{sample}/layer/{row[1]}','strategy_count',row[2],record['strategy_count'],'Word table4-2')
        for key,value in zip(layer_keys,row[3:]):add(f'{sample}/layer/{row[1]}',key,value,record[key],'Word table4-2')
    paired_keys=['mean_return_delta_pp','higher_return_count','mean_mdd_delta_pp','higher_sharpe_count']
    for row in targets['paired_deltas_table'][1:]:
        sample='full' if row[0]=='Full' else 'oos';relation='C-A/B' if 'A/B' in row[1] else 'D-C'
        record=next(r for r in result['main'][sample]['paired'] if r['relation']==relation)
        for key,value in zip(paired_keys,row[2:]):add(f'{sample}/{relation}',key,value,record[key],'Word table4-3')
    cost_keys=['gross_before_costs','fees','slippage_cost','realized_pnl','unrealized_pnl','total_net_pnl']
    for row,key in zip(targets['accounting_table'][1:],cost_keys):
        for index,sample in enumerate(('full','oos'),start=1):add(f'{sample}/costs',key,row[index],result['main'][sample]['costs'][key],'Word table4-4')
    for row in targets['entry_regime_table'][1:]:
        sample='full' if row[0]=='Full' else 'oos';record=next(r for r in result['main'][sample]['regimes'] if r['regime']==row[1])
        for key,value in zip(['closed_trades','win_rate_pct','mean_account_net_pnl'],row[2:]):add(f'{sample}/regime/{row[1]}',key,value,record[key],'Word table4-5')
    for row in targets['annual_results_table'][1:]:
        record=result['main']['full']['year_returns'][int(row[0])-1]
        for key,value in zip(['mean_return_pct','positive_strategy_count'],row[2:]):add(f'full/year{row[0]}',key,value,record[key],'Word table4-6')
    def strategy_id(label):
        layer,components=label.split(' ',1);sid=layer+'_'+components.replace('+','_')
        return sid+('_VOL_REGIME' if layer=='D' else '_VOL' if layer=='C' else '')
    for row in targets['per_strategy_results_table'][1:]:
        sid=strategy_id(row[0]);full=next(r for r in result['main']['full']['per_strategy'] if r['strategy']==sid)
        tail=next(r for r in result['main']['oos']['per_strategy'] if r['strategy']==sid)
        for key,value in zip(['total_return_pct','win_rate_pct','max_drawdown_pct','sharpe_hourly_annualized'],row[1:5]):add(f'full/{sid}',key,value,full[key],'Word appendixA-2')
        add(f'oos/{sid}','total_return_pct',row[5],tail['total_return_pct'],'Word appendixA-2')
    for obj,row in zip(('metrics','buy_hold'),targets['rolling_summary_table'][1:]):
        for key,value in zip(metric_cols,row[1:5]):add(f'rolling/{obj}',key,value,result['rolling'].get(obj,{}).get(key),'Word table5-4')
        cost=result['rolling'].get('costs',{}).get('total_transaction_cost') if obj=='metrics' else result['rolling'].get('buy_hold',{}).get('total_transaction_cost')
        add(f'rolling/{obj}','total_transaction_cost',row[5],cost,'Word table5-4')
    for row in targets['rolling_folds_table'][1:]:
        idx=int(row[0])-1;records=result['rolling'].get('folds',[]);record=records[idx] if len(records)>idx else {}
        add(f'rolling/fold{idx+1}','selected_strategy',strategy_id(row[2]),record.get('selected_strategy'),'Word table5-3')
        for key,value in zip(['train_sharpe','test_return_pct','final_equity'],row[3:]):add(f'rolling/fold{idx+1}',key,value,record.get(key),'Word table5-3')
    rolling_targets=targets['rolling_rules']
    for key,target_key in [('closed_trades','trade_count'),('boundary_liquidations','window_boundary_close_count'),('open_positions','final_open_positions'),('final_equity','final_equity'),('bars','equity_rows')]:
        add('rolling/metrics',key,rolling_targets[target_key],result['rolling'].get('metrics',{}).get(key),'Word section5.3')
    for key,target_key in [('fees','fee_cost'),('slippage_cost','slippage_cost'),('total_transaction_cost','total_cost')]:
        add('rolling/costs',key,rolling_targets[target_key],result['rolling'].get('costs',{}).get(key),'Word section5.3')
    activity_targets={'entries_count':111334,'closed_trades':110330,'open_positions':1004,'entries_rejected_cash':0,
                      'mean_entry_notional':221.71,'mean_closed_net_pnl':0.67,'mean_closed_position_net_return_pct':0.55,
                      'mean_holding_hours':134.49,'mean_locked_principal_pct':23.46,'mean_gross_exposure_pct':23.47,
                      'mean_strategy_time_in_market_pct':88.31,'any_strategy_time_in_market_pct':98.57,
                      'pooled_win_rate_pct':57.68,'mean_strategy_win_rate_pct':58.75,
                      'positive_strategy_count':45,'minimum_strategy_return_pct':5.00,'maximum_strategy_return_pct':30.31}
    for key,value in activity_targets.items():add('full/activity',key,value,result['main']['full']['activity'][key],'Word sections4.1/4.3')
    for sample,cost_target,ratio_target in [('full',1313.73,44.81),('oos',312.65,87.64)]:
        costs=result['main'][sample]['costs']
        add(f'{sample}/costs','total_transaction_cost',cost_target,costs['total_transaction_cost'],'Word section4.3')
        add(f'{sample}/costs','cost_to_gross_pct',ratio_target,costs['total_transaction_cost']/costs['gross_before_costs']*100,'Word section4.3')
    # Other scenarios are separate counterfactual reruns, not algebra on baseline results.
    for row in targets['zero_cost_table'][1:]:
        if '原成本' in row[0]:continue
        for key,value in zip(metric_cols,row[1:]):add('zero_cost/full' if 'Full' in row[0] else 'zero_cost/oos',key,value,None,'Word table5-2; requires separate zero-cost run')
    for row in targets['volume_sensitivity_table'][1:]:
        for key,value in zip(['mean_closed_trades','mean_holding_hours','gross_before_costs','total_transaction_cost','full_total_return_pct','oos_total_return_pct'],row[1:]):
            add(f'volume_sensitivity/{row[0]}',key,value,None,'Word table5-1; requires separate threshold runs')
    result['checks']=checks
    result['summary']={'checked':sum(c['status']!='unavailable' for c in checks),'matched':sum(c['status']=='match' for c in checks),
                       'mismatched':sum(c['status']=='mismatch' for c in checks),'unavailable':sum(c['status']=='unavailable' for c in checks),
                       'total':len(checks),'targets_path':str(target_path.resolve())}
    result['limitations']=targets['known_document_issues']
    return _native(result)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--main-dir',type=Path,required=True)
    parser.add_argument('--rolling-dir',type=Path,required=True);parser.add_argument('--data-path',type=Path,required=True)
    parser.add_argument('--targets-path',type=Path);parser.add_argument('--output',type=Path,default=Path(__file__).with_name('document_reconciliation.json'))
    args=parser.parse_args()
    result=compare_document_targets(args.main_dir,args.rolling_dir,args.data_path,args.targets_path)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    print(json.dumps(result['summary'],ensure_ascii=False))
    for row in result['checks']:
        if row['status']=='mismatch':print(json.dumps(row,ensure_ascii=False))


if __name__=='__main__':main()
