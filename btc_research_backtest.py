"""BTC/USDT 1-hour research backtest based on 專題0621.docx.

The program compares the four strategy layers defined in the paper:

    A  MACD crossover baseline
    B  multi-indicator confirmation (MACD, RSI, Bollinger Bands, PSAR)
    C  B + volume-confirmed breakout and Volume Bonus scale-in
    D  C + MFI market-regime switching

Signals are calculated only after a candle closes and are filled at the next
candle's open.  This prevents the most common look-ahead error in indicator
backtests.  Intrabar stops are filled conservatively from the OHLC range.

The paper leaves several parameters unspecified or contradictory (for example,
12 vs. 20 volume bars and two-of-four votes vs. all-factor confirmation).  The
defaults below use its formal 3.4--3.7 rules where possible and expose every
assumption as a command-line option.  The implementation is long-only because
the document specifies concrete long-entry rules but not a complete short rule.

Examples
--------
Use an existing OHLCV CSV:
    python btc_research_backtest.py --csv BTC_USDT_OKX_1h_6y.csv

Use a fixed USD-sized order instead of risk-based sizing:
    python btc_research_backtest.py --csv BTC_USDT_OKX_1h_6y.csv \
        --initial-cash 10000 --trade-notional 10

Download fresh completed hourly candles from OKX with ccxt, then run:
    python btc_research_backtest.py --fetch --years 6 \
        --csv BTC_USDT_OKX_1h_latest.csv --output-dir results_latest

CSV columns required: timestamp, open, high, low, close, volume.
Install dependencies when needed: pip install ccxt pandas numpy
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import time
from typing import Any, Literal

import numpy as np
import pandas as pd


HOURS_PER_YEAR = 24 * 365
STRATEGIES = ("A_macd", "B_multifactor", "C_volume", "D_regime")
REQUIRED_COLUMNS = ("timestamp", "open", "high", "low", "close", "volume")


@dataclass
class BacktestConfig:
    """Explicit assumptions for rules that the source document does not fix."""

    initial_cash: float = 10_000.0
    fee_rate: float = 0.001  # 0.10% per side; change to the actual fee tier.
    slippage_rate: float = 0.0002  # 2 bps per side.

    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    rsi_period: int = 14
    bb_period: int = 20
    bb_std: float = 2.0
    psar_step: float = 0.02
    psar_maximum: float = 0.20
    mfi_period: int = 14
    atr_period: int = 14
    volume_period: int = 20

    vote_threshold: int = 2  # Paper states "at least two of four" in one section.
    mfi_bull: float = 55.0
    mfi_choppy_low: float = 45.0
    mfi_choppy_high: float = 55.0
    breakout_volume_multiple: float = 1.5
    shock_volume_multiple: float = 2.0

    risk_per_trade: float = 0.01
    # When set, this overrides ATR/risk sizing for every new base entry.  A
    # C/D Volume Bonus still adds an equal amount when bonus_leverage is 2x.
    fixed_trade_notional: float | None = None
    max_base_leverage: float = 1.0
    max_total_leverage: float = 3.0
    bonus_leverage: float = 2.0
    min_notional: float = 25.0
    stop_atr_multiple: float = 2.0
    max_stop_loss_pct: float = 0.05
    take_profit_pct: float = 0.02
    take_profit_fraction: float = 0.50
    overbought_rsi: float = 80.0
    overbought_take_profit_fraction: float = 0.50
    max_holding_hours: int = 120
    hourly_loss_limit: float = 0.03
    cooldown_hours: int = 24

    target_annual_volatility: float = 0.80
    volatility_window: int = 24 * 30
    min_volatility_scale: float = 0.25


@dataclass
class Position:
    qty: float
    base_qty: float
    avg_entry: float
    entry_fees: float
    opened_at: pd.Timestamp
    entry_index: int
    stop_price: float
    mode: Literal["trend", "range"]
    bonus_active: bool = False
    fixed_tp_taken: bool = False
    overbought_tp_taken: bool = False


@dataclass
class PendingAction:
    kind: Literal["enter", "exit", "add_bonus", "reduce_bonus", "partial"]
    reason: str
    mode: Literal["trend", "range"] = "trend"
    atr: float | None = None
    fraction: float | None = None
    stop_hint: float | None = None


def completed_hour_utc() -> pd.Timestamp:
    """Timestamp of the last fully closed UTC hourly candle."""

    return pd.Timestamp.now(tz="UTC").floor("h") - pd.Timedelta(hours=1)


def download_okx_ohlcv(
    output_path: Path,
    years: int,
    symbol: str = "BTC/USDT",
    timeframe: str = "1h",
) -> pd.DataFrame:
    """Download only completed OHLCV candles from OKX via ccxt.

    ccxt is intentionally imported here so a CSV-only run does not require it.
    The loop advances from the last returned timestamp, avoiding duplicated bars.
    """

    try:
        import ccxt  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "ccxt is not installed. Run: pip install ccxt  (or pip install -r requirements.txt)"
        ) from exc

    end = completed_hour_utc()
    start = end - pd.DateOffset(years=years) + pd.Timedelta(hours=1)
    exchange = ccxt.okx({"enableRateLimit": True})
    since_ms = int(start.timestamp() * 1_000)
    end_ms = int((end + pd.Timedelta(hours=1)).timestamp() * 1_000)
    interval_ms = 60 * 60 * 1_000
    rows: list[list[float]] = []
    retry_count = 0

    print(f"Downloading {symbol} {timeframe}: {start} to {end} (UTC)")
    while since_ms < end_ms:
        try:
            batch = exchange.fetch_ohlcv(symbol, timeframe, since=since_ms, limit=300)
            retry_count = 0
        except (ccxt.NetworkError, ccxt.ExchangeError) as exc:
            retry_count += 1
            if retry_count > 3:
                raise RuntimeError(f"OKX download failed after 3 retries: {exc}") from exc
            wait_seconds = retry_count * 2
            print(f"OKX request failed ({exc}); retrying in {wait_seconds}s")
            time.sleep(wait_seconds)
            continue

        if not batch:
            break
        rows.extend(batch)
        next_since = int(batch[-1][0]) + interval_ms
        if next_since <= since_ms:
            raise RuntimeError("OKX returned a non-advancing timestamp; stopped to avoid an infinite loop.")
        since_ms = next_since
        print(f"  downloaded through {pd.to_datetime(batch[-1][0], unit='ms', utc=True)}", end="\r")

    if not rows:
        raise RuntimeError("OKX returned no candles.")
    frame = pd.DataFrame(rows, columns=REQUIRED_COLUMNS)
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
    frame = (
        frame.drop_duplicates("timestamp")
        .sort_values("timestamp")
        .loc[lambda x: (x["timestamp"] >= start) & (x["timestamp"] <= end)]
        .reset_index(drop=True)
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(output_path, index=False)
    print(f"\nSaved {len(frame):,} candles to {output_path}")
    return frame


def load_ohlcv(csv_path: Path) -> pd.DataFrame:
    """Load and validate a standard OHLCV CSV without silently repairing prices."""

    if not csv_path.exists():
        raise FileNotFoundError(f"CSV not found: {csv_path}")
    frame = pd.read_csv(csv_path)
    frame.columns = [str(column).strip().lower() for column in frame.columns]
    aliases = {"time": "timestamp", "date": "timestamp", "datetime": "timestamp", "vol": "volume"}
    frame = frame.rename(columns={key: value for key, value in aliases.items() if key in frame.columns})
    missing = [column for column in REQUIRED_COLUMNS if column not in frame.columns]
    if missing:
        raise ValueError(f"CSV is missing required columns: {', '.join(missing)}")

    frame = frame.loc[:, REQUIRED_COLUMNS].copy()
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True, errors="coerce")
    for column in REQUIRED_COLUMNS[1:]:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna().drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
    if len(frame) < 100:
        raise ValueError("At least 100 clean OHLCV rows are required.")
    if (frame[["open", "high", "low", "close"]] <= 0).any().any() or (frame["volume"] < 0).any():
        raise ValueError("Prices must be positive and volume cannot be negative.")
    if ((frame["high"] < frame[["open", "close", "low"]].max(axis=1)) | (frame["low"] > frame[["open", "close", "high"]].min(axis=1))).any():
        raise ValueError("OHLC validation failed: high/low are inconsistent with open or close.")

    gaps = frame["timestamp"].diff().dropna().gt(pd.Timedelta(hours=1)).sum()
    if gaps:
        print(f"Warning: found {int(gaps)} gap(s) longer than one hour; no synthetic candles were inserted.")
    return frame


def wilder_rsi(close: pd.Series, period: int) -> pd.Series:
    change = close.diff()
    gains = change.clip(lower=0.0)
    losses = -change.clip(upper=0.0)
    average_gain = gains.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    average_loss = losses.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = average_gain / average_loss.replace(0.0, np.nan)
    value = 100.0 - 100.0 / (1.0 + rs)
    value = value.mask((average_loss == 0) & (average_gain > 0), 100.0)
    value = value.mask((average_gain == 0) & (average_loss > 0), 0.0)
    return value.mask((average_gain == 0) & (average_loss == 0), 50.0)


def parabolic_sar(high: pd.Series, low: pd.Series, close: pd.Series, step: float, maximum: float) -> pd.Series:
    """PSAR implemented directly so its behavior is transparent and reproducible."""

    highs, lows, closes = high.to_numpy(dtype=float), low.to_numpy(dtype=float), close.to_numpy(dtype=float)
    result = np.full(len(close), np.nan, dtype=float)
    if len(close) < 2:
        return pd.Series(result, index=close.index, name="psar")

    bull = closes[1] >= closes[0]
    sar = lows[0] if bull else highs[0]
    extreme = highs[0] if bull else lows[0]
    acceleration = step
    result[0] = sar

    for index in range(1, len(close)):
        candidate = sar + acceleration * (extreme - sar)
        if bull:
            candidate = min(candidate, lows[index - 1], lows[index - 2] if index > 1 else lows[index - 1])
            if lows[index] < candidate:
                bull, sar, extreme, acceleration = False, extreme, lows[index], step
            else:
                sar = candidate
                if highs[index] > extreme:
                    extreme, acceleration = highs[index], min(maximum, acceleration + step)
        else:
            candidate = max(candidate, highs[index - 1], highs[index - 2] if index > 1 else highs[index - 1])
            if highs[index] > candidate:
                bull, sar, extreme, acceleration = True, extreme, highs[index], step
            else:
                sar = candidate
                if lows[index] < extreme:
                    extreme, acceleration = lows[index], min(maximum, acceleration + step)
        result[index] = sar
    return pd.Series(result, index=close.index, name="psar")


def add_indicators(frame: pd.DataFrame, config: BacktestConfig) -> pd.DataFrame:
    df = frame.copy()
    close, high, low, volume = df["close"], df["high"], df["low"], df["volume"]

    fast = close.ewm(span=config.macd_fast, adjust=False, min_periods=config.macd_fast).mean()
    slow = close.ewm(span=config.macd_slow, adjust=False, min_periods=config.macd_slow).mean()
    df["macd"] = fast - slow
    df["macd_signal"] = df["macd"].ewm(span=config.macd_signal, adjust=False, min_periods=config.macd_signal).mean()
    df["macd_cross_up"] = (df["macd"] > df["macd_signal"]) & (df["macd"].shift(1) <= df["macd_signal"].shift(1))
    df["macd_cross_down"] = (df["macd"] < df["macd_signal"]) & (df["macd"].shift(1) >= df["macd_signal"].shift(1))
    df["rsi"] = wilder_rsi(close, config.rsi_period)

    df["bb_middle"] = close.rolling(config.bb_period, min_periods=config.bb_period).mean()
    bb_deviation = close.rolling(config.bb_period, min_periods=config.bb_period).std(ddof=0)
    df["bb_upper"] = df["bb_middle"] + config.bb_std * bb_deviation
    df["bb_lower"] = df["bb_middle"] - config.bb_std * bb_deviation

    previous_close = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - previous_close).abs(), (low - previous_close).abs()], axis=1
    ).max(axis=1)
    df["atr"] = true_range.ewm(alpha=1 / config.atr_period, adjust=False, min_periods=config.atr_period).mean()
    df["psar"] = parabolic_sar(high, low, close, config.psar_step, config.psar_maximum)

    typical_price = (high + low + close) / 3.0
    raw_money_flow = typical_price * volume
    positive_flow = raw_money_flow.where(typical_price.diff() > 0, 0.0).rolling(config.mfi_period, min_periods=config.mfi_period).sum()
    negative_flow = raw_money_flow.where(typical_price.diff() < 0, 0.0).rolling(config.mfi_period, min_periods=config.mfi_period).sum()
    money_ratio = positive_flow / negative_flow.replace(0.0, np.nan)
    mfi = 100.0 - 100.0 / (1.0 + money_ratio)
    mfi = mfi.mask((negative_flow == 0) & (positive_flow > 0), 100.0)
    mfi = mfi.mask((positive_flow == 0) & (negative_flow > 0), 0.0)
    df["mfi"] = mfi.mask((positive_flow == 0) & (negative_flow == 0), 50.0)

    df["volume_ma"] = volume.rolling(config.volume_period, min_periods=config.volume_period).mean()
    df["volume_ratio"] = volume / df["volume_ma"].replace(0.0, np.nan)
    df["return_1h"] = close.pct_change()
    df["prior_high"] = high.rolling(config.volume_period, min_periods=config.volume_period).max().shift(1)
    df["price_up_volume_down"] = (df["return_1h"] > 0) & (volume < df["volume_ma"])
    df["volume_shock"] = (df["volume_ratio"] >= config.shock_volume_multiple) & (df["return_1h"] > 0)
    df["high_volume_stall"] = (df["volume_ratio"] >= config.shock_volume_multiple) & (df["return_1h"].abs() <= 0.001)
    df["breakout_with_volume"] = (close > df["bb_upper"]) & (df["volume_ratio"] >= config.breakout_volume_multiple)
    df["high_point_volume"] = (close > df["prior_high"]) & (df["volume_ratio"] >= config.shock_volume_multiple)
    df["falling_high_volume"] = (close < df["prior_high"]) & (df["volume_ratio"] >= config.shock_volume_multiple)

    asset_vol = df["return_1h"].rolling(config.volatility_window, min_periods=config.volatility_window).std(ddof=0) * np.sqrt(HOURS_PER_YEAR)
    df["asset_vol_annual"] = asset_vol
    if config.target_annual_volatility > 0:
        scale = (config.target_annual_volatility / asset_vol).clip(upper=1.0)
        df["volatility_scale"] = scale.clip(lower=config.min_volatility_scale).fillna(1.0)
    else:
        df["volatility_scale"] = 1.0

    regime = np.full(len(df), "risk", dtype=object)
    choppy = df["mfi"].between(config.mfi_choppy_low, config.mfi_choppy_high, inclusive="both")
    bull = (df["mfi"] > config.mfi_bull) & ~df["price_up_volume_down"] & ~df["high_volume_stall"]
    regime[choppy.fillna(False).to_numpy()] = "choppy"
    regime[bull.fillna(False).to_numpy()] = "bull"
    df["regime"] = regime
    return df


def indicators_ready(row: pd.Series) -> bool:
    required = ("macd", "macd_signal", "rsi", "bb_middle", "bb_upper", "bb_lower", "psar", "atr", "mfi", "volume_ratio")
    return not any(pd.isna(row[name]) for name in required)


def bullish_votes(row: pd.Series) -> int:
    return sum(
        (
            row["macd"] > row["macd_signal"],
            50.0 < row["rsi"] < 70.0,
            row["close"] > row["bb_middle"],
            row["close"] > row["psar"],
        )
    )


def entry_for_multifactor(row: pd.Series, config: BacktestConfig) -> bool:
    # MACD's crossover is the timing trigger; the vote is the paper's noise filter.
    return bool(row["macd_cross_up"]) and bullish_votes(row) >= config.vote_threshold


def signal_for_bar(
    strategy: str,
    row: pd.Series,
    position: Position | None,
    index: int,
    cooldown_until: int,
    config: BacktestConfig,
) -> PendingAction | None:
    """Return one close-of-bar decision; it will execute next bar open."""

    if not indicators_ready(row):
        return None

    if position is not None:
        held_hours = index - position.entry_index
        if held_hours >= config.max_holding_hours:
            return PendingAction("exit", "time_stop")

        if strategy == "A_macd":
            exit_now = bool(row["macd_cross_down"])
        elif position.mode == "range":
            exit_now = bool(row["close"] >= row["bb_middle"] or row["rsi"] >= 55.0 or row["close"] < row["psar"])
        else:
            exit_now = bool(row["macd_cross_down"] or row["close"] < row["psar"])
        if strategy == "D_regime" and row["regime"] == "risk":
            exit_now = True
        if exit_now:
            return PendingAction("exit", "indicator_or_regime_exit")

        if position.bonus_active and bool(row["high_volume_stall"]):
            stop_hint = max(position.stop_price, float(row["close"] - row["atr"]))
            return PendingAction("reduce_bonus", "volume_stall_tighten_stop", stop_hint=stop_hint)
        if not position.overbought_tp_taken and row["rsi"] >= config.overbought_rsi and row["high"] >= row["bb_upper"]:
            return PendingAction("partial", "rsi_overbought_bb_upper", fraction=config.overbought_take_profit_fraction)
        if strategy in {"C_volume", "D_regime"} and not position.bonus_active and bool(row["volume_shock"]):
            return PendingAction("add_bonus", "volume_shock", atr=float(row["atr"]))
        return None

    if index < cooldown_until:
        return None

    if strategy == "A_macd":
        return PendingAction("enter", "macd_golden_cross", atr=float(row["atr"])) if bool(row["macd_cross_up"]) else None

    multifactor_entry = entry_for_multifactor(row, config)
    if strategy == "B_multifactor":
        return PendingAction("enter", "multifactor_vote", atr=float(row["atr"])) if multifactor_entry else None
    if strategy == "C_volume":
        if multifactor_entry and bool(row["breakout_with_volume"]):
            return PendingAction("enter", "multifactor_volume_breakout", atr=float(row["atr"]))
        return None

    # Strategy D: trend following in bull regime; BB/RSI mean reversion in choppy regime.
    if row["regime"] == "bull" and multifactor_entry and bool(row["breakout_with_volume"]):
        return PendingAction("enter", "bull_regime_breakout", mode="trend", atr=float(row["atr"]))
    if row["regime"] == "choppy" and row["close"] <= row["bb_lower"] and row["rsi"] <= 30.0:
        return PendingAction("enter", "choppy_regime_mean_reversion", mode="range", atr=float(row["atr"]))
    return None


def buy_fill(open_price: float, config: BacktestConfig) -> float:
    return open_price * (1.0 + config.slippage_rate)


def sell_fill(raw_price: float, config: BacktestConfig) -> float:
    return raw_price * (1.0 - config.slippage_rate)


def current_equity(cash: float, position: Position | None, mark_price: float) -> float:
    return cash if position is None else cash + position.qty * (mark_price - position.avg_entry)


def close_quantity(
    position: Position,
    quantity: float,
    raw_price: float,
    timestamp: pd.Timestamp,
    reason: str,
    cash: float,
    records: list[dict[str, Any]],
    config: BacktestConfig,
    preserve_base: bool = False,
) -> tuple[Position | None, float]:
    """Close a whole or partial long position and append a realized-PnL record."""

    quantity = min(max(quantity, 0.0), position.qty)
    if quantity <= 1e-12:
        return position, cash
    fill = sell_fill(raw_price, config)
    exit_fee = quantity * fill * config.fee_rate
    entry_fee_allocation = position.entry_fees * (quantity / position.qty)
    gross_pnl = quantity * (fill - position.avg_entry)
    net_pnl = gross_pnl - exit_fee - entry_fee_allocation
    cash += gross_pnl - exit_fee  # Entry fees were deducted when the position was opened/added.

    bonus_qty = max(position.qty - position.base_qty, 0.0)
    if preserve_base:
        base_reduction = max(quantity - bonus_qty, 0.0)
    else:
        base_reduction = min(quantity, position.base_qty)
    position.base_qty = max(position.base_qty - base_reduction, 0.0)
    position.qty -= quantity
    position.entry_fees = max(position.entry_fees - entry_fee_allocation, 0.0)
    position.bonus_active = position.qty > position.base_qty + 1e-12

    records.append(
        {
            "entry_time": position.opened_at,
            "exit_time": timestamp,
            "entry_price": position.avg_entry,
            "exit_price": fill,
            "quantity": quantity,
            "notional_at_entry": quantity * position.avg_entry,
            "gross_pnl": gross_pnl,
            "entry_fee": entry_fee_allocation,
            "exit_fee": exit_fee,
            "net_pnl": net_pnl,
            "exit_reason": reason,
            "holding_hours": (timestamp - position.opened_at).total_seconds() / 3600.0,
            "mode": position.mode,
        }
    )
    if position.qty <= 1e-10:
        return None, cash
    return position, cash


def open_position(
    raw_open: float,
    timestamp: pd.Timestamp,
    index: int,
    action: PendingAction,
    equity: float,
    volatility_scale: float,
    config: BacktestConfig,
) -> tuple[Position | None, float]:
    """Risk-size a new long; cash only changes by entry costs until it is closed."""

    if action.atr is None or not np.isfinite(action.atr) or action.atr <= 0:
        return None, 0.0
    fill = buy_fill(raw_open, config)
    stop_distance = max(action.atr * config.stop_atr_multiple, fill * 0.0001)
    if config.fixed_trade_notional is None:
        risk_budget = equity * config.risk_per_trade * volatility_scale
        notional = risk_budget * fill / stop_distance
    else:
        notional = config.fixed_trade_notional
    notional = min(notional, equity * config.max_base_leverage)
    # A caller who explicitly requests a fixed notional (for example $10 in a
    # classroom backtest) has intentionally overridden the generic $25 guard.
    if config.fixed_trade_notional is None and notional < config.min_notional:
        return None, 0.0
    quantity = notional / fill
    entry_fee = notional * config.fee_rate
    atr_stop = fill - stop_distance
    fixed_stop = fill * (1.0 - config.max_stop_loss_pct)
    # The stricter (higher) of 2*ATR and the 5% maximum-loss boundary wins.
    stop_price = max(atr_stop, fixed_stop)
    return (
        Position(
            qty=quantity,
            base_qty=quantity,
            avg_entry=fill,
            entry_fees=entry_fee,
            opened_at=timestamp,
            entry_index=index,
            stop_price=stop_price,
            mode=action.mode,
        ),
        entry_fee,
    )


def add_volume_bonus(
    position: Position,
    raw_open: float,
    equity: float,
    cash: float,
    config: BacktestConfig,
) -> tuple[Position, float]:
    """Scale a valid C/D position toward the configured low-leverage Bonus limit."""

    fill = buy_fill(raw_open, config)
    desired_quantity = min(
        position.base_qty * config.bonus_leverage,
        equity * config.max_total_leverage / fill,
    )
    add_qty = max(desired_quantity - position.qty, 0.0)
    if add_qty <= 1e-12:
        return position, cash
    entry_fee = add_qty * fill * config.fee_rate
    position.avg_entry = (position.avg_entry * position.qty + fill * add_qty) / (position.qty + add_qty)
    position.qty += add_qty
    position.entry_fees += entry_fee
    position.bonus_active = True
    cash -= entry_fee
    return position, cash


def run_backtest(
    data: pd.DataFrame,
    strategy: str,
    config: BacktestConfig,
    start_index: int = 0,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Run one strategy from ``start_index`` through the end of already-ready data."""

    warmup = max(config.macd_slow + config.macd_signal, config.volatility_window, config.volume_period, config.mfi_period)
    start_index = max(start_index, warmup)
    if start_index >= len(data) - 2:
        raise ValueError("The selected test period is too short after indicator warm-up.")

    cash = config.initial_cash
    position: Position | None = None
    pending: PendingAction | None = None
    cooldown_until = -1
    records: list[dict[str, Any]] = []
    equity_rows: list[dict[str, Any]] = []
    previous_equity = cash

    for index in range(start_index, len(data)):
        row = data.iloc[index]
        timestamp = row["timestamp"]

        # Execute the previous candle's close decision at this candle's open.
        if pending is not None:
            equity_at_open = current_equity(cash, position, float(row["open"]))
            if pending.kind == "enter" and position is None:
                position, entry_fee = open_position(
                    float(row["open"]), timestamp, index, pending, equity_at_open,
                    float(row["volatility_scale"]), config,
                )
                cash -= entry_fee
            elif pending.kind == "exit" and position is not None:
                position, cash = close_quantity(
                    position, position.qty, float(row["open"]), timestamp, pending.reason,
                    cash, records, config,
                )
            elif pending.kind == "add_bonus" and position is not None:
                position, cash = add_volume_bonus(position, float(row["open"]), equity_at_open, cash, config)
            elif pending.kind == "reduce_bonus" and position is not None:
                bonus_quantity = max(position.qty - position.base_qty, 0.0)
                position, cash = close_quantity(
                    position, bonus_quantity, float(row["open"]), timestamp, pending.reason,
                    cash, records, config, preserve_base=True,
                )
                if position is not None and pending.stop_hint is not None:
                    position.stop_price = max(position.stop_price, pending.stop_hint)
            elif pending.kind == "partial" and position is not None and pending.fraction is not None:
                position, cash = close_quantity(
                    position, position.qty * pending.fraction, float(row["open"]), timestamp,
                    pending.reason, cash, records, config, preserve_base=True,
                )
                if position is not None:
                    position.overbought_tp_taken = True
            pending = None

        # A protective stop is active throughout the bar.  If both a stop and a
        # target can be touched in one unknown-order bar, take the stop first.
        if position is not None and float(row["low"]) <= position.stop_price:
            stop_raw_price = min(float(row["open"]), position.stop_price)
            position, cash = close_quantity(
                position, position.qty, stop_raw_price, timestamp, "hard_stop", cash, records, config,
            )
        elif position is not None and not position.fixed_tp_taken:
            target = position.avg_entry * (1.0 + config.take_profit_pct)
            if float(row["high"]) >= target:
                target_raw_price = max(float(row["open"]), target)
                position, cash = close_quantity(
                    position, position.qty * config.take_profit_fraction, target_raw_price, timestamp,
                    "fixed_take_profit", cash, records, config, preserve_base=True,
                )
                if position is not None:
                    position.fixed_tp_taken = True

        equity_at_close = current_equity(cash, position, float(row["close"]))
        hourly_return = equity_at_close / previous_equity - 1.0 if previous_equity > 0 else 0.0
        if position is not None and hourly_return <= -config.hourly_loss_limit:
            pending = PendingAction("exit", "hourly_loss_guard")
            cooldown_until = index + config.cooldown_hours

        equity_rows.append(
            {
                "timestamp": timestamp,
                "equity": equity_at_close,
                "cash": cash,
                "close": float(row["close"]),
                "position_qty": 0.0 if position is None else position.qty,
                "position_notional": 0.0 if position is None else position.qty * float(row["close"]),
                "regime": row["regime"],
                "strategy": strategy,
            }
        )
        previous_equity = equity_at_close

        if index == len(data) - 1:
            if position is not None:
                position, cash = close_quantity(
                    position, position.qty, float(row["close"]), timestamp, "end_of_data", cash, records, config,
                )
                equity_rows[-1]["equity"] = cash
                equity_rows[-1]["cash"] = cash
                equity_rows[-1]["position_qty"] = 0.0
                equity_rows[-1]["position_notional"] = 0.0
            break

        # If the hourly safety guard was set above, do not replace it with a
        # discretionary signal from the same close.
        if pending is None:
            pending = signal_for_bar(strategy, row, position, index, cooldown_until, config)

    return pd.DataFrame(records), pd.DataFrame(equity_rows)


def metrics(trades: pd.DataFrame, equity: pd.DataFrame, initial_cash: float) -> dict[str, float | int]:
    values = equity["equity"].astype(float)
    returns = values.pct_change().dropna()
    final_equity = float(values.iloc[-1])
    years = max(len(returns) / HOURS_PER_YEAR, 1 / HOURS_PER_YEAR)
    running_peak = values.cummax()
    drawdown = values / running_peak - 1.0
    max_drawdown = float(drawdown.min())

    if len(returns) > 1 and returns.std(ddof=0) > 0:
        sharpe = float(np.sqrt(HOURS_PER_YEAR) * returns.mean() / returns.std(ddof=0))
    else:
        sharpe = np.nan
    downside = returns[returns < 0]
    sortino = float(np.sqrt(HOURS_PER_YEAR) * returns.mean() / downside.std(ddof=0)) if len(downside) > 1 and downside.std(ddof=0) > 0 else np.nan
    var_95 = float(max(0.0, -returns.quantile(0.05))) if not returns.empty else np.nan
    cvar_95 = float(max(0.0, -returns[returns <= returns.quantile(0.05)].mean())) if not returns.empty else np.nan

    pnl = trades["net_pnl"] if not trades.empty else pd.Series(dtype=float)
    wins, losses = pnl[pnl > 0], pnl[pnl < 0]
    profit_factor = float(wins.sum() / abs(losses.sum())) if not losses.empty else np.nan
    payoff_ratio = float(wins.mean() / abs(losses.mean())) if not wins.empty and not losses.empty else np.nan
    return {
        "initial_equity": initial_cash,
        "final_equity": final_equity,
        "total_return_pct": (final_equity / initial_cash - 1.0) * 100.0,
        "annualized_return_pct": ((final_equity / initial_cash) ** (1.0 / years) - 1.0) * 100.0,
        "closed_legs": int(len(trades)),
        "win_rate_pct": float((pnl > 0).mean() * 100.0) if not pnl.empty else 0.0,
        "profit_factor": profit_factor,
        "payoff_ratio": payoff_ratio,
        "max_drawdown_pct": max_drawdown * 100.0,
        "sharpe_hourly_annualized": sharpe,
        "sortino_hourly_annualized": sortino,
        "historical_var_95_1h_pct": var_95 * 100.0,
        "historical_cvar_95_1h_pct": cvar_95 * 100.0,
        "time_in_market_pct": float((equity["position_notional"] > 0).mean() * 100.0),
    }


def make_json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): make_json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [make_json_safe(item) for item in value]
    if isinstance(value, (np.floating, float)):
        return None if not np.isfinite(value) else float(value)
    if isinstance(value, (np.integer, int)):
        return int(value)
    if isinstance(value, (pd.Timestamp,)):
        return value.isoformat()
    return value


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BTC 1h multi-factor/regime backtest")
    parser.add_argument("--csv", type=Path, default=Path("BTC_USDT_OKX_1h_6y.csv"), help="Input CSV, or fetch destination with --fetch")
    parser.add_argument("--fetch", action="store_true", help="Download completed BTC/USDT 1h candles from OKX via ccxt first")
    parser.add_argument("--years", type=int, default=6, help="Years of completed OHLCV to fetch (default: 6)")
    parser.add_argument("--symbol", default="BTC/USDT", help="ccxt market symbol (default: BTC/USDT)")
    parser.add_argument("--output-dir", type=Path, default=Path("btc_research_outputs"), help="Directory for reports and CSV outputs")
    parser.add_argument("--strategy", choices=("all", *STRATEGIES), default="all", help="Run one strategy or all four")
    parser.add_argument("--oos-ratio", type=float, default=0.30, help="Trailing out-of-sample share (default: 0.30)")
    parser.add_argument("--initial-cash", type=float, default=10_000.0, help="Initial equity in USD (default: 10000)")
    parser.add_argument("--trade-notional", type=float, default=None, help="Fixed USD notional for each new base entry; default uses ATR/risk sizing")
    parser.add_argument("--vote-threshold", type=int, default=2, choices=(2, 3, 4), help="Required bullish votes out of four")
    parser.add_argument("--fee-bps", type=float, default=10.0, help="One-way fee in basis points (default: 10)")
    parser.add_argument("--slippage-bps", type=float, default=2.0, help="One-way slippage in basis points (default: 2)")
    parser.add_argument("--bonus-leverage", type=float, default=2.0, help="Total leverage after a Volume Bonus (default: 2)")
    parser.add_argument("--hourly-loss-limit", type=float, default=0.03, help="Hourly account-loss guard, as decimal (default: 0.03)")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not 0 < args.oos_ratio < 1:
        raise ValueError("--oos-ratio must be between 0 and 1.")
    if args.initial_cash <= 0:
        raise ValueError("--initial-cash must be positive.")
    if args.trade_notional is not None and args.trade_notional <= 0:
        raise ValueError("--trade-notional must be positive when supplied.")
    if args.bonus_leverage < 1 or args.bonus_leverage > 3:
        raise ValueError("--bonus-leverage must be within the paper's 1x--3x low-leverage range.")
    if not 0 < args.hourly_loss_limit < 1:
        raise ValueError("--hourly-loss-limit must be a decimal between 0 and 1.")

    config = BacktestConfig(
        initial_cash=args.initial_cash,
        fee_rate=args.fee_bps / 10_000.0,
        slippage_rate=args.slippage_bps / 10_000.0,
        fixed_trade_notional=args.trade_notional,
        vote_threshold=args.vote_threshold,
        bonus_leverage=args.bonus_leverage,
        hourly_loss_limit=args.hourly_loss_limit,
    )
    raw = download_okx_ohlcv(args.csv, args.years, args.symbol) if args.fetch else load_ohlcv(args.csv)
    raw = load_ohlcv(args.csv) if args.fetch else raw  # Apply the same validation to fresh data.
    data = add_indicators(raw, config)
    selected = STRATEGIES if args.strategy == "all" else (args.strategy,)
    oos_start_index = int(len(data) * (1.0 - args.oos_ratio))
    output_dir = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    summary_rows: list[dict[str, Any]] = []
    run_details: dict[str, Any] = {}
    for strategy in selected:
        full_trades, full_equity = run_backtest(data, strategy, config)
        oos_trades, oos_equity = run_backtest(data, strategy, config, start_index=oos_start_index)
        full_stats = metrics(full_trades, full_equity, config.initial_cash)
        oos_stats = metrics(oos_trades, oos_equity, config.initial_cash)
        summary_rows.extend(
            [{"strategy": strategy, "sample": "full", **full_stats}, {"strategy": strategy, "sample": "oos", **oos_stats}]
        )

        full_trades.to_csv(output_dir / f"trades_{strategy}.csv", index=False)
        full_equity.to_csv(output_dir / f"equity_{strategy}.csv", index=False)
        oos_trades.to_csv(output_dir / f"trades_{strategy}_oos.csv", index=False)
        oos_equity.to_csv(output_dir / f"equity_{strategy}_oos.csv", index=False)
        run_details[strategy] = {"full": full_stats, "oos": oos_stats}

    summary = pd.DataFrame(summary_rows)
    summary.to_csv(output_dir / "summary.csv", index=False)
    metadata = {
        "data_file": str(args.csv.resolve()),
        "data_start": raw["timestamp"].iloc[0],
        "data_end": raw["timestamp"].iloc[-1],
        "bars": len(raw),
        "out_of_sample_start": data["timestamp"].iloc[oos_start_index],
        "config": asdict(config),
        "important_assumptions": [
            "Long-only: the source specifies concrete long rules but no complete short-entry/exit rules.",
            "Signals use a completed candle close and execute next candle open; fixed stops use conservative OHLC fills.",
            "Volume uses MA20, MFI uses 14 bars, and regime thresholds are MFI >55 / 45-55 / risk.",
            "The stricter of 2*ATR and a 5% fixed stop is used; 2% and RSI/BB profit events each take configurable partial profit.",
            "Funding, liquidation, borrowing costs, and exchange-specific margin rules are not modeled.",
        ],
        "results": run_details,
    }
    (output_dir / "run_metadata.json").write_text(
        json.dumps(make_json_safe(metadata), ensure_ascii=False, indent=2), encoding="utf-8"
    )

    display = summary.loc[:, ["strategy", "sample", "total_return_pct", "sharpe_hourly_annualized", "max_drawdown_pct", "closed_legs", "profit_factor"]]
    print("\nBacktest summary")
    print(display.to_string(index=False, float_format=lambda value: f"{value:,.4f}"))
    print(f"\nOutputs written to: {output_dir.resolve()}")


if __name__ == "__main__":
    main()
