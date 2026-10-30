"""BTC/USDT 1h 三年滾動校準（walk-forward）回測。

流程：
1. 從 OKX 取得截至最新「已收盤」K 線的六年 BTC/USDT 現貨資料。
2. 前三年只用來建立技術指標與策略樣本；第三年起才允許真實（模擬）交易。
3. 每一根交易 K 線收盤時，僅以當時之前三年已完成的交易來評估候選策略。
4. 由得分最高的策略產生訊號，並在下一根 K 線開盤價成交。

這是研究用的現貨回測。現貨帳戶不能放空，所以所有策略的 short 訊號都會忽略；
若要回測多空，必須改用對應的永續合約資料並加入 funding、槓桿與清算規則。

安裝：pip install ccxt pandas numpy
執行：python walk_forward_btc_backtest.py
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import time

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class Config:
    symbol: str = "BTC/USDT"
    timeframe: str = "1h"
    history_years: int = 6
    training_years: int = 3
    initial_capital: float = 10_000.0
    trade_notional: float = 50.0
    fee_rate: float = 0.001  # 0.1% taker fee；請依自己的 OKX 帳戶費率調整
    slippage_rate: float = 0.0002  # 每次成交額外假設 2 bps 滑價
    min_training_trades: int = 12
    volume_ma_period: int = 12
    volume_breakout_multiplier: float = 1.5
    high_volume_multiplier: float = 2.0
    cache_file: Path = Path("BTC_USDT_OKX_1h_6y.csv")
    output_file: Path = Path("walk_forward_result.json")
    trades_file: Path = Path("walk_forward_trades.csv")


CFG = Config()
STRATEGIES = (
    "macd_baseline",
    "trend_filter",
    "macd_sar",
    "macd_bb",
    "macd_rsi",
    "bb_sar",
    "bb_rsi",
    "sar_rsi",
    "volume_breakout",
)

# 每個三年窗口的交易集合只有在新交易進出窗口時才會改變；快取可避免逐時重算相同績效。
_SCORE_CACHE: dict[int, tuple[np.ndarray, np.ndarray, dict[tuple[int, int], dict[str, float]]]] = {}


def completed_hour_utc() -> pd.Timestamp:
    """回傳目前之前的最後一根完整小時 K 線的起點（UTC）。"""
    return pd.Timestamp.now(tz="UTC").floor("h") - pd.Timedelta(hours=1)


def load_ohlcv(config: Config) -> pd.DataFrame:
    """分頁抓取六年 K 線，並快取到 CSV；不採用正在形成的 K 線。"""
    try:
        import ccxt
    except ImportError as exc:
        raise RuntimeError("缺少 ccxt。請先執行：pip install -r requirements.txt") from exc

    end = completed_hour_utc()
    start = end - pd.DateOffset(years=config.history_years) + pd.Timedelta(hours=1)

    if config.cache_file.exists():
        cached = pd.read_csv(config.cache_file, parse_dates=["timestamp"])
        cached["timestamp"] = pd.to_datetime(cached["timestamp"], utc=True)
        cached = cached.drop_duplicates("timestamp").sort_values("timestamp")
        if cached["timestamp"].min() <= start and cached["timestamp"].max() >= end:
            print(f"使用快取：{config.cache_file}")
            return cached[(cached["timestamp"] >= start) & (cached["timestamp"] <= end)].reset_index(drop=True)

    exchange = ccxt.okx({"enableRateLimit": True})
    since_ms = int(start.timestamp() * 1000)
    end_ms = int((end + pd.Timedelta(hours=1)).timestamp() * 1000)
    rows: list[list[float]] = []
    limit = 300

    print(f"下載 {config.symbol} {config.timeframe}：{start} 至 {end}")
    while since_ms < end_ms:
        try:
            batch = exchange.fetch_ohlcv(config.symbol, config.timeframe, since=since_ms, limit=limit)
        except ccxt.NetworkError as exc:
            print(f"網路錯誤，5 秒後重試：{exc}")
            time.sleep(5)
            continue
        except ccxt.ExchangeError as exc:
            raise RuntimeError(f"OKX 拒絕資料請求：{exc}") from exc

        if not batch:
            break
        rows.extend(batch)
        next_since = batch[-1][0] + 3_600_000
        if next_since <= since_ms:
            raise RuntimeError("交易所回傳的時間戳未前進，為避免無限迴圈已停止。")
        since_ms = next_since
        print(f"已下載到 {pd.to_datetime(batch[-1][0], unit='ms', utc=True)}", end="\r")

    frame = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    if frame.empty:
        raise RuntimeError("未取得任何 K 線資料。")
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
    frame = (
        frame.drop_duplicates("timestamp")
        .sort_values("timestamp")
        .query("timestamp >= @start and timestamp <= @end")
        .reset_index(drop=True)
    )
    if len(frame) < 24 * 365 * config.history_years * 0.98:
        raise RuntimeError(f"資料筆數不足（僅 {len(frame)} 筆），請檢查交易所回應或資料缺口。")
    frame.to_csv(config.cache_file, index=False)
    print(f"\n下載完成，共 {len(frame):,} 根 K 線，已快取至 {config.cache_file}")
    return frame


def rsi(close: pd.Series, length: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(100).where(gain.notna())


def parabolic_sar(high: pd.Series, low: pd.Series, close: pd.Series, step: float = 0.02, maximum: float = 0.2) -> pd.Series:
    """自行實作 PSAR，避免從欄位位置猜測 pandas_ta 的輸出。"""
    h, l, c = high.to_numpy(), low.to_numpy(), close.to_numpy()
    result = np.full(len(close), np.nan)
    if len(close) < 2:
        return pd.Series(result, index=close.index, name="psar")

    bull = c[1] >= c[0]
    sar = l[0] if bull else h[0]
    extreme = h[0] if bull else l[0]
    acceleration = step
    result[0] = sar

    for i in range(1, len(close)):
        candidate = sar + acceleration * (extreme - sar)
        if bull:
            candidate = min(candidate, l[i - 1], l[i - 2] if i > 1 else l[i - 1])
            if l[i] < candidate:
                bull, sar, extreme, acceleration = False, extreme, l[i], step
            else:
                sar = candidate
                if h[i] > extreme:
                    extreme, acceleration = h[i], min(maximum, acceleration + step)
        else:
            candidate = max(candidate, h[i - 1], h[i - 2] if i > 1 else h[i - 1])
            if h[i] > candidate:
                bull, sar, extreme, acceleration = True, extreme, h[i], step
            else:
                sar = candidate
                if l[i] < extreme:
                    extreme, acceleration = l[i], min(maximum, acceleration + step)
        result[i] = sar
    return pd.Series(result, index=close.index, name="psar")


def add_indicators(frame: pd.DataFrame, config: Config = CFG) -> pd.DataFrame:
    df = frame.copy()
    df["ema_12"] = df["close"].ewm(span=12, adjust=False, min_periods=12).mean()
    df["ema_26"] = df["close"].ewm(span=26, adjust=False, min_periods=26).mean()
    df["macd"] = df["ema_12"] - df["ema_26"]
    df["macd_signal"] = df["macd"].ewm(span=9, adjust=False, min_periods=9).mean()
    df["macd_cross_up"] = (df["macd"] > df["macd_signal"]) & (df["macd"].shift(1) <= df["macd_signal"].shift(1))
    df["macd_cross_down"] = (df["macd"] < df["macd_signal"]) & (df["macd"].shift(1) >= df["macd_signal"].shift(1))
    df["rsi"] = rsi(df["close"])

    df["bb_middle"] = df["close"].rolling(20, min_periods=20).mean()
    bb_std = df["close"].rolling(20, min_periods=20).std(ddof=0)
    df["bb_upper"] = df["bb_middle"] + 2 * bb_std
    df["bb_lower"] = df["bb_middle"] - 2 * bb_std
    df["bb_width_pct"] = 100 * (df["bb_upper"] - df["bb_lower"]) / df["bb_middle"]
    df["bb_width_ma50"] = df["bb_width_pct"].rolling(50, min_periods=50).mean()

    typical = (df["high"] + df["low"] + df["close"]) / 3
    money_flow = typical * df["volume"]
    positive = money_flow.where(typical.diff() > 0, 0.0).rolling(12, min_periods=12).sum()
    negative = money_flow.where(typical.diff() < 0, 0.0).rolling(12, min_periods=12).sum()
    df["mfi"] = 100 - 100 / (1 + positive / negative.replace(0, np.nan))
    df["mfi_cross_down_80"] = (df["mfi"].shift(1) >= 80) & (df["mfi"] < 80)
    df["volume_ma"] = df["volume"].rolling(config.volume_ma_period, min_periods=config.volume_ma_period).mean()
    df["volume_ratio"] = df["volume"] / df["volume_ma"]
    df["prior_high_20"] = df["high"].rolling(20, min_periods=20).max().shift(1)
    df["high_volume_exhaustion"] = (df["high"] >= df["prior_high_20"]) & (df["volume_ratio"] >= config.high_volume_multiplier) & df["mfi_cross_down_80"]
    df["psar"] = parabolic_sar(df["high"], df["low"], df["close"])

    df["regime"] = np.select(
        [
            df["bb_width_pct"] < df["bb_width_ma50"],
            (df["bb_width_pct"] >= df["bb_width_ma50"]) & (df["mfi"] >= 50),
            (df["bb_width_pct"] >= df["bb_width_ma50"]) & (df["mfi"] < 50),
        ],
        ["choppy", "bull", "bear"],
        default="unknown",
    )
    return df


def signal(strategy: str, row: object, position: int, config: Config = CFG) -> str | None:
    """在本根收盤產生訊號；交易引擎會於下一根開盤才執行。"""
    values = (row.macd, row.macd_signal, row.rsi, row.mfi, row.bb_lower, row.bb_middle, row.bb_upper, row.psar, row.volume_ratio)
    if any(pd.isna(value) for value in values):
        return None
    bull, bear, choppy = row.regime == "bull", row.regime == "bear", row.regime == "choppy"
    macd_up, macd_down = row.macd > row.macd_signal, row.macd < row.macd_signal
    macd_cross_up, macd_cross_down = bool(row.macd_cross_up), bool(row.macd_cross_down)
    above_sar, below_sar = row.close > row.psar, row.close < row.psar

    if position == 1:
        exits = {
            "macd_baseline": macd_cross_down,
            "trend_filter": macd_cross_down or below_sar,
            "macd_sar": macd_down or below_sar,
            "macd_bb": macd_down or row.close < row.bb_lower,
            "macd_rsi": macd_down or row.rsi > 70 or row.rsi < 40,
            "bb_sar": row.high >= row.bb_upper or below_sar,
            "bb_rsi": (row.high >= (row.bb_middle if choppy else row.bb_upper)) or (row.close < row.bb_lower * 0.98 if choppy else row.rsi < 40),
            "sar_rsi": (row.rsi >= 50 if choppy else row.rsi > 70) or below_sar,
            "volume_breakout": below_sar or row.close < row.bb_middle or bool(row.high_volume_exhaustion),
        }
        return "exit" if exits[strategy] else None

    entries = {
        "macd_baseline": macd_cross_up,
        "trend_filter": bull and macd_cross_up and 50 < row.rsi < 70 and row.close > row.bb_middle,
        "macd_sar": bull and macd_up and above_sar,
        "macd_bb": bull and macd_up and row.close > row.bb_middle,
        "macd_rsi": bull and macd_up and 50 < row.rsi < 70,
        "bb_sar": bull and row.close <= row.bb_lower * 1.01 and above_sar,
        "bb_rsi": (bull and row.close > row.bb_middle and 50 < row.rsi < 70) or (choppy and row.close <= row.bb_lower * 1.01 and row.rsi < 35),
        "sar_rsi": bull and above_sar and 50 < row.rsi < 70,
        "volume_breakout": bull and row.close > row.bb_upper and row.volume_ratio >= config.volume_breakout_multiplier and 50 <= row.mfi < 80,
    }
    return "enter_long" if entries[strategy] else None


def pnl_long(entry_price: float, exit_price: float, config: Config) -> float:
    gross = config.trade_notional * (exit_price - entry_price) / entry_price
    costs = config.trade_notional * 2 * (config.fee_rate + config.slippage_rate)
    return gross - costs


def simulate_strategy(df: pd.DataFrame, strategy: str, config: Config) -> pd.DataFrame:
    """以固定 $50 名目金額建立策略的歷史已平倉交易樣本。"""
    pending: str | None = None
    entry_price: float | None = None
    entry_time: pd.Timestamp | None = None
    trades: list[dict[str, object]] = []

    for row in df.itertuples(index=False):
        if pending == "enter_long" and entry_price is None:
            entry_price, entry_time = row.open, row.timestamp
        elif pending == "exit" and entry_price is not None:
            trades.append({
                "strategy": strategy, "entry_time": entry_time, "exit_time": row.timestamp,
                "entry": entry_price, "exit": row.open, "pnl": pnl_long(entry_price, row.open, config),
            })
            entry_price, entry_time = None, None
        pending = None

        action = signal(strategy, row, 1 if entry_price is not None else 0)
        if action is not None:
            pending = action

    # 訓練樣本只採納完整交易；未平倉部位不拿來美化選擇結果。
    columns = ["strategy", "entry_time", "exit_time", "entry", "exit", "pnl"]
    return pd.DataFrame(trades, columns=columns)


def score_window(trades: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp, config: Config) -> dict[str, float]:
    cache_id = id(trades)
    if cache_id not in _SCORE_CACHE:
        entries = trades["entry_time"].astype("int64").to_numpy()
        exits = trades["exit_time"].astype("int64").to_numpy()
        _SCORE_CACHE[cache_id] = (entries, exits, {})
    entries, exits, cached_scores = _SCORE_CACHE[cache_id]
    left = int(np.searchsorted(entries, start.value, side="left"))
    right = int(np.searchsorted(exits, end.value, side="left"))
    key = (left, right)
    if key in cached_scores:
        return cached_scores[key]
    window = trades.iloc[left:max(left, right)]
    count = len(window)
    if count < config.min_training_trades:
        result = {"score": -np.inf, "trades": float(count), "net_pnl": 0.0, "drawdown": np.inf}
        cached_scores[key] = result
        return result

    equity = config.initial_capital + window["pnl"].cumsum()
    drawdown = ((equity / equity.cummax()) - 1).min() * 100
    net_pnl = float(window["pnl"].sum())
    # 以淨利減去一半最大回撤作為策略選擇分數；所有策略都使用相同 $50 名目金額。
    score = net_pnl - 0.5 * abs(float(drawdown))
    result = {"score": score, "trades": float(count), "net_pnl": net_pnl, "drawdown": float(drawdown)}
    cached_scores[key] = result
    return result


def choose_strategy(samples: dict[str, pd.DataFrame], at: pd.Timestamp, config: Config) -> tuple[str | None, dict[str, dict[str, float]]]:
    start = at - pd.DateOffset(years=config.training_years)
    scores = {name: score_window(trades, start, at, config) for name, trades in samples.items()}
    eligible = {name: value for name, value in scores.items() if np.isfinite(value["score"])}
    return (max(eligible, key=lambda name: eligible[name]["score"]) if eligible else None), scores


def walk_forward(df: pd.DataFrame, samples: dict[str, pd.DataFrame], config: Config) -> tuple[pd.DataFrame, pd.DataFrame]:
    """第三年起，每根 K 線用前 3 年的已完成樣本選策略，並於次根開盤交易。"""
    trade_start = df["timestamp"].iloc[0] + pd.DateOffset(years=config.training_years)
    start_idx = int(df.index[df["timestamp"] >= trade_start][0])
    capital = config.initial_capital
    pending: tuple[str, str] | None = None  # (action, strategy)
    entry_price: float | None = None
    entry_time: pd.Timestamp | None = None
    active_strategy: str | None = None
    trades: list[dict[str, object]] = []
    equity_rows: list[dict[str, object]] = []

    for i in range(start_idx, len(df)):
        row = df.iloc[i]
        if pending is not None and pending[0] == "enter_long":
            active_strategy = pending[1]
            entry_price, entry_time = float(row.open), row.timestamp
            pending = None
        elif pending is not None and pending[0] == "exit":
            if entry_price is not None:
                realized = pnl_long(entry_price, float(row.open), config)
                capital += realized
                trades.append({
                    "strategy": active_strategy, "entry_time": entry_time, "exit_time": row.timestamp,
                    "entry": entry_price, "exit": float(row.open), "pnl": realized,
                })
            entry_price, entry_time, active_strategy, pending = None, None, None, None

        selected, scores = choose_strategy(samples, row.timestamp, config)
        if entry_price is not None and active_strategy is not None:
            action = signal(active_strategy, row, position=1)
            if action == "exit":
                pending = ("exit", active_strategy)
        elif selected is not None:
            # 只在「當根確實有進場訊號」的策略間比較三年成績，避免最佳策略無訊號而完全錯過交易。
            signalled = [name for name in STRATEGIES if np.isfinite(scores[name]["score"]) and signal(name, row, position=0) == "enter_long"]
            if signalled:
                entry_strategy = max(signalled, key=lambda name: scores[name]["score"])
                pending = ("enter_long", entry_strategy)

        unrealized = pnl_long(entry_price, float(row.close), config) + config.trade_notional * (config.fee_rate + config.slippage_rate) if entry_price is not None else 0.0
        equity_rows.append({
            "timestamp": row.timestamp, "equity": capital + unrealized, "capital": capital,
            "position": "long" if entry_price is not None else "flat", "selected_strategy": selected,
            "selected_score": scores[selected]["score"] if selected is not None else np.nan,
        })

    # 以最後一根收盤強制結算，使最終績效與資金曲線一致。
    if entry_price is not None:
        final = df.iloc[-1]
        realized = pnl_long(entry_price, float(final.close), config)
        capital += realized
        trades.append({
            "strategy": active_strategy, "entry_time": entry_time, "exit_time": final.timestamp,
            "entry": entry_price, "exit": float(final.close), "pnl": realized, "forced_exit": True,
        })
        equity_rows[-1]["equity"] = capital
        equity_rows[-1]["capital"] = capital
        equity_rows[-1]["position"] = "flat"

    trade_columns = ["strategy", "entry_time", "exit_time", "entry", "exit", "pnl", "forced_exit"]
    return pd.DataFrame(trades, columns=trade_columns), pd.DataFrame(equity_rows)


def report(trades: pd.DataFrame, equity: pd.DataFrame, config: Config) -> dict[str, float]:
    final_capital = float(equity["equity"].iloc[-1])
    drawdown = ((equity["equity"] / equity["equity"].cummax()) - 1).min() * 100
    wins = trades.loc[trades["pnl"] > 0, "pnl"]
    losses = trades.loc[trades["pnl"] < 0, "pnl"]
    return {
        "initial_capital": config.initial_capital,
        "final_capital": final_capital,
        "return_pct": (final_capital / config.initial_capital - 1) * 100,
        "trades": int(len(trades)),
        "win_rate_pct": float((trades["pnl"] > 0).mean() * 100) if not trades.empty else 0.0,
        "max_drawdown_pct": float(drawdown),
        "profit_factor": float(wins.sum() / abs(losses.sum())) if not losses.empty else float("inf"),
    }


def main() -> None:
    raw = load_ohlcv(CFG)
    data = add_indicators(raw)
    samples = {name: simulate_strategy(data, name, CFG) for name in STRATEGIES}
    trades, equity = walk_forward(data, samples, CFG)
    metrics = report(trades, equity, CFG)

    trades.to_csv(CFG.trades_file, index=False)
    serializable = {key: (None if np.isinf(value) else value) for key, value in metrics.items()}
    CFG.output_file.write_text(json.dumps(serializable, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(serializable, ensure_ascii=False, indent=2))
    print(f"交易紀錄：{CFG.trades_file}")
    print(f"績效摘要：{CFG.output_file}")


if __name__ == "__main__":
    main()
