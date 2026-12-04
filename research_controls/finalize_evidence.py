from pathlib import Path
import sys,json,hashlib,math,shutil,zipfile,py_compile
from datetime import datetime,timezone

WORK=Path(__file__).resolve().parent;ROOT=WORK.parents[2];OUT=ROOT/'outputs/rolling_revision_20261204'
sys.path.insert(0,str(WORK/'source_snapshot'))
import pandas as pd
import report_metrics as rm

def sha(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for block in iter(lambda:f.read(4*1024*1024),b''):h.update(block)
    return h.hexdigest()
def read(p):return json.loads(p.read_text(encoding='utf-8-sig'))
def dump(p,v):p.write_text(json.dumps(rm._native(v),ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')

e=read(OUT/'experiments_evidence.json');zero=read(OUT/'zero_cost_evidence.json')
checks=[]
def verify_curve(p,expected,label):
    f=pd.read_csv(p);t=pd.DatetimeIndex(pd.to_datetime(f.timestamp,utc=True));v=rm.performance(f.equity,t,10000)
    assert t.is_unique and t.is_monotonic_increasing
    assert ((t[1:]-t[:-1])==pd.Timedelta(hours=1)).all()
    for k in ['total_return_pct','max_drawdown_pct','sharpe_hourly_annualized']:
        assert math.isclose(v[k],expected[k],abs_tol=1e-8),(label,k,v[k],expected[k])
    checks.append({'check':label,'bars':len(f),'status':'PASS'})

for sample,r in e['main_long_only'].items():verify_curve(OUT/f'long_only_{sample}_aggregate_equity.csv',r,f'long_only_{sample}_stored_curve')
for sample,r in zero['main'].items():verify_curve(OUT/f'zero_cost_{sample}_aggregate_equity.csv',r,f'zero_cost_{sample}_stored_curve')
verify_curve(WORK/'raw/long_only_walk_forward/walk_forward_equity.csv',e['rolling_long_only']['metrics'],'long_only_rolling_stored_curve')
for period,b in e['benchmarks'].items():
    for label,r in b.items():verify_curve(OUT/f'benchmark_{period}_{label}_equity.csv',r,f'benchmark_{period}_{label}_stored_curve')
per=pd.read_csv(OUT/'long_only_per_strategy_summary.csv')
for sample,r in e['main_long_only'].items():
    f=per[per['sample'].eq(sample)]
    assert len(f)==45 and int(f.short_round_trips.sum())==0
    assert int(f.round_trips.sum())==r['closed_trades_all_45']
    for k in ['fees','slippage_cost','total_transaction_cost']:
        assert math.isclose(float(f[k].mean()),r['costs'][k],abs_tol=1e-8)
checks.append({'check':'long_only_90_strategy_rows_counts_and_average_costs','rows':len(per),'status':'PASS'})
folds=pd.read_csv(OUT/'long_only_rolling_folds.csv');rank=pd.read_csv(OUT/'long_only_rolling_ranking.csv')
assert len(folds)==8 and len(rank)==360
for row in folds.itertuples(index=False):
    eligible=rank[(rank.fold==row.fold)&(rank.round_trips>=30)].sort_values(['sharpe_hourly_annualized','total_return_pct','strategy'],ascending=[False,False,True])
    assert len(eligible)==int(row.eligible_candidates) and eligible.strategy.iloc[0]==row.selected_strategy
    if row.fold>1:assert math.isclose(row.initial_equity,folds.loc[folds.fold==row.fold-1,'final_equity'].iloc[0],abs_tol=1e-8)
checks.append({'check':'rolling_360_ranking_rows_8_reselections_and_cash_continuity','rows':360,'status':'PASS'})
original_run=Path(e['source_run'])
for sample,r in e['main_original'].items():
    suffix='' if sample=='full' else '_oos';num=None;den=None
    for sid in pd.read_csv(original_run/'automatic_backtest/summary.csv').query('sample == @sample').strategy:
        f=pd.read_csv(original_run/f'automatic_backtest/equity_{sid}{suffix}.csv',usecols=['position_notional','equity'])
        n=f.position_notional.to_numpy();d=f.equity.to_numpy()
        num=n if num is None else num+n;den=d if den is None else den+d
    assert math.isclose(float((num/den).mean()*100),r['mean_gross_exposure_pct'],abs_tol=1e-10)
f=pd.read_csv(original_run/'walk_forward/walk_forward_equity.csv',usecols=['position_notional','equity'])
assert math.isclose(float((f.position_notional/f.equity).mean()*100),e['rolling_original']['mean_gross_exposure_pct'],abs_tol=1e-10)
checks.append({'check':'gross_exposure_uses_absolute_position_notional_not_collateral_asset_value','status':'PASS','rows':45+45+1})
protected=read(WORK/'protected_original_sha256_before.json')
for p,h in protected.items():assert sha(Path(p))==h,p
checks.append({'check':'all_original_csv_data_and_code_hashes_unchanged_after_all_controls','files':len(protected),'status':'PASS'})
e['methods']['fixed_25pct_reference']='An additional 25% BTC / 75% cash initial allocation was locked before this revision control calculation and used unchanged for all three periods, with the same entry fee/slippage and no rebalancing or final liquidation. It is a round-number retrospective reference, not a claim that the original historical study was preregistered. The realized average BTC exposure drifts with price and is reported separately.'
e['zero_cost_control']={'evidence_file':'zero_cost_evidence.json','main':zero['main'],'changed_fields':['fee_rate','slippage_rate'],'fresh_45_strategy_full_and_tail_execution':True}
e['stored_curve_validation']=checks
e['exposure_definition_qa']='Independent source-line QA: gross marked notional uses engine position_notional=(long_position_qty+short_position_qty)*close. position_value=locked collateral plus directional unrealized PnL is accounting asset value and must not be labelled gross exposure. All reported original/zero-cost/long-only exposure values and calibrated references use position_notional. Main performance, costs and fixed 25% reference are unchanged by this distinction.'
e['validation_timestamp_utc']=datetime.now(timezone.utc).isoformat()
replay_proof=WORK/'portable_replay_check_v2/replay_checks.json'
if replay_proof.is_file():
    proof=read(replay_proof)
    assert proof['all_controls_reproduced'] and proof['network_used'] is False
    assert sha(WORK/'reproduce_controls.py')==sha(WORK/'package/reproduce_controls.py')
    proof.update(checked_at_utc=datetime.now(timezone.utc).isoformat(),replay_script_sha256=sha(WORK/'reproduce_controls.py'),
        checks='Independent complete replay from delivered local source/data: long-only 45 Full + 45 tail, all 360 training rankings + 8 tests, all 13 passive benchmark curves including exact mean-exposure calibration and terminal-liquidation distinction, and zero-cost 45 Full + 45 tail. Compared return, MDD and Sharpe at absolute tolerance 1e-8; passive curves also compare mean exposure.')
    e['portable_replay_validation']=proof
    dump(OUT/'experiments_portable_replay_validation.json',proof)
e['finalization_script_sha256']=sha(Path(__file__))
dump(OUT/'experiments_evidence.json',e)
pd.DataFrame(checks).to_csv(OUT/'experiments_validation.csv',index=False,encoding='utf-8-sig')
methods=(OUT/'experiments_method_and_command.txt').read_text(encoding='utf-8')
if '\n固定25%' not in methods:
    methods+='\n固定25% BTC／75%現金\n'+e['methods']['fixed_25pct_reference']+'\n\n零成本敏感度\n'+zero['method']+'\n命令\n'+zero['execution_command']+'\n'
(OUT/'experiments_method_and_command.txt').write_text(methods,encoding='utf-8')
relevant=lambda p:p.name.startswith(('benchmark_','long_only_','experiments_','zero_cost_')) and p.suffix in ('.csv','.json','.txt') and 'sha256' not in p.name and p.name!='experiments_evidence_partial.json'
outputs=[p for p in OUT.iterdir() if p.is_file() and relevant(p)]
logs=[WORK/n for n in ['execution.log','zero_cost_execution.log','portable_replay_execution_v2.log'] if (WORK/n).is_file()]
all_paths=outputs+list((WORK/'raw').rglob('*.*'))+list((WORK/'source_snapshot').glob('*.py'))+list(WORK.glob('*.py'))+logs+[WORK/'protected_original_sha256_before.json',WORK/'protected_original_sha256_after.json']
dump(OUT/'experiments_output_sha256.json',{str(p.resolve()):sha(p) for p in sorted(all_paths)})

package=WORK/'package';package.mkdir(exist_ok=True)
shutil.copytree(WORK/'source_snapshot',package/'source_snapshot',dirs_exist_ok=True)
shutil.copytree(WORK/'raw',package/'raw',dirs_exist_ok=True)
for p in WORK.glob('*.py'):shutil.copy2(p,package/p.name)
for p in logs:shutil.copy2(p,package/p.name)
superseded_log=package/'portable_replay_execution.log'
if superseded_log.is_file() and superseded_log.resolve().is_relative_to(package.resolve()):superseded_log.unlink()
for name in ['protected_original_sha256_before.json','protected_original_sha256_after.json']:shutil.copy2(WORK/name,package/name)
reference=package/'reference';reference.mkdir(exist_ok=True)
for p in outputs+[OUT/'experiments_output_sha256.json']:shutil.copy2(p,reference/p.name)
(reference/'automatic_backtest').mkdir(exist_ok=True)
run=Path(e['source_run'])
shutil.copy2(run/'automatic_backtest/run_metadata.json',reference/'automatic_backtest/run_metadata.json')
shutil.copy2(Path(e['data_file']),package/Path(e['data_file']).name)
readme='''教師修訂補算證據包（2026-12-04）

內容：凍結39欄設定；原OHLCV；既有引擎來源快照；只做多45組Full與尾段、完整360候選重選8輪滾動；固定25%與各期事後曝險匹配BTC／現金參考；零成本45組Full與尾段；逐組成交、未平倉、權益；摘要曲線與SHA256。

優先閱讀 reference/experiments_evidence.json、reference/experiments_summary.csv、reference/zero_cost_evidence.json、reference/experiments_method_and_command.txt。

只做多只改 shorts_enabled=False。零成本另只改fee_rate=0與slippage_rate=0。沒有抓取行情、搜尋新參數或改動既有部署。原輸入與CSV輸出前後雜湊一致。

重跑：使用已有numpy與pandas的Python執行（此機實際用Codex附帶Python，精確路徑與版本見evidence）：
python reproduce_controls.py --output-dir replay_output --workers 2
重跑入口只讀本包資料並寫指定輸出，會核對輸入SHA256與各控制結果。Windows需以此腳本入口執行，避免互動環境的多程序限制。原始exact執行腳本記錄了當時的絕對路徑；reproduce_controls.py則以解壓資料夾為基準。

Full=2023-10-01 05:00 UTC至2026-10-01 05:00 UTC（終點不含）；尾段=2025-11-06 09:00 UTC起；rolling=2024-10-01 05:00 UTC起。台灣時間加8小時。
成本為USDT／10,000初始本金平均帳戶。主回測交易數為45帳戶總和，並另列平均；rolling只有一個帳戶。百分比欄直接以百分點表示。
曝險採position_notional=(long_qty+short_qty)*close，逐時合計絕對名目曝險／合計權益之時間平均。原報告以position_value產生的23.47%是部位帳面價值比，並非嚴格總名目曝險。固定初始BTC配置因價格漂移，實際平均曝險另列；calibrated_mean_exposure_btc_cash才是用曝險方程事後校準至同期相同平均名目曝險的診斷，沒有以報酬或風險選比例。25%在本次修訂補算前鎖定，仍非真正未見驗證。
新增被動基準不強平；rolling策略保留每季及最終平倉。原31.409606%B&H含最終平倉另列，未平倉全額rolling參考為31.567461%。
原39欄共用參數曾使用完整歷史選取，所有新增控制仍屬回溯敏感度／診斷。
'''
(package/'README_補算重現.txt').write_text(readme,encoding='utf-8')
# Syntax check writes only package-local cache, which is excluded from delivery.
for p in package.glob('*.py'):py_compile.compile(str(p),doraise=True)
members=[p for p in package.rglob('*') if p.is_file() and '__pycache__' not in p.parts and p.name!='PACKAGE_SHA256.json']
dump(package/'PACKAGE_SHA256.json',{str(p.relative_to(package)).replace('\\','/'):sha(p) for p in sorted(members)})
zip_path=OUT/'experiments_reproduction.zip'
with zipfile.ZipFile(zip_path,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=1) as z:
    for p in sorted(package.rglob('*')):
        if p.is_file() and '__pycache__' not in p.parts:z.write(p,p.relative_to(package))
dump(OUT/'experiments_package_sha256.json',{'file':zip_path.name,'sha256':sha(zip_path),'size_bytes':zip_path.stat().st_size,'member_count':len(members)+1})
print(f'PASS {len(checks)} stored-output checks; {len(protected)} original protected files unchanged. Package {zip_path.stat().st_size/1e6:.1f} MB')
