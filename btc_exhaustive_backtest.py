"""Exhaustive BTC 1-hour entry-study backtest.

This revision implements the user's clarified experiment design:

* A: four independent entries (MACD, RSI, Bollinger Bands, PSAR);
* B: every exact 2-, 3-, and 4-indicator conjunction;
* C: every A/B entry with the same volume-confirmation filter; and
* D: every C entry filtered by bull/bear/choppy regimes. All three permit
  both directions; only risk blocks new D entries.

There are 45 variants: 4 A + 11 B + 15 C + 15 D, with symmetric long/short entries.
CCI is a shared directional entry filter, not a fifth strategy component.
SAR remains an independent A entry and a component of B/C/D combinations;
it is not a shared confirmation filter by default.
Bull-market shorts and bear-market longs additionally require the configured
countertrend volume multiple and direction confirmation. Risk-background shorts
additionally require the configured risk-short volume multiple
and a falling close; risk-background longs are unchanged. The prior bar determines market context, the current
bar confirms the signal, and the next open executes it, without look-ahead.
Every eligible completed candle can open a separate lot at the next open,
even when the same strategy already has positions. Each lot closes only at its
own -5%/+5% bracket. There are no indicator, time, regime or account-risk exits.
Open positions at the end remain open and are valued at the final close.
By default each new lot uses 3% of the available cash immediately before its
order, with the entry fee charged additionally; fixed-notional mode remains
available as an explicit alternative.

Signals are known only after a completed hourly candle and execute at the next
candle open.  All variants share the same exit, cost, position-size, and risk
rules so the comparison isolates entry logic.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
from itertools import combinations
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Literal

import numpy as np
import pandas as pd

from backtest_diagnostics import (
    BASELINE_COMPARISON_COLUMNS,
    build_baseline_comparison,
    build_direction_diagnostics,
)

from btc_research_backtest import (
    HOURS_PER_YEAR,
    BacktestConfig as IndicatorConfig,
    add_indicators,
    download_okx_ohlcv,
    load_ohlcv,
)


INDICATORS = ("MACD", "RSI", "BB", "SAR")
# D 允許雙向交易的背景市況。所有組合的逆勢單另外套用加嚴濾網。
LONG_ENTRY_REGIMES = ("bull", "bear", "choppy")
Side = Literal["long", "short"]
Mode = Literal["trend", "range"]


@dataclass(frozen=True)
class StrategySpec:
    strategy_id: str
    layer: Literal["A", "B", "C", "D"]
    components: tuple[str, ...]
    volume_filter: bool
    regime_filter: bool


@dataclass
class Config:
    """回測設定。

    想調整策略時，直接修改各欄位等號右邊的數字即可；不用改進場或
    出場邏輯。執行時也可用同名的命令列選項做單次覆寫，例如
    ``--rsi-entry-oversold 25``。每次實際採用的設定都會寫入
    ``run_metadata.json``。
    """

    # ===== 資金、交易成本與部位 =====
    initial_cash: float = 10_000.0
    fee_rate: float = 0.001
    slippage_rate: float = 0.0002
    # 每次依下單當下可用現金計算；持倉本金及浮盈不算可用現金。
    # None 啟用比例模式；設定金額則保留舊固定額模式。進場費另扣。
    fixed_trade_notional: float | None = None
    trade_cash_fraction: float = 0.03
    indicator_history_years: int = 3
    trading_years: int = 3
    shorts_enabled: bool = True  # 全部 45 組加入原指標的對稱空單條件。

    # ===== 可直接修改的技術指標週期與進場門檻 =====
    # MACD：gap 以價格的 bps 表示；0 代表只要 MACD 高於訊號線即可做多。
    macd_fast: int = 12
    macd_slow: int = 24
    macd_signal: int = 8
    macd_signal_gap_bps: float = 0.0

    # RSI：做多為 RSI <= oversold，做空為 RSI >= overbought。
    rsi_period: int = 13
    rsi_entry_oversold: float = 40.0
    rsi_entry_overbought: float = 55.0

    # 布林通道：buffer 正值要求價格在通道外多走幾個 bps；0 代表碰觸通道。
    bb_period: int = 20
    bb_std: float = 1.2
    bb_entry_buffer_bps: float = 0.0

    # SAR 保留單獨與組合進場；預設不再作為所有策略的共用濾網。
    psar_step: float = 0.02
    psar_maximum: float = 0.20
    psar_entry_gap_bps: float = 0.0

    # CCI 僅作共用進場濾網，不加入四項指標的組合清單。
    # 採 HLC3、當期視窗平均絕對偏差及 0.015 常數；不要求穿越門檻。
    cci_period: int = 20
    cci_long_max: float = -60.0  # 多單 CCI <= 此值。
    cci_short_min: float = 60.0  # 空單 CCI >= 此值。

    # 成交量與市場狀態（D）。1.0 倍代表成交量至少等於均量。
    volume_period: int = 20
    entry_volume_multiple: float = 1.5
    # 前根背景為熊市做多／牛市做空時，額外要求本根放量與方向確認。
    countertrend_volume_multiple: float = 2.0
    countertrend_direction_confirmation: bool = True
    # risk 是未歸入牛／熊／盤整的背景，並非自動判定熊市。
    # risk 空單保留既有加嚴規則，不改多單及其他背景的原有條件。
    risk_short_filter_enabled: bool = True
    risk_short_volume_multiple: float = 2.0
    mfi_period: int = 14
    mfi_bull: float = 55.0
    mfi_bear: float = 45.0
    regime_volume_multiple: float = 1.0
    regime_up_return_bps: float = 0.0
    regime_down_return_bps: float = 0.0
    flat_return_threshold_bps: float = 10.0

    # ===== 每筆獨立倉位唯一的出場：固定百分比停損／停利 =====
    atr_period: int = 14
    # ATR 只保留指標計算，不參與停損。以各筆實際進場價為基準。
    max_stop_loss_pct: float = 0.05
    take_profit_pct: float = 0.05

    # ===== 共用進場品質濾網；不改變任何出場規則 =====
    entry_trend_ema_period: int = 0  # 0 停用；多單收盤 > EMA，空單收盤 < EMA。
    entry_cci_filter_enabled: bool = True  # CCI 共用濾網；不決定出場。
    entry_sar_confirmation: bool = False  # 舊版可選濾網；預設 SAR 只在原組合內。
    entry_rebound_confirmation: bool = False  # 多單收盤 > 前收；空單收盤 < 前收。


# ``main`` 從這個可編輯預設組合出設定；CLI 只會覆寫使用者明確傳入的值。
DEFAULT_CONFIG = Config()


@dataclass
class Position:
    position_id: int
    side: Side
    qty: float
    avg_entry: float
    entry_fees: float
    opened_at: pd.Timestamp
    entry_index: int
    stop_price: float
    mode: Mode
    entry_regime: str = "unknown"
    is_countertrend: bool = False


@dataclass
class PendingAction:
    kind: Literal["enter", "exit", "partial"]
    reason: str
    side: Side | None = None
    mode: Mode = "trend"
    atr: float | None = None
    fraction: float | None = None
    entry_regime: str = "unknown"
    is_countertrend: bool = False


def build_strategy_specs() -> list[StrategySpec]:
    """Build all exact entry variants, not threshold/vote approximations."""

    base: list[tuple[Literal["A", "B"], tuple[str, ...]]] = []
    base.extend(("A", (indicator,)) for indicator in INDICATORS)
    for count in (2, 3, 4):
        base.extend(("B", subset) for subset in combinations(INDICATORS, count))

    specs: list[StrategySpec] = []
    for layer, components in base:
        specs.append(StrategySpec(f"{layer}_{'_'.join(components)}", layer, components, False, False))
    for _, components in base:
        slug = "_".join(components)
        specs.append(StrategySpec(f"C_{slug}_VOL", "C", components, True, False))
    # Strategy D is Strategy C plus the regime filter, matching the paper's
    # hierarchy while applying it to every single-indicator and combo variant.
    for _, components in base:
        slug = "_".join(components)
        specs.append(StrategySpec(f"D_{slug}_VOL_REGIME", "D", components, True, True))
    return specs


def calculate_cci(data: pd.DataFrame, period: int) -> pd.Series:
    """Causal CCI using each window's own mean absolute deviation.

    A second rolling average of ``abs(typical_price - rolling_mean)`` would
    use different historical means and is not the CCI denominator. Incomplete,
    nonfinite and zero-deviation windows deliberately return NaN, so an enabled
    filter cannot admit an entry on an unavailable indicator value.
    """
    if isinstance(period, bool) or not isinstance(period, int) or period < 2:
        raise ValueError("cci_period 必須是至少 2 的整數。")
    missing = sorted({"high", "low", "close"}.difference(data.columns))
    if missing:
        raise ValueError("CCI 計算缺少價格欄位：" + ", ".join(missing))
    typical_price = (data["high"] + data["low"] + data["close"]) / 3.0
    typical_price = typical_price.where(np.isfinite(typical_price))
    window = typical_price.rolling(period, min_periods=period)
    mean = window.mean()
    mean_deviation = window.apply(
        lambda values: np.mean(np.abs(values - np.mean(values))), raw=True,
    )
    # A constant window can acquire an epsilon-sized deviation from floating
    # summation; it is still a genuine zero-deviation (unavailable) CCI window.
    valid_deviation = (mean_deviation > 0) & (window.max() > window.min())
    cci = (typical_price - mean) / (0.015 * mean_deviation.where(valid_deviation))
    return cci.where(np.isfinite(cci)).rename("cci")


def prepare_data(raw: pd.DataFrame, config: Config) -> pd.DataFrame:
    """Calculate indicators and deterministic, point-in-time entry states."""

    indicator_config = IndicatorConfig(
        macd_fast=config.macd_fast,
        macd_slow=config.macd_slow,
        macd_signal=config.macd_signal,
        rsi_period=config.rsi_period,
        bb_period=config.bb_period,
        bb_std=config.bb_std,
        psar_step=config.psar_step,
        psar_maximum=config.psar_maximum,
        mfi_period=config.mfi_period,
        atr_period=config.atr_period,
        volume_period=config.volume_period,
        target_annual_volatility=0.0,
        volatility_window=2,
        min_volatility_scale=1.0,
    )
    df = add_indicators(raw, indicator_config)
    df["cci"] = calculate_cci(df, config.cci_period)

    # Symmetric indicator states. The engine checks the entire conjunction
    # on EVERY completed candle, even when this strategy already has positions.
    macd_gap = (df["macd"] - df["macd_signal"]) / df["close"]
    macd_gap_threshold = config.macd_signal_gap_bps / 10_000.0
    df["MACD_long"] = macd_gap > macd_gap_threshold
    df["MACD_short"] = macd_gap < -macd_gap_threshold
    df["RSI_long"] = df["rsi"] <= config.rsi_entry_oversold
    df["RSI_short"] = df["rsi"] >= config.rsi_entry_overbought
    bb_buffer = config.bb_entry_buffer_bps / 10_000.0
    df["BB_long"] = df["close"] <= df["bb_lower"] * (1.0 - bb_buffer)
    df["BB_short"] = df["close"] >= df["bb_upper"] * (1.0 + bb_buffer)
    psar_entry_gap = config.psar_entry_gap_bps / 10_000.0
    df["SAR_long"] = df["close"] > df["psar"] * (1.0 + psar_entry_gap)
    df["SAR_short"] = df["close"] < df["psar"] * (1.0 - psar_entry_gap)
    df["volume_entry_ok"] = df["volume_ratio"] >= config.entry_volume_multiple

    volume_rising = df["volume"] >= df["volume_ma"] * config.regime_volume_multiple
    price_up = df["return_1h"] > config.regime_up_return_bps / 10_000.0
    price_down = df["return_1h"] < -config.regime_down_return_bps / 10_000.0
    flat = df["return_1h"].abs() <= config.flat_return_threshold_bps / 10_000.0
    bull = (df["mfi"] > config.mfi_bull) & volume_rising & (price_up | flat)
    bear = (df["mfi"] < config.mfi_bear) & volume_rising & price_down
    choppy = df["mfi"].between(config.mfi_bear, config.mfi_bull, inclusive="both")
    regime = np.full(len(df), "risk", dtype=object)
    regime[choppy.fillna(False).to_numpy()] = "choppy"
    regime[bear.fillna(False).to_numpy()] = "bear"
    regime[bull.fillna(False).to_numpy()] = "bull"
    df["regime"] = regime
    return apply_entry_filters(df, config)


def apply_entry_filters(data: pd.DataFrame, config: Config) -> pd.DataFrame:
    """Symmetric causal quality gates and prior-candle regime backgrounds.

    A signal on candle t uses regime[t-1] and executes at open[t+1]. This
    permits a bearish background followed by a bullish reversal candle without
    requiring contradictory down/up conditions on the same candle.
    """
    required = {"close", "volume", "volume_ma", "regime"}
    if config.entry_cci_filter_enabled:
        required.add("cci")
    if config.entry_sar_confirmation:
        required.add("psar")
    missing = sorted(required.difference(data.columns))
    if missing:
        raise ValueError("進場濾網缺少必要指標欄位：" + ", ".join(missing) + "；請先執行 prepare_data。")
    df = data.copy()
    long_quality = pd.Series(True, index=df.index, dtype=bool)
    short_quality = pd.Series(True, index=df.index, dtype=bool)
    if config.entry_cci_filter_enabled:
        finite_cci = np.isfinite(df["cci"])
        long_quality &= finite_cci & (df["cci"] <= config.cci_long_max)
        short_quality &= finite_cci & (df["cci"] >= config.cci_short_min)
    if config.entry_trend_ema_period > 0:
        df["entry_trend_ema"] = df["close"].ewm(
            span=config.entry_trend_ema_period,
            adjust=False,
            min_periods=config.entry_trend_ema_period,
        ).mean()
        long_quality &= df["close"] > df["entry_trend_ema"]
        short_quality &= df["close"] < df["entry_trend_ema"]
    if config.entry_sar_confirmation:
        long_quality &= df["close"] > df["psar"]
        short_quality &= df["close"] < df["psar"]
    previous_close = df["close"].shift(1)
    if config.entry_rebound_confirmation:
        long_quality &= df["close"] > previous_close
        short_quality &= df["close"] < previous_close
    df["entry_quality_ok"] = long_quality.fillna(False).astype(bool)
    df["entry_quality_short_ok"] = short_quality.fillna(False).astype(bool)
    df["entry_regime"] = df["regime"].shift(1).fillna("risk")
    countertrend_volume = (df["volume_ma"] > 0) & (
        df["volume"] >= df["volume_ma"] * config.countertrend_volume_multiple
    )
    countertrend_long = countertrend_volume.copy()
    countertrend_short = countertrend_volume.copy()
    if config.countertrend_direction_confirmation:
        countertrend_long &= df["close"] > previous_close
        countertrend_short &= df["close"] < previous_close
    # These columns contain no regime test: build_entry_arrays applies them
    # only to bear-background longs and bull-background shorts respectively.
    df["countertrend_long_ok"] = countertrend_long.fillna(False).astype(bool)
    df["countertrend_short_ok"] = countertrend_short.fillna(False).astype(bool)
    # This direction check is independent of the countertrend switch.
    df["risk_short_ok"] = (
        (df["volume_ma"] > 0)
        & (df["volume"] >= df["volume_ma"] * config.risk_short_volume_multiple)
        & (df["close"] < previous_close)
    ).fillna(False).astype(bool)
    return df


def validate_config(config: Config) -> None:
    """Fail early with an actionable message when a tunable value is invalid."""

    for name, value in asdict(config).items():
        if value is not None and isinstance(value, (int, float)) and not math.isfinite(value):
            raise ValueError(f"{name} 必須是有限數值，不能是 NaN 或無限大。")
    if isinstance(config.entry_trend_ema_period, bool) or not isinstance(config.entry_trend_ema_period, int) or config.entry_trend_ema_period < 0:
        raise ValueError("entry_trend_ema_period 必須是非負整數；0 代表停用。")
    for name in ("entry_cci_filter_enabled", "entry_sar_confirmation", "entry_rebound_confirmation", "shorts_enabled",
                 "countertrend_direction_confirmation", "risk_short_filter_enabled"):
        if not isinstance(getattr(config, name), bool):
            raise ValueError(f"{name} 必須是 True 或 False。")
    if isinstance(config.cci_period, bool) or not isinstance(config.cci_period, int) or config.cci_period < 2:
        raise ValueError("cci_period 必須是至少 2 的整數。")
    positive_periods = {
        "macd_fast": config.macd_fast,
        "macd_slow": config.macd_slow,
        "macd_signal": config.macd_signal,
        "rsi_period": config.rsi_period,
        "bb_period": config.bb_period,
        "mfi_period": config.mfi_period,
        "atr_period": config.atr_period,
        "volume_period": config.volume_period,
        "indicator_history_years": config.indicator_history_years,
        "trading_years": config.trading_years,
    }
    for name, value in positive_periods.items():
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{name} 必須是正整數。")
    if config.macd_fast >= config.macd_slow:
        raise ValueError("MACD 必須符合 macd_fast < macd_slow。")
    if config.bb_std <= 0:
        raise ValueError("bb_std 必須大於 0。")
    if not 0 < config.psar_step <= config.psar_maximum <= 1:
        raise ValueError("PSAR 必須符合 0 < psar_step <= psar_maximum <= 1。")
    if not 0 <= config.rsi_entry_oversold < config.rsi_entry_overbought <= 100:
        raise ValueError("RSI 進場門檻必須符合 0 <= oversold < overbought <= 100。")
    for name in ("cci_long_max", "cci_short_min"):
        value = getattr(config, name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{name} 必須是有限數值，不可為布林值。")
    if config.cci_long_max >= config.cci_short_min:
        raise ValueError("CCI 進場門檻必須符合 cci_long_max < cci_short_min。")
    if not 0 <= config.mfi_bear < config.mfi_bull <= 100:
        raise ValueError("MFI 市場狀態門檻必須符合 0 <= mfi_bear < mfi_bull <= 100。")
    nonnegative_values = {
        "macd_signal_gap_bps": config.macd_signal_gap_bps,
        "bb_entry_buffer_bps": config.bb_entry_buffer_bps,
        "psar_entry_gap_bps": config.psar_entry_gap_bps,
        "regime_up_return_bps": config.regime_up_return_bps,
        "regime_down_return_bps": config.regime_down_return_bps,
        "flat_return_threshold_bps": config.flat_return_threshold_bps,
        "fee_rate": config.fee_rate,
        "slippage_rate": config.slippage_rate,
    }
    for name, value in nonnegative_values.items():
        if value < 0:
            raise ValueError(f"{name} 不可為負數。")
    if config.slippage_rate >= 1.0:
        raise ValueError("slippage_rate 必須小於 1，避免賣出成交價變成零或負數。")
    if config.entry_volume_multiple <= 0 or config.regime_volume_multiple <= 0:
        raise ValueError("成交量倍數必須大於 0。")
    if (isinstance(config.countertrend_volume_multiple, bool)
            or not isinstance(config.countertrend_volume_multiple, (int, float))
            or not math.isfinite(config.countertrend_volume_multiple)
            or config.countertrend_volume_multiple <= 0):
        raise ValueError("countertrend_volume_multiple 必須是大於 0 的有限數值。")
    if (isinstance(config.risk_short_volume_multiple, bool)
            or not isinstance(config.risk_short_volume_multiple, (int, float))
            or not math.isfinite(config.risk_short_volume_multiple)
            or config.risk_short_volume_multiple <= 0):
        raise ValueError("risk_short_volume_multiple 必須是大於 0 的有限數值。")
    if config.initial_cash <= 0:
        raise ValueError("初始資金必須大於 0。")
    if config.fixed_trade_notional is not None and (
        isinstance(config.fixed_trade_notional, bool)
        or not isinstance(config.fixed_trade_notional, (int, float))
        or not math.isfinite(config.fixed_trade_notional)
        or config.fixed_trade_notional <= 0
    ):
        raise ValueError("fixed_trade_notional 必須是大於 0 的有限金額，或設為 None 啟用現金比例下單。")
    if (isinstance(config.trade_cash_fraction, bool)
            or not isinstance(config.trade_cash_fraction, (int, float))
            or not math.isfinite(config.trade_cash_fraction)
            or not 0 < config.trade_cash_fraction <= 1):
        raise ValueError("trade_cash_fraction 必須是 0 到 1 之間的有限比例（不含 0）；0.03 代表 3%。")
    if (config.fixed_trade_notional is None
            and config.trade_cash_fraction * (1.0 + config.fee_rate) > 1.0):
        raise ValueError("現金比例下單的名義額加進場費不可超過可用現金；請降低 trade_cash_fraction。")
    if not 0 < config.max_stop_loss_pct < 1:
        raise ValueError("max_stop_loss_pct 必須介於 0 與 1 之間。")
    if not 0 < config.take_profit_pct < 1:
        raise ValueError("take_profit_pct 必須介於 0 與 1 之間。")


def buy_fill(raw_price: float, config: Config) -> float:
    return raw_price * (1.0 + config.slippage_rate)


def sell_fill(raw_price: float, config: Config) -> float:
    return raw_price * (1.0 - config.slippage_rate)


def current_equity(cash: float, position: Position | list[Position] | None, mark_price: float) -> float:
    """Available cash plus each lot's reserved principal and directional PnL.

    A long's value is its spot market value. A fully collateralized synthetic
    short's value is its original collateral plus its mark-to-market PnL;
    short-sale proceeds are never reusable free cash.
    """
    positions = [] if position is None else position if isinstance(position, list) else [position]
    return cash + sum(lot.qty * lot.avg_entry + lot_unrealized_pnl(lot, mark_price) for lot in positions)


def lot_unrealized_pnl(position: Position, mark_price: float) -> float:
    direction = 1.0 if position.side == "long" else -1.0
    return direction * position.qty * (mark_price - position.avg_entry)


def open_position(
    raw_open: float,
    timestamp: pd.Timestamp,
    index: int,
    position_id: int,
    action: PendingAction,
    equity: float,
    volatility_scale: float,
    config: Config,
) -> tuple[Position | None, float]:
    if action.side not in ("long", "short") or (action.side == "short" and not config.shorts_enabled):
        return None, 0.0
    # ``equity`` retains its legacy API name, but the engine passes AVAILABLE
    # CASH, not marked equity. Both directions reserve the whole notional;
    # neither unrealized PnL nor short-sale proceeds can finance a new lot.
    if not math.isfinite(equity) or equity <= 0 or not math.isfinite(raw_open) or raw_open <= 0:
        return None, 0.0
    fill = buy_fill(raw_open, config) if action.side == "long" else sell_fill(raw_open, config)
    if not math.isfinite(fill) or fill <= 0:
        return None, 0.0
    notional = (equity * config.trade_cash_fraction
                if config.fixed_trade_notional is None else config.fixed_trade_notional)
    if not math.isfinite(notional) or notional <= 0:
        return None, 0.0
    qty = notional / fill
    if not math.isfinite(qty) or qty <= 0:
        return None, 0.0
    # Reserve the actual representable fill notional. Do not impose an exchange
    # minimum or absolute quantity cutoff; reject only an unrepresentable debit
    # or one which would make cash negative (including its separately paid fee).
    filled_notional = qty * fill
    entry_fee = filled_notional * config.fee_rate
    debit = filled_notional + entry_fee
    if (not math.isfinite(debit) or debit <= 0 or debit > equity
            or equity - debit >= equity):
        return None, 0.0
    direction = 1.0 if action.side == "long" else -1.0
    stop_price = fill * (1.0 - direction * config.max_stop_loss_pct)
    return Position(position_id, action.side, qty, fill, entry_fee, timestamp, index,
                    stop_price, action.mode, action.entry_regime, action.is_countertrend), entry_fee


def close_quantity(
    position: Position,
    quantity: float,
    raw_price: float,
    timestamp: pd.Timestamp,
    reason: str,
    cash: float,
    records: list[dict[str, Any]],
    config: Config,
    strategy_id: str,
) -> tuple[Position | None, float]:
    quantity = min(max(quantity, 0.0), position.qty)
    # Fractional sizing may legitimately create tiny positive quantities. An
    # absolute BTC threshold would leave such lots unclosable or erase principal.
    if quantity <= 0:
        return position, cash
    fill = sell_fill(raw_price, config) if position.side == "long" else buy_fill(raw_price, config)
    exit_fee = quantity * fill * config.fee_rate
    entry_fee = position.entry_fees * (quantity / position.qty)
    gross_pnl = quantity * (fill - position.avg_entry)
    if position.side == "short":
        gross_pnl = -gross_pnl
    net_pnl = gross_pnl - entry_fee - exit_fee
    # Return reserved principal plus directional PnL. For longs this is exactly
    # the spot sale value; for shorts it releases collateral, not sale proceeds.
    cash += quantity * position.avg_entry + gross_pnl - exit_fee
    records.append(
        {
            "strategy": strategy_id,
            "position_id": position.position_id,
            "side": position.side,
            "entry_time": position.opened_at,
            "exit_time": timestamp,
            "entry_price": position.avg_entry,
            "exit_price": fill,
            "quantity": quantity,
            "notional_at_entry": quantity * position.avg_entry,
            "gross_pnl": gross_pnl,
            "entry_fee": entry_fee,
            "exit_fee": exit_fee,
            "net_pnl": net_pnl,
            "exit_reason": reason,
            "holding_hours": (timestamp - position.opened_at).total_seconds() / 3600.0,
            "mode": position.mode,
            "entry_regime": position.entry_regime,
            "is_countertrend": position.is_countertrend,
        }
    )
    position.qty -= quantity
    position.entry_fees = max(position.entry_fees - entry_fee, 0.0)
    return (None, cash) if position.qty <= 0 else (position, cash)


def bracket_exit(
    position: Position, open_price: float, high: float, low: float,
    config: Config, *, opening_only: bool = False,
) -> tuple[float | None, str]:
    """Mirror brackets, honoring a known opening gap before intrabar extremes."""
    direction = 1.0 if position.side == "long" else -1.0
    target = position.avg_entry * (1.0 + direction * config.take_profit_pct)
    if position.side == "long":
        if open_price <= position.stop_price:
            return open_price, "hard_stop"
        if open_price >= target:
            return open_price, "fixed_take_profit"
        if not opening_only:
            if low <= position.stop_price:
                return position.stop_price, "hard_stop"
            if high >= target:
                return target, "fixed_take_profit"
    else:
        if open_price >= position.stop_price:
            return open_price, "hard_stop"
        if open_price <= target:
            return open_price, "fixed_take_profit"
        if not opening_only:
            if high >= position.stop_price:
                return position.stop_price, "hard_stop"
            if low <= target:
                return target, "fixed_take_profit"
    return None, ""


def build_entry_arrays(data: pd.DataFrame, spec: StrategySpec, config: Config | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Build both directions, with prior-regime countertrend confirmation.

    Edges remain available for diagnostics; the engine enters from the full
    per-candle states. Prepared columns are mandatory so a missing quality or
    countertrend gate cannot silently enable an otherwise forbidden order.
    """
    config = DEFAULT_CONFIG if config is None else config
    required = {
        "entry_quality_ok", "entry_quality_short_ok", "entry_regime",
        "countertrend_long_ok", "countertrend_short_ok",
        *[f"{component}_{side}" for component in spec.components for side in ("long", "short")],
    }
    if spec.volume_filter:
        required.add("volume_entry_ok")
    if config.risk_short_filter_enabled:
        required.add("risk_short_ok")
    missing = sorted(required.difference(data.columns))
    if missing:
        raise ValueError("進場判斷缺少必要預處理欄位：" + ", ".join(missing) + "；請先執行 prepare_data。")

    length = len(data)
    long_condition = np.ones(length, dtype=bool)
    short_condition = np.full(length, config.shorts_enabled, dtype=bool)
    for component in spec.components:
        long_condition &= data[f"{component}_long"].fillna(False).to_numpy(dtype=bool)
        short_condition &= data[f"{component}_short"].fillna(False).to_numpy(dtype=bool)
    if spec.volume_filter:
        volume_ok = data["volume_entry_ok"].fillna(False).to_numpy(dtype=bool)
        long_condition &= volume_ok
        short_condition &= volume_ok
    regime = data["entry_regime"].to_numpy(dtype=object)
    if spec.regime_filter:
        allowed_regime = np.isin(regime, LONG_ENTRY_REGIMES)
        long_condition &= allowed_regime
        short_condition &= allowed_regime
    long_condition &= data["entry_quality_ok"].fillna(False).to_numpy(dtype=bool)
    short_condition &= data["entry_quality_short_ok"].fillna(False).to_numpy(dtype=bool)
    long_condition &= (regime != "bear") | data["countertrend_long_ok"].fillna(False).to_numpy(dtype=bool)
    short_condition &= (regime != "bull") | data["countertrend_short_ok"].fillna(False).to_numpy(dtype=bool)
    if config.risk_short_filter_enabled:
        short_condition &= (regime != "risk") | data["risk_short_ok"].fillna(False).to_numpy(dtype=bool)
    long_edge = long_condition.copy()
    short_edge = short_condition.copy()
    long_edge[1:] &= ~long_condition[:-1]
    short_edge[1:] &= ~short_condition[:-1]
    return long_condition, short_condition, long_edge, short_edge


def run_backtest(data: pd.DataFrame, spec: StrategySpec, config: Config, start_index: int = 0) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Independent long/short lots, full-notional cash reservation, brackets only.

    Existing opening-gap settlements can finance a new opening order; future
    intrabar proceeds cannot. If both directions qualify at one open, process
    long then short, reserving each order separately. Opposite lots never net out.
    """
    warmup = max(config.macd_slow + config.macd_signal, config.rsi_period,
                 config.bb_period, 3, config.mfi_period, config.atr_period,
                 config.volume_period, config.entry_trend_ema_period,
                 config.cci_period if config.entry_cci_filter_enabled else 0)
    start_index = max(start_index, warmup)
    if start_index >= len(data) - 1:
        raise ValueError("The selected test period is too short after indicator warm-up.")
    arrays = {name: data[name].to_numpy(dtype=float) for name in ("open", "high", "low", "close")}
    timestamps = data["timestamp"].to_numpy()
    regimes = data["regime"].to_numpy(dtype=object)
    long_condition, short_condition, _, _ = build_entry_arrays(data, spec, config)
    entry_regimes = data["entry_regime"].to_numpy(dtype=object)
    cash = float(config.initial_cash)
    positions: list[Position] = []
    pending = (bool(long_condition[start_index - 1]), bool(short_condition[start_index - 1]))
    records: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    next_position_id = 1
    rejected_cash = 0
    realized_pnl = 0.0
    peak_positions = 0
    long_entries_count = 0
    short_entries_count = 0
    entry_attempts = {"long": 0, "short": 0}
    cash_rejections = {"long": 0, "short": 0}
    for index in range(start_index, len(data)):
        timestamp = pd.Timestamp(timestamps[index])
        open_price, high, low, close = (float(arrays[name][index]) for name in ("open", "high", "low", "close"))
        survivors: list[Position] = []
        for lot in positions:
            exit_price, reason = bracket_exit(lot, open_price, high, low, config, opening_only=True)
            if exit_price is None:
                survivors.append(lot)
            else:
                _, cash = close_quantity(lot, lot.qty, exit_price, timestamp, reason, cash, records, config, spec.strategy_id)
                realized_pnl += records[-1]["net_pnl"]
        positions = survivors
        signal_regime = str(entry_regimes[index - 1])
        for side, entry_due in zip(("long", "short"), pending):
            if not entry_due:
                continue
            entry_attempts[side] += 1
            countertrend = (side == "long" and signal_regime == "bear") or (side == "short" and signal_regime == "bull")
            action = PendingAction(
                "enter", "eligible_close", side=side,
                mode="range" if signal_regime == "choppy" else "trend",
                entry_regime=signal_regime, is_countertrend=countertrend,
            )
            lot, fee = open_position(open_price, timestamp, index, next_position_id, action, cash, 1.0, config)
            if lot is None:
                rejected_cash += 1
                cash_rejections[side] += 1
            else:
                cash -= lot.qty * lot.avg_entry + fee
                if -1e-10 < cash < 0:
                    cash = 0.0
                positions.append(lot)
                next_position_id += 1
                long_entries_count += int(side == "long")
                short_entries_count += int(side == "short")
        peak_positions = max(peak_positions, len(positions))
        survivors = []
        for lot in positions:
            exit_price, reason = bracket_exit(lot, open_price, high, low, config)
            if exit_price is None:
                survivors.append(lot)
            else:
                _, cash = close_quantity(lot, lot.qty, exit_price, timestamp, reason, cash, records, config, spec.strategy_id)
                realized_pnl += records[-1]["net_pnl"]
        positions = survivors
        long_lots = [lot for lot in positions if lot.side == "long"]
        short_lots = [lot for lot in positions if lot.side == "short"]
        long_qty = sum(lot.qty for lot in long_lots)
        short_qty = sum(lot.qty for lot in short_lots)
        locked = sum(lot.qty * lot.avg_entry for lot in positions)
        long_entry_notional_locked = sum(lot.qty * lot.avg_entry for lot in long_lots)
        short_collateral = sum(lot.qty * lot.avg_entry for lot in short_lots)
        open_fees = sum(lot.entry_fees for lot in positions)
        gross_unrealized = sum(lot_unrealized_pnl(lot, close) for lot in positions)
        short_unrealized = sum(lot_unrealized_pnl(lot, close) for lot in short_lots)
        position_value = locked + gross_unrealized
        position_side = "hedged" if long_lots and short_lots else "long" if long_lots else "short" if short_lots else "flat"
        rows.append({
            "timestamp": timestamp, "equity": cash + position_value, "cash": cash,
            "close": close, "position_qty": long_qty - short_qty,
            "position_notional": (long_qty + short_qty) * close,
            "position_value": position_value,
            "net_position_notional": (long_qty - short_qty) * close,
            "long_position_qty": long_qty, "short_position_qty": short_qty,
            "long_position_value": long_qty * close,
            "long_entry_notional_locked": long_entry_notional_locked,
            "short_position_value": short_collateral + short_unrealized,
            "short_collateral": short_collateral,
            "long_position_count": len(long_lots), "short_position_count": len(short_lots),
            "long_entries_count": long_entries_count, "short_entries_count": short_entries_count,
            "long_entry_attempts": entry_attempts["long"], "short_entry_attempts": entry_attempts["short"],
            "long_entries_rejected_cash": cash_rejections["long"],
            "short_entries_rejected_cash": cash_rejections["short"],
            "position_side": position_side, "position_count": len(positions),
            "max_concurrent_positions": peak_positions,
            "entry_notional_locked": locked, "entries_count": next_position_id - 1,
            "entries_rejected_cash": rejected_cash, "realized_pnl": realized_pnl,
            "unrealized_gross_pnl": gross_unrealized,
            "unrealized_pnl": gross_unrealized - open_fees,
            "regime": regimes[index], "entry_regime": entry_regimes[index], "strategy": spec.strategy_id,
        })
        pending = (bool(long_condition[index]), bool(short_condition[index]))
    trade_columns = ["strategy", "position_id", "side", "entry_time", "exit_time",
                     "entry_price", "exit_price", "quantity", "notional_at_entry",
                     "gross_pnl", "entry_fee", "exit_fee", "net_pnl", "exit_reason",
                     "holding_hours", "mode", "entry_regime", "is_countertrend"]
    equity = pd.DataFrame(rows)
    mark = float(arrays["close"][-1])
    open_rows = [{
        "strategy": spec.strategy_id, "position_id": lot.position_id, "side": lot.side,
        "entry_time": lot.opened_at, "entry_price": lot.avg_entry, "quantity": lot.qty,
        "notional_at_entry": lot.qty * lot.avg_entry, "stop_price": lot.stop_price,
        "take_profit_price": lot.avg_entry * (1.0 + (1.0 if lot.side == "long" else -1.0) * config.take_profit_pct),
        "mark_price": mark, "entry_fee": lot.entry_fees,
        "unrealized_gross_pnl": lot_unrealized_pnl(lot, mark),
        "unrealized_pnl": lot_unrealized_pnl(lot, mark) - lot.entry_fees,
        "entry_regime": lot.entry_regime, "is_countertrend": lot.is_countertrend,
    } for lot in positions]
    open_columns = ["strategy", "position_id", "side", "entry_time", "entry_price",
                    "quantity", "notional_at_entry", "stop_price", "take_profit_price",
                    "mark_price", "entry_fee", "unrealized_gross_pnl", "unrealized_pnl",
                    "entry_regime", "is_countertrend"]
    equity.attrs["open_positions"] = pd.DataFrame(open_rows, columns=open_columns)
    return pd.DataFrame(records, columns=trade_columns), equity


def metrics(trades: pd.DataFrame, equity: pd.DataFrame, initial_cash: float) -> dict[str, float | int]:
    # Include opening fees/first-bar PnL in returns and the initial equity peak.
    values = pd.Series(equity["equity"].to_numpy(dtype=float))
    returns = pd.Series(np.concatenate(([initial_cash], values.to_numpy()))).pct_change().iloc[1:]
    final_equity = float(values.iloc[-1])
    elapsed = (pd.Timestamp(equity["timestamp"].iloc[-1]) + pd.Timedelta(hours=1) - pd.Timestamp(equity["timestamp"].iloc[0])).total_seconds()
    years = max(elapsed / (365.25 * 24 * 3600), 1.0 / HOURS_PER_YEAR)
    drawdown = values / values.cummax().clip(lower=initial_cash) - 1.0
    sharpe = float(np.sqrt(HOURS_PER_YEAR) * returns.mean() / returns.std(ddof=0)) if len(returns) > 1 and returns.std(ddof=0) > 0 else np.nan
    pnl = trades["net_pnl"] if not trades.empty else pd.Series(dtype=float)
    wins, losses = pnl[pnl > 0], pnl[pnl < 0]
    position_ids = trades["position_id"] if not trades.empty else pd.Series(dtype=int)
    long_ids = trades.loc[trades["side"] == "long", "position_id"] if not trades.empty else pd.Series(dtype=int)
    short_ids = trades.loc[trades["side"] == "short", "position_id"] if not trades.empty else pd.Series(dtype=int)
    realized = float(pnl.sum())
    unrealized = float(equity["unrealized_pnl"].iloc[-1])
    if not math.isclose(final_equity, initial_cash + realized + unrealized, rel_tol=1e-11, abs_tol=1e-6):
        raise RuntimeError("Account reconciliation failed: final equity != initial cash + realized + unrealized PnL.")
    return {
        "initial_equity": initial_cash,
        "final_equity": final_equity,
        "total_return_pct": (final_equity / initial_cash - 1.0) * 100.0,
        "annualized_return_pct": ((final_equity / initial_cash) ** (1.0 / years) - 1.0) * 100.0 if final_equity > 0 else np.nan,
        "closed_legs": int(len(trades)),
        "round_trips": int(position_ids.nunique()),
        "long_round_trips": int(long_ids.nunique()),
        "short_round_trips": int(short_ids.nunique()),
        "win_rate_pct": float((pnl > 0).mean() * 100.0) if not pnl.empty else 0.0,
        "profit_factor": float(wins.sum() / abs(losses.sum())) if not losses.empty else np.nan,
        "max_drawdown_pct": float(drawdown.min() * 100.0),
        "sharpe_hourly_annualized": sharpe,
        "time_in_market_pct": float((equity["position_count"] > 0).mean() * 100.0),
        "final_cash": float(equity["cash"].iloc[-1]),
        "realized_pnl": realized,
        "unrealized_pnl": unrealized,
        "open_positions": int(equity["position_count"].iloc[-1]),
        "entries_count": int(equity["entries_count"].iloc[-1]),
        "max_concurrent_positions": int(equity["max_concurrent_positions"].iloc[-1]),
        "entries_rejected_cash": int(equity["entries_rejected_cash"].iloc[-1]),
        "open_long_positions": int(equity["long_position_count"].iloc[-1]),
        "open_short_positions": int(equity["short_position_count"].iloc[-1]),
        "long_entries_count": int(equity["long_entries_count"].iloc[-1]),
        "short_entries_count": int(equity["short_entries_count"].iloc[-1]),
        "long_entry_attempts": int(equity["long_entry_attempts"].iloc[-1]),
        "short_entry_attempts": int(equity["short_entry_attempts"].iloc[-1]),
        "long_entries_rejected_cash": int(equity["long_entries_rejected_cash"].iloc[-1]),
        "short_entries_rejected_cash": int(equity["short_entries_rejected_cash"].iloc[-1]),
        "short_collateral": float(equity["short_collateral"].iloc[-1]),
    }


def make_json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): make_json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [make_json_safe(item) for item in value]
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (np.floating, float)):
        return None if not np.isfinite(value) else float(value)
    if isinstance(value, (np.integer, int)):
        return int(value)
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    return value


def find_node_executable() -> Path:
    """Find Node without requiring the user to put the bundled runtime on PATH."""

    override = os.environ.get("BACKTEST_NODE")
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file():
            return candidate.resolve()
        resolved = shutil.which(override)
        if resolved:
            return Path(resolved).resolve()
        raise RuntimeError(
            f"BACKTEST_NODE 指定的 Node 執行檔不存在：{override}。"
            "請修正路徑，或加上 --no-excel 只輸出 CSV。"
        )
    runtime_roots = [parent / "node" for parent in Path(sys.executable).resolve().parents]
    runtime_roots.append(
        Path.home() / ".cache" / "codex-runtimes" / "codex-primary-runtime" / "dependencies" / "node"
    )
    for root in runtime_roots:
        for executable in (root / "bin" / "node.exe", root / "node.exe", root / "bin" / "node"):
            if executable.is_file():
                return executable.resolve()
    resolved = shutil.which("node")
    if resolved:
        return Path(resolved).resolve()
    raise RuntimeError(
        "自動匯出 Excel 需要 Node.js。請安裝 Node.js 或設定 BACKTEST_NODE，"
        "也可加上 --no-excel 只輸出 CSV。"
    )


def ensure_excel_runtime() -> Path:
    """Preflight the builder and package before starting the expensive backtest."""

    builder = Path(__file__).resolve().parent / "spreadsheet_build" / "build_backtest_workbook.mjs"
    if not builder.is_file():
        raise RuntimeError(
            f"找不到 Excel 匯出程式：{builder}。請保留 spreadsheet_build 資料夾，"
            "或加上 --no-excel 只輸出 CSV。"
        )
    node = find_node_executable()
    local_modules = builder.parent / "node_modules"
    package_suffix = Path("@oai") / "artifact-tool" / "package.json"
    if not (local_modules / package_suffix).is_file():
        override = os.environ.get("BACKTEST_NODE_MODULES")
        if override:
            candidates = [Path(override).expanduser()]
        else:
            candidates = [node.parent / "node_modules", node.parent.parent / "node_modules"]
            candidates.extend(parent / "node" / "node_modules" for parent in Path(sys.executable).resolve().parents)
            candidates.append(
                Path.home() / ".cache" / "codex-runtimes" / "codex-primary-runtime" / "dependencies" / "node" / "node_modules"
            )
        source_modules = next((candidate.resolve() for candidate in candidates if (candidate / package_suffix).is_file()), None)
        if source_modules is None:
            raise RuntimeError(
                "自動匯出 Excel 缺少 @oai/artifact-tool。請在 spreadsheet_build 安裝這個套件，"
                "或設定 BACKTEST_NODE_MODULES 指向含有此套件的 node_modules 資料夾。"
                "也可加上 --no-excel 只輸出 CSV。"
            )
        if os.path.lexists(local_modules):
            raise RuntimeError(
                f"Excel 套件路徑已存在，但其中找不到 @oai/artifact-tool：{local_modules}。"
                "請修正這個套件目錄，或加上 --no-excel 只輸出 CSV。"
            )
        try:
            if os.name == "nt":
                subprocess.run(
                    ["cmd.exe", "/d", "/c", "mklink", "/J", str(local_modules), str(source_modules)],
                    check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
            else:
                local_modules.symlink_to(source_modules, target_is_directory=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise RuntimeError(
                f"無法建立 Excel 套件連結：{local_modules}。"
                "請在 spreadsheet_build 安裝 @oai/artifact-tool，或加上 --no-excel。"
            ) from exc
    try:
        subprocess.run(
            [str(node), "--input-type=module", "-e", "await import('@oai/artifact-tool');"],
            cwd=builder.parent, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = (getattr(exc, "stderr", None) or str(exc)).strip()
        raise RuntimeError(
            f"Excel 匯出環境無法載入 @oai/artifact-tool：{detail}。"
            "請檢查 Node.js／套件設定，或加上 --no-excel 只輸出 CSV。"
        ) from exc
    return node


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_excel_report(primary_path: Path | str, copy_dir: Path | str) -> Path:
    """Create and verify a separate Excel copy without overwriting any file."""

    primary = Path(primary_path).expanduser().resolve()
    destination_dir = Path(copy_dir).expanduser().resolve()
    created_path: Path | None = None
    try:
        if not primary.is_file():
            raise FileNotFoundError(f"找不到 Excel 原檔：{primary}")
        destination_dir.mkdir(parents=True, exist_ok=True)
        suffix = 0
        while True:
            filename = primary.name if suffix == 0 else f"{primary.stem}_{suffix}{primary.suffix}"
            candidate = destination_dir / filename
            try:
                # Exclusive creation also prevents overwrites if another run
                # creates the same filename between the name check and copy.
                with candidate.open("xb") as destination:
                    created_path = candidate
                    with primary.open("rb") as source:
                        shutil.copyfileobj(source, destination)
                break
            except FileExistsError:
                suffix += 1
        if primary.stat().st_size != candidate.stat().st_size or _file_sha256(primary) != _file_sha256(candidate):
            raise OSError("Excel 副本與原檔內容不一致，驗證未通過。")
        return candidate
    except OSError as exc:
        # Only remove a partial file exclusively created by this invocation.
        if created_path is not None:
            try:
                created_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise RuntimeError(
            f"Excel 副本儲存失敗，目標資料夾：{destination_dir}。"
            f"Excel 原檔位置：{primary}；原檔不會因副本失敗而刪除。\n{exc}"
        ) from exc


def export_excel_report(
    output_dir: Path | str,
    runtime: Path | str | None = None,
    copy_dir: Path | str | None = Path.home() / "Downloads",
) -> Path:
    """Export Excel plus a Downloads copy by default; None disables the copy."""

    source_dir = Path(output_dir).resolve()
    builder = Path(__file__).resolve().parent / "spreadsheet_build" / "build_backtest_workbook.mjs"
    node = Path(runtime) if runtime is not None else ensure_excel_runtime()
    taipei = timezone(timedelta(hours=8), name="Asia/Taipei")
    stamp = datetime.now(taipei).strftime("%Y%m%d_%H%M%S_%f")
    output_path = source_dir / f"backtest_report_{stamp}.xlsx"
    # Microsecond names are unique in normal use; also protect against an existing file.
    suffix = 1
    while output_path.exists():
        output_path = source_dir / f"backtest_report_{stamp}_{suffix}.xlsx"
        suffix += 1
    print("\nExporting Excel report...")
    try:
        subprocess.run(
            [str(node), str(builder), "--source-dir", str(source_dir), "--output-path", str(output_path)],
            cwd=builder.parent, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if not output_path.is_file():
            raise RuntimeError("Excel 匯出程式沒有產生預期的檔案。")
    except (OSError, subprocess.CalledProcessError, RuntimeError) as exc:
        detail = (getattr(exc, "stderr", None) or getattr(exc, "stdout", None) or str(exc)).strip()
        raise RuntimeError(
            f"Excel 匯出失敗；CSV 與 run_metadata.json 已保存在 {source_dir}。\n{detail}"
        ) from exc
    print(f"Excel report written to: {output_path}")
    export_timestamp_utc = datetime.now(timezone.utc).isoformat()
    run_timestamp_utc = export_timestamp_utc
    metadata_path = source_dir / "run_metadata.json"
    if metadata_path.is_file():
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            run_timestamp_utc = metadata.get("run_timestamp_utc") or export_timestamp_utc
        except (OSError, json.JSONDecodeError):
            pass
    manifest = {
        "primary_path": str(output_path),
        "copy_path": None,
        "run_timestamp_utc": run_timestamp_utc,
        "export_timestamp_utc": export_timestamp_utc,
        "copy_status": "disabled" if copy_dir is None else "pending",
    }
    manifest_path = source_dir / "excel_export.json"

    def save_manifest() -> None:
        try:
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            raise RuntimeError(f"Excel 已產生在 {output_path}，但無法儲存匯出紀錄 {manifest_path}：{exc}") from exc

    # Save the original path first, so it remains discoverable even if copying fails.
    save_manifest()
    if copy_dir is None:
        print("Excel 副本已明確停用（--no-excel-copy）；原始 Excel 仍已匯出。")
    else:
        try:
            copy_path = copy_excel_report(output_path, copy_dir)
        except RuntimeError as exc:
            manifest["copy_status"] = "failed"
            manifest["copy_error"] = str(exc)
            save_manifest()
            raise
        manifest["copy_path"] = str(copy_path)
        manifest["copy_status"] = "complete"
        save_manifest()
        print(f"Excel copy written to: {copy_path}")
    print(f"Excel export record written to: {manifest_path}")
    return output_path


def resolve_trade_window(data: pd.DataFrame, config: Config) -> dict[str, Any]:
    """Use calendar years of causal indicator history, then trade only afterwards.

    Hourly timestamps label candle opens, so the final candle covers its timestamp
    through one hour later. Extra history after the requested window is excluded
    by ``main`` before indicator calculation and execution.
    """
    if "timestamp" not in data or len(data) < 2:
        raise ValueError("回測至少需要兩根含 timestamp 的 1 小時 K 線。")
    timestamps = pd.DatetimeIndex(pd.to_datetime(data["timestamp"], utc=True, errors="raise"))
    if timestamps.hasnans or not timestamps.is_monotonic_increasing or not timestamps.is_unique:
        raise ValueError("timestamp 必須有效、嚴格遞增且不可重複。")
    for name in ("indicator_history_years", "trading_years"):
        value = getattr(config, name)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{name} 必須是正整數（日曆年）。")
    history_start = timestamps[0]
    trade_start = history_start + pd.DateOffset(years=config.indicator_history_years)
    trade_end = trade_start + pd.DateOffset(years=config.trading_years)
    if timestamps[-1] + pd.Timedelta(hours=1) < trade_end:
        raise ValueError(
            f"歷史資料不足：需要指標歷史 {config.indicator_history_years} 年＋交易 "
            f"{config.trading_years} 年，至 {trade_end.isoformat()}（不含）；"
            f"目前最後 K 線為 {timestamps[-1].isoformat()}。"
        )
    start_index = int(timestamps.searchsorted(trade_start, side="left"))
    end_index = int(timestamps.searchsorted(trade_end, side="left"))
    if end_index - start_index < 2:
        raise ValueError("主要交易區間至少需要兩根 1 小時 K 線。")
    return {
        "history_start": history_start,
        "indicator_history_end_exclusive": trade_start,
        "trade_start": trade_start,
        "trade_end_exclusive": trade_end,
        "trade_start_index": start_index,
        "trade_end_index_exclusive": end_index,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Exhaustive BTC 1h A/B/C/D entry-study backtest")
    parser.add_argument("--csv", type=Path, default=Path("BTC_USDT_OKX_1h_6y.csv"))
    parser.add_argument("--fetch", action="store_true", help="Download completed BTC/USDT 1h candles from OKX first")
    parser.add_argument("--years", type=int, default=6)
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--output-dir", type=Path, default=Path("btc_exhaustive_outputs"))
    parser.add_argument("--strategy", default="all", help="One exact strategy id, or all")
    parser.add_argument("--oos-ratio", type=float, default=0.30, help="後段交易期間末端的獨立對照比例；非未見資料驗證")
    parser.add_argument("--indicator-history-years", type=int, help="交易前僅計算指標的日曆年數；預設 3")
    parser.add_argument("--trading-years", type=int, help="主要交易的日曆年數；預設 3")
    parser.add_argument("--comparison-study", type=Path, help="舊單倉研究已不相容；若指定將明確停止")
    parser.add_argument("--baseline-dir", type=Path, help="同資料／期間／既有設定的舊回測目錄；匯出本次與基準的報酬、回撤差異")
    parser.add_argument("--no-excel", action="store_true", help="當次只輸出 CSV／JSON，停用自動 Excel 報告")
    excel_copy = parser.add_mutually_exclusive_group()
    excel_copy.add_argument("--excel-copy-dir", type=Path, default=Path.home() / "Downloads", help="Excel 副本資料夾；預設為使用者 Downloads（下載）資料夾")
    excel_copy.add_argument("--no-excel-copy", action="store_true", help="當次不存 Excel 副本；仍會自動匯出原始 Excel")

    money = parser.add_argument_group("資金、成本與部位（省略時使用 Config 的可編輯預設值）")
    money.add_argument("--initial-cash", type=float, help="初始資金")
    sizing = money.add_mutually_exclusive_group()
    sizing.add_argument("--trade-notional", type=float, help="切換固定額模式，每筆使用指定名義金額；與 --trade-cash-fraction 互斥")
    sizing.add_argument("--trade-cash-fraction", type=float, help="切換可用現金比例模式並清除固定額；0.03 代表每次下單前剩餘可用現金的 3%%，進場費另扣")
    money.add_argument("--fee-bps", type=float, help="單邊費率，單位 bps")
    money.add_argument("--slippage-bps", type=float, help="單邊滑價，單位 bps")
    money.add_argument("--shorts", dest="shorts_enabled", action=argparse.BooleanOptionalAction, default=None,
                       help="啟用空單；--no-shorts 當次只做多，逆勢多單濾網仍有效")

    indicators = parser.add_argument_group("指標週期與進場門檻（省略時使用 Config 的可編輯預設值）")
    indicators.add_argument("--macd-fast", type=int, help="MACD 快線週期")
    indicators.add_argument("--macd-slow", type=int, help="MACD 慢線週期")
    indicators.add_argument("--macd-signal", type=int, help="MACD 訊號線週期")
    indicators.add_argument("--macd-signal-gap-bps", type=float, help="MACD 與訊號線的最小距離，單位 bps")
    indicators.add_argument("--rsi-period", type=int, help="RSI 週期")
    indicators.add_argument("--rsi-entry-oversold", type=float, help="RSI 做多進場上限")
    indicators.add_argument("--rsi-entry-overbought", type=float, help="RSI 做空進場下限")
    indicators.add_argument("--bb-period", type=int, help="布林通道週期")
    indicators.add_argument("--bb-std", type=float, help="布林通道標準差倍數")
    indicators.add_argument("--bb-entry-buffer-bps", type=float, help="進場需超出布林通道的額外距離，單位 bps")
    indicators.add_argument("--psar-step", type=float, help="PSAR step")
    indicators.add_argument("--psar-maximum", type=float, help="PSAR maximum")
    indicators.add_argument("--psar-entry-gap-bps", type=float, help="PSAR 進場最小價格距離，單位 bps")
    indicators.add_argument("--cci-period", type=int, help="共用 CCI 濾網週期，至少 2 根；不加入指標組合")
    indicators.add_argument("--cci-long-max", type=float, help="共用 CCI 多單上限；收盤 CCI <= 此值才允許進場")
    indicators.add_argument("--cci-short-min", type=float, help="共用 CCI 空單下限；收盤 CCI >= 此值才允許進場")
    indicators.add_argument("--volume-period", type=int, help="成交量均線週期")
    indicators.add_argument("--volume-entry-multiple", type=float, help="C／D 進場所需成交量／均量倍數")
    indicators.add_argument("--mfi-period", type=int, help="MFI 週期")
    indicators.add_argument("--mfi-bull", type=float, help="D 層牛市 MFI 下限")
    indicators.add_argument("--mfi-bear", type=float, help="D 層熊市 MFI 上限")
    indicators.add_argument("--regime-volume-multiple", type=float, help="D 層狀態判斷所需成交量／均量倍數")
    indicators.add_argument("--regime-up-return-bps", type=float, help="D 層判定價格上漲的最小單根報酬，單位 bps")
    indicators.add_argument("--regime-down-return-bps", type=float, help="D 層判定價格下跌的最小單根報酬，單位 bps")
    indicators.add_argument("--flat-return-threshold-bps", type=float, help="D 層近平盤容忍範圍，單位 bps")
    indicators.add_argument("--entry-trend-ema-period", type=int, help="共用 EMA 濾網；0 停用，多單高於EMA、空單低於EMA")
    indicators.add_argument("--entry-cci-filter", dest="entry_cci_filter_enabled", action=argparse.BooleanOptionalAction, default=None, help="共用 CCI 濾網，預設啟用；不是第五個組合指標，不決定出場")
    indicators.add_argument("--entry-sar-confirmation", action=argparse.BooleanOptionalAction, default=None, help="舊版可選共用 SAR 方向確認，預設停用；SAR 仍保留單獨與組合進場")
    indicators.add_argument("--entry-rebound-confirmation", action=argparse.BooleanOptionalAction, default=None, help="共用方向確認：多單收盤高於前收，空單低於前收")
    indicators.add_argument("--countertrend-volume-multiple", type=float, help="熊市多單／牛市空單額外所需成交量倍數")
    indicators.add_argument("--countertrend-direction-confirmation", action=argparse.BooleanOptionalAction, default=None,
                            help="逆勢額外方向確認：多單收盤高於前收，空單低於前收；預設啟用")
    indicators.add_argument("--risk-short-filter", dest="risk_short_filter_enabled", action=argparse.BooleanOptionalAction, default=None,
                            help="risk背景空單加嚴：量須達設定倍數且收盤低於前收；--no-risk-short-filter僅停用此項濾網，不還原其他舊版設定")
    indicators.add_argument("--risk-short-volume-multiple", type=float, help="risk背景空單量／均量下限；方向確認固定啟用")

    indicators.add_argument("--atr-period", type=int, help="ATR 指標週期；ATR 不參與目前的出場或部位計算")
    exits = parser.add_argument_group("唯一出場：各筆固定百分比停損／停利")
    exits.add_argument("--max-stop-loss-pct", type=float, help="各筆不利方向固定停損比例，0.05=5%%；多單下跌、空單上漲")
    exits.add_argument("--take-profit-pct", type=float, help="各筆有利方向固定停利比例，0.05=5%%；多單上漲、空單下跌，全部平倉")
    return parser.parse_args()


def config_from_args(args: argparse.Namespace) -> Config:
    """Combine editable source defaults with only explicitly supplied CLI values."""

    direct_fields = (
        "initial_cash",
        "indicator_history_years",
        "trading_years",
        "shorts_enabled",
        "countertrend_volume_multiple",
        "countertrend_direction_confirmation",
        "risk_short_filter_enabled",
        "risk_short_volume_multiple",
        "macd_fast",
        "macd_slow",
        "macd_signal",
        "macd_signal_gap_bps",
        "rsi_period",
        "rsi_entry_oversold",
        "rsi_entry_overbought",
        "bb_period",
        "bb_std",
        "bb_entry_buffer_bps",
        "psar_step",
        "psar_maximum",
        "psar_entry_gap_bps",
        "cci_period",
        "cci_long_max",
        "cci_short_min",
        "volume_period",
        "mfi_period",
        "mfi_bull",
        "mfi_bear",
        "regime_volume_multiple",
        "regime_up_return_bps",
        "regime_down_return_bps",
        "flat_return_threshold_bps",
        "entry_trend_ema_period",
        "entry_cci_filter_enabled",
        "entry_sar_confirmation",
        "entry_rebound_confirmation",
        "atr_period",
        "max_stop_loss_pct",
        "take_profit_pct",
    )
    overrides = {name: getattr(args, name) for name in direct_fields if getattr(args, name) is not None}
    trade_cash_fraction = getattr(args, "trade_cash_fraction", None)
    if args.trade_notional is not None and trade_cash_fraction is not None:
        raise ValueError("--trade-notional 與 --trade-cash-fraction 不可同時指定。")
    if args.trade_notional is not None:
        overrides["fixed_trade_notional"] = args.trade_notional
    elif trade_cash_fraction is not None:
        overrides["fixed_trade_notional"] = None
        overrides["trade_cash_fraction"] = trade_cash_fraction
    if args.volume_entry_multiple is not None:
        overrides["entry_volume_multiple"] = args.volume_entry_multiple
    if args.fee_bps is not None:
        overrides["fee_rate"] = args.fee_bps / 10_000.0
    if args.slippage_bps is not None:
        overrides["slippage_rate"] = args.slippage_bps / 10_000.0
    config = replace(DEFAULT_CONFIG, **overrides)
    validate_config(config)
    return config


def load_comparison_baseline(
    baseline_dir: Path, output_dir: Path, config: Config, *, symbol: str,
    csv_path: Path, trading_start: pd.Timestamp, trading_end: pd.Timestamp,
    oos_start: pd.Timestamp,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Check common data/execution semantics, explicitly recording allowed changes."""
    baseline_dir = baseline_dir.resolve()
    if baseline_dir == output_dir.resolve():
        raise ValueError("基準與本次輸出目錄不可相同，避免覆寫基準結果。")
    metadata_path = baseline_dir / "run_metadata.json"
    summary_path = baseline_dir / "summary.csv"
    baseline = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
    mismatches = []
    for name, expected in (("trading_start", trading_start),
                           ("trading_end_exclusive", trading_end),
                           ("out_of_sample_start", oos_start)):
        if pd.Timestamp(baseline.get(name)) != pd.Timestamp(expected):
            mismatches.append(name)
    if baseline.get("symbol") != symbol:
        mismatches.append("symbol")
    # Equal indicator settings are not enough if execution/accounting differs.
    semantic_fields = {
        "entry_regime_lag_bars": 1,
        "exit_policy": "fixed_brackets_only",
        "position_model": "independent_lots",
        "entry_trigger": "every_eligible_bar",
        "short_collateral_model": "full_notional_reserved_no_reusable_sale_proceeds",
        "allow_opposite_lots": True,
        "same_open_order_priority": ["long", "short"],
    }
    for name, expected in semantic_fields.items():
        if baseline.get(name) != expected:
            mismatches.append(name)
    previous_config = dict(baseline.get("config", {}))
    # Old engines never implemented CCI. Do not reinterpret a historical run
    # using today's enabled default or silently accept incomplete v6 metadata.
    legacy_cci_defaults = {
        "entry_cci_filter_enabled": False, "cci_period": 20,
        "cci_long_max": -100.0, "cci_short_min": 100.0,
    }
    historical_engines = {
        "multi_position_brackets_v2", "multi_position_long_short_v3",
        "multi_position_long_short_v4_risk_short_filter",
        "multi_position_long_short_v5_cash_fraction",
    }
    inferred_fields = {}
    for name, value in legacy_cci_defaults.items():
        if name not in previous_config:
            if baseline.get("engine_version") in historical_engines:
                previous_config[name] = value
                inferred_fields[name] = value
            else:
                mismatches.append(f"config.{name}（基準缺少 CCI 設定）")
    # Record every permitted entry-filter, sizing or legacy risk-filter change;
    # execution, costs and all remaining entry rules must still agree.
    allowed_changes = {"risk_short_filter_enabled", "risk_short_volume_multiple",
                       "fixed_trade_notional", "trade_cash_fraction",
                       "entry_sar_confirmation", *legacy_cci_defaults,
                       "rsi_entry_oversold", "rsi_entry_overbought", "bb_std",
                       "entry_volume_multiple", "countertrend_volume_multiple"}
    for name, value in asdict(config).items():
        if name not in allowed_changes and previous_config.get(name) != value:
            mismatches.append(f"config.{name}")
    previous_csv = Path(baseline.get("data_file", ""))
    current_hash = _file_sha256(csv_path)
    previous_hash = baseline.get("data_sha256")
    if previous_hash is None and previous_csv.is_file():
        previous_hash = _file_sha256(previous_csv)
    if current_hash != previous_hash:
        mismatches.append("data_sha256（無法確認基準使用相同行情檔）")
    if mismatches:
        raise ValueError("基準不符合相同資料、執行規則及允許設定差異的歷史對照：" + ", ".join(mismatches))
    return pd.read_csv(summary_path), {
        "source_dir": str(baseline_dir),
        "run_timestamp_utc": baseline.get("run_timestamp_utc"),
        "summary_sha256": _file_sha256(summary_path),
        "baseline_risk_short_filter_enabled": previous_config.get("risk_short_filter_enabled", False),
        "current_risk_short_filter_enabled": config.risk_short_filter_enabled,
        "baseline_config_inferred_fields": inferred_fields,
        "changed_config_fields": {
            name: {"baseline": previous_config.get(name), "current": asdict(config)[name]}
            for name in sorted(allowed_changes)
            if previous_config.get(name) != asdict(config)[name]
        },
        "note": "Fixed historical comparison, not new unseen validation. The changed_config_fields explicitly lists every allowed entry-filter/sizing/risk-filter difference; multiple differences are not a single-variable experiment. Missing CCI fields in recognized pre-v6 runs mean CCI was OFF; the inert historical CCI period/threshold defaults are recorded in baseline_config_inferred_fields. Differences can change eligible entries, order sizes, fills and cash availability, not merely deleted-trade PnL.",
    }


def main() -> None:
    args = parse_args()
    if not 0.0 < args.oos_ratio < 1.0:
        raise ValueError("--oos-ratio must be between 0 and 1.")
    if args.comparison_study is not None:
        raise ValueError(
            "--comparison-study 的舊單倉／六年交易研究與新版多倉、前三年僅計算指標的設計不相容；"
            "請移除此選項，勿將舊 selected_config 或績效作為同條件對照。"
        )
    config = config_from_args(args)
    specs = build_strategy_specs()
    catalog = {spec.strategy_id: spec for spec in specs}
    if args.strategy != "all" and args.strategy not in catalog:
        raise ValueError(f"Unknown strategy. Choose all or one of: {', '.join(catalog)}")
    selected = specs if args.strategy == "all" else [catalog[args.strategy]]
    run_timestamp_utc = datetime.now(timezone.utc).isoformat()
    if args.no_excel:
        print("已明確指定 --no-excel：本次停用 Excel 匯出與下載副本，只保存 CSV／JSON。")
        excel_runtime = None
    else:
        excel_runtime = ensure_excel_runtime()
    raw = download_okx_ohlcv(args.csv, args.years, args.symbol) if args.fetch else load_ohlcv(args.csv)
    raw = load_ohlcv(args.csv) if args.fetch else raw
    window = resolve_trade_window(raw, config)
    raw = raw.iloc[:window["trade_end_index_exclusive"]].reset_index(drop=True)
    # All six years contribute causally to indicators; only the latter three
    # years contribute fills, positions and reported performance. The last
    # completed history candle may supply the first trading-open signal.
    data = prepare_data(raw, config)
    trade_start = window["trade_start_index"]
    trade_bars = len(data) - trade_start
    oos_start = trade_start + int(trade_bars * (1.0 - args.oos_ratio))
    if len(data) - oos_start < 2:
        raise ValueError("--oos-ratio 對照期間至少需要兩根交易 K 線。")
    baseline_summary = None
    baseline_info = None
    if args.baseline_dir is not None:
        baseline_summary, baseline_info = load_comparison_baseline(
            args.baseline_dir, args.output_dir, config, symbol=args.symbol,
            csv_path=args.csv, trading_start=window["trade_start"],
            trading_end=window["trade_end_exclusive"], oos_start=data["timestamp"].iloc[oos_start],
        )
    print(
        f"Indicator-only history: {window['history_start']} to "
        f"{window['indicator_history_end_exclusive']} (exclusive)"
    )
    print(
        f"Main trading period: {window['trade_start']} to "
        f"{window['trade_end_exclusive']} (exclusive), {trade_bars:,} bars"
    )
    print("Each strategy/sample has independent initial capital. Open lots are marked to market, not force-closed at the end.")
    if config.fixed_trade_notional is None:
        print(f"Position size: {config.trade_cash_fraction * 100:g}% of available cash before EACH order; entry fees are additional.")
    else:
        print(f"Position size: fixed {config.fixed_trade_notional:g} notional per order; entry fees are additional.")
    print(
        f"Shared CCI entry filter: {config.entry_cci_filter_enabled}; period {config.cci_period}, "
        f"long <= {config.cci_long_max:g}, short >= {config.cci_short_min:g}. "
        f"SAR remains a standalone/component indicator; optional shared SAR gate: {config.entry_sar_confirmation}."
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    catalog_frame = pd.DataFrame([{
        "strategy": spec.strategy_id,
        "layer": spec.layer,
        "components": "+".join(spec.components),
        "volume_filter": spec.volume_filter,
        "regime_filter": spec.regime_filter,
    } for spec in selected])
    catalog_frame.to_csv(args.output_dir / "strategy_catalog.csv", index=False)
    summary_rows: list[dict[str, Any]] = []
    direction_frames: list[pd.DataFrame] = []
    results: dict[str, Any] = {}
    for number, spec in enumerate(selected, start=1):
        print(f"[{number}/{len(selected)}] {spec.strategy_id}")
        full_trades, full_equity = run_backtest(data, spec, config, trade_start)
        oos_trades, oos_equity = run_backtest(data, spec, config, oos_start)
        full_stats = metrics(full_trades, full_equity, config.initial_cash)
        oos_stats = metrics(oos_trades, oos_equity, config.initial_cash)
        for sample, trades, equity in (("full", full_trades, full_equity), ("oos", oos_trades, oos_equity)):
            direction_frames.append(build_direction_diagnostics(
                trades, equity, strategy_id=spec.strategy_id, sample=sample,
                fixed_trade_notional=config.fixed_trade_notional,
            ))
        common = {"strategy": spec.strategy_id, "layer": spec.layer, "components": "+".join(spec.components), "volume_filter": spec.volume_filter, "regime_filter": spec.regime_filter}
        summary_rows.extend([{**common, "sample": "full", **full_stats}, {**common, "sample": "oos", **oos_stats}])
        full_trades.to_csv(args.output_dir / f"trades_{spec.strategy_id}.csv", index=False)
        oos_trades.to_csv(args.output_dir / f"trades_{spec.strategy_id}_oos.csv", index=False)
        full_equity.to_csv(args.output_dir / f"equity_{spec.strategy_id}.csv", index=False)
        oos_equity.to_csv(args.output_dir / f"equity_{spec.strategy_id}_oos.csv", index=False)
        pd.DataFrame(full_equity.attrs["open_positions"]).to_csv(
            args.output_dir / f"open_positions_{spec.strategy_id}.csv", index=False
        )
        pd.DataFrame(oos_equity.attrs["open_positions"]).to_csv(
            args.output_dir / f"open_positions_{spec.strategy_id}_oos.csv", index=False
        )
        results[spec.strategy_id] = {"full": full_stats, "oos": oos_stats}
    summary = pd.DataFrame(summary_rows)
    summary.to_csv(args.output_dir / "summary.csv", index=False)
    pd.concat(direction_frames, ignore_index=True).to_csv(args.output_dir / "direction_diagnostics.csv", index=False)
    comparison = (
        build_baseline_comparison(summary, baseline_summary)
        if baseline_summary is not None else pd.DataFrame(columns=BASELINE_COMPARISON_COLUMNS)
    )
    comparison.to_csv(args.output_dir / "baseline_comparison.csv", index=False)
    metadata = {
        "run_timestamp_utc": run_timestamp_utc,
        "engine_version": "multi_position_long_short_v6_cci_filter",
        "exit_policy": "fixed_brackets_only",
        "position_model": "independent_lots",
        "entry_trigger": "every_eligible_bar",
        "entry_filter_policy": {
            "cci": {
                "enabled": config.entry_cci_filter_enabled,
                "period": config.cci_period,
                "typical_price": "(high + low + close) / 3",
                "mean_deviation": "mean(abs(window_typical_price - current_window_mean))",
                "scaling_constant": 0.015,
                "long_max": config.cci_long_max,
                "short_min": config.cci_short_min,
                "comparison": "inclusive_state_not_crossover",
                "unavailable_values": "fail_closed_when_enabled",
                "scope": "all_A_B_C_D_entries_not_a_strategy_component",
            },
            "sar": {
                "role": "standalone_and_combination_entry_component",
                "shared_confirmation_enabled": config.entry_sar_confirmation,
            },
        },
        "position_sizing": {
            "mode": "available_cash_fraction" if config.fixed_trade_notional is None else "fixed_notional",
            "basis": "available_cash_before_each_order",
            "fraction": config.trade_cash_fraction,
            "fixed_trade_notional": config.fixed_trade_notional,
            "entry_fee_additional": True,
            "recalculate_after_each_order": True,
        },
        "symbol": args.symbol,
        "position_direction": "long_short" if config.shorts_enabled else "long_only",
        "regime_long_entry_states": list(LONG_ENTRY_REGIMES),
        "regime_short_entry_states": list(LONG_ENTRY_REGIMES) if config.shorts_enabled else [],
        "entry_regime_lag_bars": 1,
        "countertrend_policy": {
            "long_regime": "bear", "short_regime": "bull",
            "volume_multiple": config.countertrend_volume_multiple,
            "direction_confirmation": config.countertrend_direction_confirmation,
            "direction_reference": "previous_close",
        },
        "risk_short_policy": {
            "enabled": config.risk_short_filter_enabled,
            "regime": "risk", "volume_multiple": config.risk_short_volume_multiple,
            "direction_confirmation": True, "direction_reference": "previous_close",
        },
        "baseline_comparison": baseline_info,
        "direction_diagnostics": {
            "file": "direction_diagnostics.csv",
            "accounting": "Closed gross less entry/exit fees; open gross less paid entry fees. Long + short total net reconciles to final equity minus initial cash.",
            "occupancy": "Mean positions, active bars and both-side bars use hourly end-of-bar snapshots, not exact intrabar holding durations. Average locked principal is the mean of actual summed entry notionals by side, not lot count times a fixed size. Cash rejection counts are observed skips, not missed-trade profit estimates.",
        },
        "short_collateral_model": "full_notional_reserved_no_reusable_sale_proceeds",
        "allow_opposite_lots": True,
        "same_open_order_priority": ["long", "short"],
        "data_file": str(args.csv.resolve()),
        "data_sha256": _file_sha256(args.csv),
        "data_start": raw["timestamp"].iloc[0],
        "data_end": raw["timestamp"].iloc[-1],
        "bars": len(raw),
        "history_start": window["history_start"],
        "history_end_exclusive": window["indicator_history_end_exclusive"],
        "trading_start": window["trade_start"],
        "trading_end": data["timestamp"].iloc[-1],
        "trading_end_exclusive": window["trade_end_exclusive"],
        "trade_bars": trade_bars,
        "out_of_sample_start": data["timestamp"].iloc[oos_start],
        "oos_ratio": args.oos_ratio,
        "sample_definitions": {
            "full": "Main trading period only: the latter calendar years after indicator-only history; independent initial cash and no inherited positions.",
            "oos": "Independent empty-portfolio rerun over the final oos_ratio of the main trading period; already-seen historical comparison, not pristine unseen validation.",
        },
        "config": asdict(config),
        "strategy_counts": {**{layer: sum(spec.layer == layer for spec in selected) for layer in ("A", "B", "C", "D")}, "total": len(selected)},
        "assumptions": [
            f"The first {config.indicator_history_years} calendar years are indicator-only history. The following {config.trading_years} calendar years are the main trading period. No history-period fills or positions are inherited; the last completed history candle may supply the known signal for the first trading open.",
            "All 45 strategies are independent comparisons, not a shared-capital portfolio. Each sample starts with its own initial cash and zero positions.",
            "A compares four independent indicator entry states; B compares every exact 2/3/4 conjunction. Every eligible completed trading candle schedules one new independent lot at the next open, including when the same strategy already holds lots; no false-to-true edge is required.",
            f"Common CCI entry filter enabled: {config.entry_cci_filter_enabled}. CCI uses HLC3, a trailing {config.cci_period}-bar mean, the mean absolute deviation of that SAME window about its current mean, and the 0.015 scaling constant. When enabled, every A/B/C/D long requires finite CCI <= {config.cci_long_max:g}; every short requires finite CCI >= {config.cci_short_min:g}. Incomplete, nonfinite and zero-deviation windows reject both directions. These are per-bar states, not threshold crossings; CCI is not a fifth strategy component and does not create exits.",
            f"Other common entry filters: EMA period {config.entry_trend_ema_period} (0 disables), optional legacy SAR confirmation {config.entry_sar_confirmation}, rebound confirmation {config.entry_rebound_confirmation}. These optional gates require longs above EMA/SAR and rising close; shorts below EMA/SAR and falling close when enabled. SAR remains an independent A entry and a component of B/C/D combinations; it is not a shared gate by default. All filters only gate new entries.",
            f"C applies a common {config.volume_period}-hour volume-ratio filter of at least {config.entry_volume_multiple:g} to every A/B entry. C/D differ from base strategies only in entry gating, not lot size or exits.",
            f"Short entries enabled: {config.shorts_enabled}. D is C plus market context: bull/bear/choppy permit both directions; D blocks both directions in risk. A/B/C risk longs are unchanged; risk shorts use the separately configured risk-short gate. Opposite lots may coexist and never force reversal or close each other. Regime changes never close existing lots.",
            f"Risk-background short confirmation enabled: {config.risk_short_filter_enabled}. When enabled, an otherwise eligible risk short additionally requires positive volume mean, volume >= {config.risk_short_volume_multiple:g} times that mean, and close < previous close. This direction check is independent of the countertrend switch. No other background or long-side signal is changed by this gate.",
            "The signal bar uses the preceding completed bar's regime (entry_regime = regime.shift(1)). Indicators, volume and direction confirmation use the signal bar; execution is the next open. This avoids requiring a bear-classification down bar and rebound up bar at the same instant.",
            f"Every A/B/C/D bear-context long or bull-context short additionally requires volume >= {config.countertrend_volume_multiple:g} times the configured rolling volume mean. Direction confirmation is {config.countertrend_direction_confirmation}: long close > previous close, short close < previous close. Trend-aligned entries and both directions in choppy context use normal strategy conditions.",
            f"Bull is MFI>{config.mfi_bull:g} with volume at/above {config.regime_volume_multiple:g}x MA{config.volume_period} and price up/flat; bear is MFI<{config.mfi_bear:g} with the same volume test and price down; MFI {config.mfi_bear:g}-{config.mfi_bull:g} is choppy.",
            f"RSI long entry is <= {config.rsi_entry_oversold:g}; short entry is >= {config.rsi_entry_overbought:g}. MACD, BB and SAR short entries mirror their long conditions; BB shorts use the upper band with the configured buffer.",
            (f"Each order's entry notional is {config.trade_cash_fraction * 100:g}% of available cash immediately before that order, with its entry fee paid additionally. Available cash excludes existing lots' reserved principal, unrealized PnL and reusable short-sale proceeds. Opening-gap settlements occur first; same-open long then short orders each recalculate their size from the latest remaining cash. No borrowing, leverage, arbitrary minimum order amount or fixed lot-count limit is imposed; only nonpositive/unrepresentable or unaffordable orders are skipped."
             if config.fixed_trade_notional is None else
             f"Fixed-notional mode: every lot reserves {config.fixed_trade_notional:g} in principal plus its entry fee from available cash. Insufficient cash skips that order; no borrowing, leverage, automatic resizing or fixed lot-count limit is used."),
            f"Each long lot stops {config.max_stop_loss_pct * 100:g}% below and targets {config.take_profit_pct * 100:g}% above entry; each short stops above and targets below by the same respective percentages. Either closes the entire lot; thresholds are before exit slippage and fees, not guaranteed net returns.",
            "Stops and targets are the only execution exits. SAR, time, regime, hourly account-loss, cooldown, ATR and partial exits are removed. No end-of-data liquidation is performed.",
            "Every short reserves its actual full entry notional as collateral plus entry fees; short-sale proceeds are not reusable cash. A short's marked value is reserved collateral plus quantity*(entry-mark). Long value is quantity*mark. Available cash plus these lot values equals account equity. Simultaneous signals are processed long then short, each subject to the latest remaining available cash.",
            "Open-lot net unrealized PnL includes entry fees but no hypothetical future exit fee/slippage; open lots are exported separately and excluded from closed-trade win-rate statistics. Gross exposure and signed net quantity are not the same as marked settlement value.",
            "Shorts are a fully collateralized synthetic PnL model using spot OHLCV, not an executed OKX derivatives backtest. Funding, borrow fees, spot/perpetual basis, liquidation, exchange margin mechanics and order-size constraints are not modeled. Gap losses can exceed the nominal stop percentage.",
            "Known opening gaps fill at the open; when both stop and target are touched within a candle that opens inside the bracket, the stop is assumed first.",
        ],
        "results": results,
    }
    (args.output_dir / "run_metadata.json").write_text(json.dumps(make_json_safe(metadata), ensure_ascii=False, indent=2), encoding="utf-8")
    display = summary.loc[:, ["strategy", "sample", "final_equity", "total_return_pct", "sharpe_hourly_annualized", "max_drawdown_pct", "round_trips", "long_round_trips", "short_round_trips"]]
    print("\nBacktest summary")
    print(display.to_string(index=False, float_format=lambda value: f"{value:,.4f}"))
    print(f"\nOutputs written to: {args.output_dir.resolve()}")
    if not args.no_excel:
        export_excel_report(
            args.output_dir,
            runtime=excel_runtime,
            copy_dir=None if args.no_excel_copy else args.excel_copy_dir,
        )


if __name__ == "__main__":
    main()
