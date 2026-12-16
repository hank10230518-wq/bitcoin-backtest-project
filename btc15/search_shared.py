"""Reproducible full-period search for one configuration across 33 strategies."""
import argparse
import hashlib
import json
import random
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pandas as pd

import btc_exhaustive_backtest as engine
from joint_event_evaluator import Evaluator
from parameter_ranges import DOMAINS


def score(evaluator, config):
    values, count = evaluator.evaluate(config, full=True)
    assert count == 33
    returns, longs, shorts, wins, _ = values.T
    trades = longs + shorts
    rates = np.divide(wins, trades, out=np.zeros_like(wins), where=trades > 0)
    return dict(mean_return=float(returns.mean()), win=float(rates.mean()*100),
                profitable=int((returns > 0).sum()), worst=float(returns.min()),
                long_min=int(longs.min()), short_min=int(shorts.min()), closed=int(trades.sum()))


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", type=Path, default=engine.DEFAULT_CSV)
    parser.add_argument("--out", type=Path, default=Path("results/shared_search"))
    parser.add_argument("--count", type=int, default=10240)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--seed-config", type=Path, default=Path(__file__).with_name("seed.json"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    start = engine.Config(**json.loads(args.seed_config.read_text(encoding="utf-8")))
    engine.validate_config(start)
    raw = engine.load_ohlcv(args.csv)
    specs = engine.build_strategy_specs()
    evaluator = Evaluator(raw, start, specs)
    baseline = score(evaluator, start)
    print("Baseline", baseline, flush=True)
    domains = {key: values for group in DOMAINS.values() for key, values in group.items()
               if not isinstance(values[0], bool)}
    domains["max_stop_loss_pct"] = (.025, .035, .045, .05, .055, .06, .065, .07, .075)
    domains["take_profit_pct"] = (.03, .035, .04, .045, .05, .055, .06, .065, .07, .08)
    rng = random.Random(151216)
    seen = {tuple(asdict(start).values())}
    records = [(start, baseline)]
    finalists = [(start, baseline)]
    for period in domains["cci_period"]:
        evaluator.cci(period)
    print("Indicator cache ready", flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        while len(records) < args.count:
            batch = []
            while len(batch) < min(128, args.count-len(records)):
                parent = start if rng.random() < .30 else rng.choice(finalists[:20])[0]
                changes = {}
                for key in rng.sample(list(domains), rng.randint(1, 7)):
                    choices = domains[key]
                    if rng.random() < .65:
                        choices = sorted(choices, key=lambda x: abs(x-getattr(parent, key)))[:5]
                    changes[key] = rng.choice(choices)
                candidate = replace(parent, **changes)
                try:
                    engine.validate_config(candidate)
                except ValueError:
                    continue
                key = tuple(asdict(candidate).values())
                if key not in seen:
                    seen.add(key)
                    batch.append(candidate)
            for candidate, row in zip(batch, pool.map(lambda cfg: score(evaluator, cfg), batch)):
                records.append((candidate, row))
                if (min(row["long_min"], row["short_min"]) >= 50 and row["closed"] >= 5000
                        and row["win"] >= baseline["win"] - 1e-9):
                    finalists.append((candidate, row))
            finalists.sort(key=lambda item: (item[1]["mean_return"], item[1]["win"]), reverse=True)
            if len(records) % 512 <= 1 or len(records) == args.count:
                print(len(records), "eligible", len(finalists), "best", finalists[0][1], flush=True)
    best, outcome = finalists[0]
    pd.DataFrame([{**row, **asdict(cfg)} for cfg, row in records]).to_csv(args.out/"trials.csv", index=False)
    values, _ = evaluator.evaluate(best, full=True)
    report = dict(data_sha256=hashlib.sha256(args.csv.read_bytes()).hexdigest(),
                  trials=len(records), eligible=len(finalists), baseline=baseline, result=outcome,
                  config=asdict(best), strategies={s.strategy_id: list(v) for s, v in zip(specs, values)})
    (args.out/"selection.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    run()
