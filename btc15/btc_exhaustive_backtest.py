"""Exhaustive BTC 15-minute entry-study backtest.

This revision implements the user's clarified experiment design:

* B: every exact 2-, 3-, and 4-indicator conjunction;
* C: every B entry with the same volume-confirmation filter; and
* D: every C entry filtered by bull/bear/choppy regimes. All three permit
  both directions; only risk blocks new D entries.

There are 33 variants: 11 B + 11 C + 11 D, with symmetric long/short entries.
CCI is a shared directional entry filter, not a fifth strategy component.
SAR is a component of B/C/D combinations;
it is not a shared confirmation filter by default.
Bull-market shorts and bear-market longs additionally require the configured
countertrend volume multiple and direction confirmation. Risk-background shorts
additionally require the configured risk-short volume multiple
and a falling close; risk-background longs are unchanged. The prior bar determines market context, the current
bar confirms the signal, and the next open executes it, without look-ahead.
A completed candle that first satisfies an entry condition can open a lot at
the next open. Each strategy waits four intervening candles after a fill. Each lot closes only at its
own configured stop-loss and take-profit bracket. There are no indicator, time, regime or account-risk exits.
Open positions at the end remain open and are valued at the final close.
Each new lot uses the configured fraction (default 3%) of the available cash
immediately before its order, with the entry fee charged additionally.

Signals are known only after a completed 15-minute candle and execute at the next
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

from backtest_indicators import (
    BAR_DELTA, BARS_PER_DAY, BARS_PER_YEAR, DEFAULT_CSV,
    add_indicators,
    load_ohlcv,
)


INDICATORS = ("MACD", "RSI", "BB", "SAR")
STRATEGY_CATALOG_VERSION = "multi_indicator_v1"
ENTRY_TRIGGER = "condition_rising_edge"
ENTRY_COOLDOWN_BARS = 4
MAINTENANCE_MARGIN_RATE = 0.005
LEVERAGE_BY_LAYER = {"B": (1.0, 1.0, 1.0), "C": (1.5, 2.0, 2.5), "D": (2.0, 2.5, 3.0)}
# D 允許雙向交易的背景市況。所有組合的逆勢單另外套用加嚴濾網。
LONG_ENTRY_REGIMES = ("bull", "bear", "choppy")
Side = Literal["long", "short"]
Mode = Literal["trend", "range"]


@dataclass(frozen=True)
class StrategySpec:
    strategy_id: str
    layer: Literal["B", "C", "D"]
    components: tuple[str, ...]
    volume_filter: bool
    regime_filter: bool

    def __post_init__(self) -> None:
        if len(set(self.components)) < 2:
            raise ValueError("入場策略至少需要兩個技術指標。")


@dataclass
class Config:
    """全部策略共用的回測設定。

    33 組 B/C/D 使用同一份指標週期、進場門檻與濾網參數，
    只比較指定的指標組合、C 的量能條件及 D 的市況條件。
    不再提供個別策略參數表。明確 CLI 參數會一致套用到本次全部策略。
    最終共用值與逐策略核對表保存於 run_metadata.json 和
    strategy_configs.csv；執行前會拒絕任何逐策略參數差異。
    """

    # ===== 資金、交易成本與部位 =====
    initial_cash: float = 1_000.0
    fee_rate: float = 0.001
    slippage_rate: float = 0.0002
    # 每次依下單當下可用現金計算；持倉本金及浮盈不算可用現金。
    # 每筆均按當下可用現金比例計算，進場費另扣。
    trade_cash_fraction: float = 0.03
    adaptive_leverage: bool = False  # 桌面啟動器預設開啟。
    leverage: float = 1.0  # 每筆保證金乘上倍數，得到名目部位。
    indicator_history_years: int = 2
    trading_years: int = 0  # Zero trades through the last candle after the initial warm-up.
    shorts_enabled: bool = True  # 多空策略共用同一組參數。

    # ===== 可直接修改的技術指標週期與進場門檻 =====
    # MACD：gap 以價格的 bps 表示；0 代表只要 MACD 高於訊號線即可做多。
    macd_fast: int = 18
    macd_slow: int = 80
    macd_signal: int = 10
    macd_signal_gap_bps: float = 0.4

    # RSI：做多為 RSI <= oversold，做空為 RSI >= overbought。
    rsi_period: int = 2
    rsi_entry_oversold: float = 44.0
    rsi_entry_overbought: float = 79.6

    # 布林通道：buffer 正值要求價格在通道外多走幾個 bps；0 代表碰觸通道。
    bb_period: int = 3
    bb_std: float = 0.6
    bb_entry_buffer_bps: float = 0.0

    # SAR 用於部分多指標組合，依各策略的指標清單判斷。
    psar_step: float = 0.006
    psar_maximum: float = 0.03
    psar_entry_gap_bps: float = 92.0

    # CCI 僅作共用進場濾網，不加入四項指標的組合清單。
    # 採 HLC3、當期視窗平均絕對偏差及 0.015 常數；不要求穿越門檻。
    cci_period: int = 10
    cci_long_max: float = -30.0  # 多單 CCI <= 此值。
    cci_short_min: float = 75.0  # 空單 CCI >= 此值。

    # 成交量與市場狀態（D）。1.0 倍代表成交量至少等於均量。
    volume_period: int = 91
    entry_volume_multiple: float = 0.5
    # 前根背景為熊市做多／牛市做空時，額外要求本根放量與方向確認。
    countertrend_volume_multiple: float = 1.2
    countertrend_direction_confirmation: bool = True
    # risk 是未歸入牛／熊／盤整的背景，並非自動判定熊市。
    # risk 空單保留既有加嚴規則，不改多單及其他背景的原有條件。
    risk_short_filter_enabled: bool = True
    risk_short_volume_multiple: float = 5.0
    mfi_period: int = 2
    mfi_bull: float = 58.7
    mfi_bear: float = 53.5
    regime_volume_multiple: float = 0.75
    regime_up_return_bps: float = 35.0
    regime_down_return_bps: float = 24.8
    flat_return_threshold_bps: float = 45.0

    # ===== 每筆獨立倉位唯一的出場：固定百分比停損／停利 =====
    # 以各筆實際進場價為基準。
    max_stop_loss_pct: float = 0.075
    take_profit_pct: float = 0.05

    # ===== 共用進場品質濾網；不改變任何出場規則 =====
    entry_cci_filter_enabled: bool = True  # CCI 共用濾網；不決定出場。


# 本區只有一份可編輯預設；明確 CLI 覆寫也一致套用到全部選定策略。
DEFAULT_CONFIG = Config()


def validate_uniform_strategy_configs(config: Config, strategy_configs: dict[str, Config]) -> None:
    """Fail before preparing data or saving results if a strategy differs."""
    shared = asdict(config)
    for strategy_id, actual in strategy_configs.items():
        differences = [field for field, value in asdict(actual).items() if shared.get(field) != value]
        if differences or set(asdict(actual)) != set(shared):
            raise ValueError(
                f"研究要求所有策略共用相同參數；{strategy_id} 存在個別差異："
                + ", ".join(differences)
            )


def strategy_entry_policy(config: Config) -> dict[str, Any]:
    """Saved descriptive policy; strategy_configs owns the authoritative values."""
    return {
        "cci": {"enabled": config.entry_cci_filter_enabled, "period": config.cci_period,
                "long_max": config.cci_long_max, "short_min": config.cci_short_min},
        "sar": {"shared_confirmation_enabled": False,
                "step": config.psar_step, "maximum": config.psar_maximum, "entry_gap_bps": config.psar_entry_gap_bps},
        "volume": {"period": config.volume_period, "entry_multiple": config.entry_volume_multiple},
        "countertrend": {"volume_multiple": config.countertrend_volume_multiple,
                         "direction_confirmation": config.countertrend_direction_confirmation},
        "risk_short": {"enabled": config.risk_short_filter_enabled, "volume_multiple": config.risk_short_volume_multiple},
        "regime": {"mfi_period": config.mfi_period, "mfi_bull": config.mfi_bull, "mfi_bear": config.mfi_bear,
                   "volume_multiple": config.regime_volume_multiple, "up_return_bps": config.regime_up_return_bps,
                   "down_return_bps": config.regime_down_return_bps, "flat_threshold_bps": config.flat_return_threshold_bps},
    }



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
    leverage: float = 1.0
    liquidation_price: float | None = None

    @property
    def margin(self) -> float:
        return self.qty * self.avg_entry / self.leverage


@dataclass
class PendingAction:
    side: Side
    mode: Mode = "trend"
    entry_regime: str = "unknown"
    is_countertrend: bool = False


def build_strategy_specs() -> list[StrategySpec]:
    """Build the 2-, 3- and 4-indicator variants in each entry layer."""
    components = [subset for count in range(2, len(INDICATORS) + 1)
                  for subset in combinations(INDICATORS, count)]
    layers = (
        ("B", "", False, False),
        ("C", "_VOL", True, False),
        ("D", "_VOL_REGIME", True, True),
    )
    return [
        StrategySpec(f"{layer}_{'_'.join(subset)}{suffix}", layer, subset, volume, regime)
        for layer, suffix, volume, regime in layers
        for subset in components
    ]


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

    df = add_indicators(raw, config)
    df["cci"] = calculate_cci(df, config.cci_period)

    # Compute indicator states before deriving the complete entry signal.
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
    price_up = df["return_bar"] > config.regime_up_return_bps / 10_000.0
    price_down = df["return_bar"] < -config.regime_down_return_bps / 10_000.0
    flat = df["return_bar"].abs() <= config.flat_return_threshold_bps / 10_000.0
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
    previous_close = df["close"].shift(1)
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
    for name in ("entry_cci_filter_enabled", "shorts_enabled", "adaptive_leverage",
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
        "volume_period": config.volume_period,
        "indicator_history_years": config.indicator_history_years,
    }
    for name, value in positive_periods.items():
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{name} 必須是正整數。")
    if isinstance(config.trading_years, bool) or not isinstance(config.trading_years, int) or config.trading_years < 0:
        raise ValueError("trading_years 必須是非負整數。")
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
    if (isinstance(config.trade_cash_fraction, bool)
            or not isinstance(config.trade_cash_fraction, (int, float))
            or not math.isfinite(config.trade_cash_fraction)
            or not 0 < config.trade_cash_fraction <= 1):
        raise ValueError("trade_cash_fraction 必須是 0 到 1 之間的有限比例（不含 0）；0.03 代表 3%。")
    if (isinstance(config.leverage, bool) or not isinstance(config.leverage, (int, float))
            or not 1 <= config.leverage <= 10):
        raise ValueError("槓桿倍數必須介於 1 與 10。")
    max_leverage = max(LEVERAGE_BY_LAYER["D"]) if config.adaptive_leverage else config.leverage
    if config.trade_cash_fraction * (1.0 + max_leverage * config.fee_rate) > 1.0:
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

    Each lot contributes its reserved margin plus its mark-to-market PnL.
    """
    positions = [] if position is None else position if isinstance(position, list) else [position]
    return cash + sum(lot.margin + lot_unrealized_pnl(lot, mark_price) for lot in positions)


def lot_unrealized_pnl(position: Position, mark_price: float) -> float:
    direction = 1.0 if position.side == "long" else -1.0
    return direction * position.qty * (mark_price - position.avg_entry)


def leverage_for_entry(spec: StrategySpec, side: Side, regime: str, config: Config) -> float:
    if not config.adaptive_leverage:
        return config.leverage
    leverage = LEVERAGE_BY_LAYER[spec.layer][len(spec.components) - 2]
    aligned = (side == "long" and regime == "bull") or (side == "short" and regime == "bear")
    return leverage - 0.5 if spec.layer == "D" and not aligned else leverage


def open_position(
    raw_open: float,
    timestamp: pd.Timestamp,
    index: int,
    position_id: int,
    action: PendingAction,
    equity: float,
    config: Config,
    *,
    leverage: float | None = None,
) -> tuple[Position | None, float]:
    leverage = config.leverage if leverage is None else leverage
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
    notional = equity * config.trade_cash_fraction * leverage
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
    debit = filled_notional / leverage + entry_fee
    if (not math.isfinite(debit) or debit <= 0 or debit > equity
            or equity - debit >= equity):
        return None, 0.0
    direction = 1.0 if action.side == "long" else -1.0
    stop_price = fill * (1.0 - direction * config.max_stop_loss_pct)
    liquidation_price = None
    if leverage > 1:
        maintenance = MAINTENANCE_MARGIN_RATE + config.fee_rate
        liquidation_price = fill * (1 - direction / leverage) / (1 - direction * maintenance)
    return Position(position_id, action.side, qty, fill, entry_fee, timestamp, index,
                    stop_price, action.mode, action.entry_regime, action.is_countertrend,
                    leverage, liquidation_price), entry_fee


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
    margin = quantity * position.avg_entry / position.leverage
    proceeds = margin + gross_pnl - exit_fee
    shortfall = max(0.0, -proceeds) if position.leverage > 1 else 0.0
    gross_pnl += shortfall
    net_pnl = gross_pnl - entry_fee - exit_fee
    cash += proceeds + shortfall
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
            "initial_margin": margin,
            "leverage": position.leverage,
            "liquidation_shortfall": shortfall,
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
    liquidation = position.liquidation_price
    if liquidation is not None:
        if direction * (open_price - liquidation) <= 0:
            return open_price, "liquidation"
        if direction * (liquidation - position.stop_price) >= 0:
            adverse = low if position.side == "long" else high
            if not opening_only and direction * (adverse - liquidation) <= 0:
                return liquidation, "liquidation"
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

    Return the two condition states and their rising edges. The entry engine
    consumes the rising edges of the complete conditions.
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
    """Independent long/short lots, per-lot margin reservation and bracket exits.

    Existing opening-gap settlements can finance a new opening order; future
    intrabar proceeds cannot. At an eligible open, long gets first priority.
    A successful fill starts the shared long/short cooldown for this strategy.
    """
    warmup = max(config.macd_slow + config.macd_signal, config.rsi_period,
                 config.bb_period, 3, config.mfi_period, config.volume_period,
                 config.cci_period if config.entry_cci_filter_enabled else 0)
    start_index = max(start_index, warmup)
    if start_index >= len(data) - 1:
        raise ValueError("The selected test period is too short after indicator warm-up.")
    arrays = {name: data[name].to_numpy(dtype=float) for name in ("open", "high", "low", "close")}
    timestamps = data["timestamp"].to_numpy()
    regimes = data["regime"].to_numpy(dtype=object)
    _, _, long_edge, short_edge = build_entry_arrays(data, spec, config)
    entry_regimes = data["entry_regime"].to_numpy(dtype=object)
    cash = float(config.initial_cash)
    positions: list[Position] = []
    next_entry_index = start_index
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
        for side, entry_due in (("long", long_edge[index - 1]), ("short", short_edge[index - 1])):
            if not entry_due or index < next_entry_index:
                continue
            entry_attempts[side] += 1
            countertrend = (side == "long" and signal_regime == "bear") or (side == "short" and signal_regime == "bull")
            action = PendingAction(
                side=side,
                mode="range" if signal_regime == "choppy" else "trend",
                entry_regime=signal_regime, is_countertrend=countertrend,
            )
            leverage = leverage_for_entry(spec, side, signal_regime, config)
            lot, fee = open_position(open_price, timestamp, index, next_position_id, action, cash, config,
                                     leverage=leverage)
            if lot is None:
                rejected_cash += 1
                cash_rejections[side] += 1
            else:
                cash -= lot.margin + fee
                if -1e-10 < cash < 0:
                    cash = 0.0
                positions.append(lot)
                next_entry_index = index + ENTRY_COOLDOWN_BARS + 1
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
        locked = sum(lot.margin for lot in positions)
        long_entry_notional_locked = sum(lot.margin for lot in long_lots)
        short_collateral = sum(lot.margin for lot in short_lots)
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
            "long_position_value": (long_qty * close if config.leverage == 1 and not config.adaptive_leverage else
                                    long_entry_notional_locked + sum(lot_unrealized_pnl(lot, close) for lot in long_lots)),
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
    trade_columns = ["strategy", "position_id", "side", "entry_time", "exit_time",
                     "entry_price", "exit_price", "quantity", "notional_at_entry", "initial_margin", "leverage", "liquidation_shortfall",
                     "gross_pnl", "entry_fee", "exit_fee", "net_pnl", "exit_reason",
                     "holding_hours", "mode", "entry_regime", "is_countertrend"]
    equity = pd.DataFrame(rows)
    mark = float(arrays["close"][-1])
    open_rows = [{
        "strategy": spec.strategy_id, "position_id": lot.position_id, "side": lot.side,
        "entry_time": lot.opened_at, "entry_price": lot.avg_entry, "quantity": lot.qty,
        "notional_at_entry": lot.qty * lot.avg_entry, "initial_margin": lot.margin, "leverage": lot.leverage, "liquidation_price": lot.liquidation_price, "stop_price": lot.stop_price,
        "take_profit_price": lot.avg_entry * (1.0 + (1.0 if lot.side == "long" else -1.0) * config.take_profit_pct),
        "mark_price": mark, "entry_fee": lot.entry_fees,
        "unrealized_gross_pnl": lot_unrealized_pnl(lot, mark),
        "unrealized_pnl": lot_unrealized_pnl(lot, mark) - lot.entry_fees,
        "entry_regime": lot.entry_regime, "is_countertrend": lot.is_countertrend,
    } for lot in positions]
    open_columns = ["strategy", "position_id", "side", "entry_time", "entry_price",
                    "quantity", "notional_at_entry", "initial_margin", "leverage", "liquidation_price", "stop_price", "take_profit_price",
                    "mark_price", "entry_fee", "unrealized_gross_pnl", "unrealized_pnl",
                    "entry_regime", "is_countertrend"]
    equity.attrs["open_positions"] = pd.DataFrame(open_rows, columns=open_columns)
    return pd.DataFrame(records, columns=trade_columns), equity


def metrics(trades: pd.DataFrame, equity: pd.DataFrame, initial_cash: float) -> dict[str, float | int]:
    # Include opening fees/first-bar PnL in returns and the initial equity peak.
    values = pd.Series(equity["equity"].to_numpy(dtype=float))
    returns = pd.Series(np.concatenate(([initial_cash], values.to_numpy()))).pct_change().iloc[1:]
    final_equity = float(values.iloc[-1])
    elapsed = (pd.Timestamp(equity["timestamp"].iloc[-1]) + BAR_DELTA - pd.Timestamp(equity["timestamp"].iloc[0])).total_seconds()
    years = max(elapsed / (365.25 * 24 * 3600), 1.0 / BARS_PER_YEAR)
    drawdown = values / values.cummax().clip(lower=initial_cash) - 1.0
    sharpe = float(np.sqrt(BARS_PER_YEAR) * returns.mean() / returns.std(ddof=0)) if len(returns) > 1 and returns.std(ddof=0) > 0 else np.nan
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
        "sharpe_bar_annualized": sharpe,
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




def ensure_excel_runtime() -> Path:
    """Validate the bundled, redistributable Python Excel writer."""
    from excel_report import validate_xlsx_runtime
    validate_xlsx_runtime()
    return Path(sys.executable)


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
    *,
    trade_report: tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]] | None = None,
) -> Path:
    """Export Excel plus a Downloads copy by default; None disables the copy."""

    source_dir = Path(output_dir).resolve()
    from excel_report import build_excel_report
    taipei = timezone(timedelta(hours=8), name="Asia/Taipei")
    stamp = datetime.now(taipei).strftime("%Y%m%d_%H%M%S_%f")
    prefix = "backtest_report" if trade_report is None else "BTC_15分鐘回測交易明細"
    output_path = source_dir / f"{prefix}_{stamp}.xlsx"
    # Microsecond names are unique in normal use; also protect against an existing file.
    suffix = 1
    while output_path.exists():
        output_path = source_dir / f"{prefix}_{stamp}_{suffix}.xlsx"
        suffix += 1
    print("\nExporting Excel report...")
    try:
        if trade_report is None:
            build_excel_report(source_dir, output_path)
        else:
            from trade_report import build_trade_workbook

            draft = output_path.with_suffix(".partial.xlsx")
            try:
                build_trade_workbook(draft, *trade_report)
                draft.replace(output_path)
            finally:
                draft.unlink(missing_ok=True)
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

    The default starts trading immediately after the initial history.
    A positive trading_years retains the optional trailing-window mode.
    """
    if "timestamp" not in data or len(data) < 2:
        raise ValueError("回測至少需要兩根含 timestamp 的 15 分鐘 K 線。")
    timestamps = pd.DatetimeIndex(pd.to_datetime(data["timestamp"], utc=True, errors="raise"))
    if timestamps.hasnans or not timestamps.is_monotonic_increasing or not timestamps.is_unique:
        raise ValueError("timestamp 必須有效、嚴格遞增且不可重複。")
    for name in ("indicator_history_years", "trading_years"):
        value = getattr(config, name)
        minimum = 1 if name == "indicator_history_years" else 0
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ValueError(f"{name} 必須是至少 {minimum} 的整數（日曆年）。")
    history_start = timestamps[0]
    trade_end = timestamps[-1] + BAR_DELTA
    if config.trading_years:
        trade_start = trade_end - pd.DateOffset(years=config.trading_years)
        earliest_required = trade_start - pd.DateOffset(years=config.indicator_history_years)
    else:
        trade_start = history_start + pd.DateOffset(years=config.indicator_history_years)
        earliest_required = history_start
    if history_start > earliest_required:
        raise ValueError(
            f"歷史資料不足：至少需要指標歷史 {config.indicator_history_years} 年＋交易 "
            f"{config.trading_years} 年，至 {trade_end.isoformat()}（不含）；"
            f"目前最後 K 線為 {timestamps[-1].isoformat()}。"
        )
    start_index = int(timestamps.searchsorted(trade_start, side="left"))
    end_index = int(timestamps.searchsorted(trade_end, side="left"))
    if end_index - start_index < 2:
        raise ValueError("主要交易區間至少需要兩根 15 分鐘 K 線。")
    return {
        "history_start": history_start,
        "indicator_history_end_exclusive": trade_start,
        "trade_start": trade_start,
        "trade_end_exclusive": trade_end,
        "trade_start_index": start_index,
        "trade_end_index_exclusive": end_index,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BTC 15m multi-indicator B/C/D backtest")
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--output-dir", type=Path, default=Path("btc_exhaustive_outputs"))
    parser.add_argument("--strategy", default="all", help="One exact strategy id, or all")
    parser.add_argument("--skip-tail", action="store_true", help="只跑完整交易期。")
    parser.add_argument("--oos-ratio", type=float, default=0.30, help="後段交易期間末端的獨立對照比例；非未見資料驗證")
    parser.add_argument("--indicator-history-years", type=int, help="交易前僅計算指標的日曆年數；預設 2")
    parser.add_argument("--trading-years", type=int, help="主要交易的日曆年數；0 表示暖機後全部資料，預設 0")
    parser.add_argument("--baseline-dir", type=Path, help="同資料／期間／既有設定的舊回測目錄；匯出本次與基準的報酬、回撤差異")
    parser.add_argument("--no-excel", action="store_true", help="當次只輸出 CSV／JSON，停用自動 Excel 報告")
    excel_copy = parser.add_mutually_exclusive_group()
    excel_copy.add_argument("--excel-copy-dir", type=Path, default=Path.home() / "Downloads", help="Excel 副本資料夾；預設為使用者 Downloads（下載）資料夾")
    excel_copy.add_argument("--no-excel-copy", action="store_true", help="當次不存 Excel 副本；仍會自動匯出原始 Excel")

    money = parser.add_argument_group("資金、成本與部位（省略時使用 Config 的可編輯預設值）")
    money.add_argument("--initial-cash", type=float, help="初始資金")
    money.add_argument("--trade-cash-fraction", type=float, help="每筆使用當下可用現金的比例；0.03 代表 3%%，進場費另扣")
    money.add_argument("--adaptive-leverage", action=argparse.BooleanOptionalAction, default=None,
                       help="按策略、指標數與市況決定每筆槓桿")
    money.add_argument("--leverage", type=float, help="逐筆隔離保證金模擬倍數，1 至 10")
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
    indicators.add_argument("--entry-cci-filter", dest="entry_cci_filter_enabled", action=argparse.BooleanOptionalAction, default=None, help="共用 CCI 濾網，預設啟用；不是第五個組合指標，不決定出場")
    indicators.add_argument("--countertrend-volume-multiple", type=float, help="熊市多單／牛市空單額外所需成交量倍數")
    indicators.add_argument("--countertrend-direction-confirmation", action=argparse.BooleanOptionalAction, default=None,
                            help="逆勢額外方向確認：多單收盤高於前收，空單低於前收；預設啟用")
    indicators.add_argument("--risk-short-filter", dest="risk_short_filter_enabled", action=argparse.BooleanOptionalAction, default=None,
                            help="risk背景空單加嚴：量須達設定倍數且收盤低於前收；--no-risk-short-filter僅停用此項濾網，不還原其他舊版設定")
    indicators.add_argument("--risk-short-volume-multiple", type=float, help="risk背景空單量／均量下限；方向確認固定啟用")

    exits = parser.add_argument_group("唯一出場：各筆固定百分比停損／停利")
    exits.add_argument("--max-stop-loss-pct", type=float, help="各筆不利方向固定停損比例，0.05=5%%；多單下跌、空單上漲")
    exits.add_argument("--take-profit-pct", type=float, help="各筆有利方向固定停利比例，0.05=5%%；多單上漲、空單下跌，全部平倉")
    return parser.parse_args()


def explicit_config_overrides(args: argparse.Namespace) -> dict[str, Any]:
    """Normalize only CLI fields explicitly supplied by the caller."""

    direct_fields = (
        "initial_cash",
        "leverage",
        "adaptive_leverage",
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
        "entry_cci_filter_enabled",
        "max_stop_loss_pct",
        "take_profit_pct",
    )
    overrides = {name: getattr(args, name) for name in direct_fields if getattr(args, name) is not None}
    trade_cash_fraction = getattr(args, "trade_cash_fraction", None)
    if trade_cash_fraction is not None:
        overrides["trade_cash_fraction"] = trade_cash_fraction
    if args.volume_entry_multiple is not None:
        overrides["entry_volume_multiple"] = args.volume_entry_multiple
    if args.fee_bps is not None:
        overrides["fee_rate"] = args.fee_bps / 10_000.0
    if args.slippage_bps is not None:
        overrides["slippage_rate"] = args.slippage_bps / 10_000.0
    return overrides


def config_from_args(args: argparse.Namespace) -> Config:
    """Apply explicit CLI values once to the single shared configuration."""
    config = replace(DEFAULT_CONFIG, **explicit_config_overrides(args))
    validate_config(config)
    return config


def load_comparison_baseline(
    baseline_dir: Path, output_dir: Path, config: Config, *, symbol: str,
    csv_path: Path, trading_start: pd.Timestamp, trading_end: pd.Timestamp,
    oos_start: pd.Timestamp | None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Check common data/execution semantics, explicitly recording allowed changes."""
    baseline_dir = baseline_dir.resolve()
    if baseline_dir == output_dir.resolve():
        raise ValueError("基準與本次輸出目錄不可相同，避免覆寫基準結果。")
    metadata_path = baseline_dir / "run_metadata.json"
    summary_path = baseline_dir / "summary.csv"
    baseline = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
    if any(values != baseline.get("config", {}) for values in baseline.get("strategy_configs", {}).values()):
        raise ValueError("基準包含個別策略配置，不符合全部策略共用參數的研究設計；請使用共用設定基準。")
    mismatches = []
    for name, expected in (("trading_start", trading_start),
                           ("trading_end_exclusive", trading_end),
                           ("out_of_sample_start", oos_start)):
        if expected is not None and pd.Timestamp(baseline.get(name)) != pd.Timestamp(expected):
            mismatches.append(name)
    if baseline.get("symbol") != symbol:
        mismatches.append("symbol")
    # Equal indicator settings are not enough if execution/accounting differs.
    semantic_fields = {
        "entry_regime_lag_bars": 1,
        "exit_policy": "fixed_brackets_only",
        "position_model": "independent_lots",
        "entry_trigger": ENTRY_TRIGGER,
        "entry_cooldown_bars": ENTRY_COOLDOWN_BARS,
        "short_collateral_model": ("full_notional_reserved_no_reusable_sale_proceeds" if config.leverage == 1
                                   else "per_lot_isolated_margin"),
        "allow_opposite_lots": True,
        "same_open_order_priority": ["long", "short"],
    }
    for name, expected in semantic_fields.items():
        if baseline.get(name) != expected:
            mismatches.append(name)
    previous_config = dict(baseline.get("config", {}))
    previous_config.setdefault("leverage", 1.0)
    previous_config.setdefault("adaptive_leverage", False)
    # A historical baseline may contain settings removed from the current
    # research design. Accept only their inactive values; an old run which
    # enabled an extra gate or fixed-size orders has different entry semantics.
    retired_inactive_values = {
        "fixed_trade_notional": None,
        "entry_trend_ema_period": 0,
        "entry_sar_confirmation": False,
        "entry_rebound_confirmation": False,
    }
    retired_config_fields = {}
    for name, inactive in retired_inactive_values.items():
        if name in previous_config:
            old_value = previous_config.pop(name)
            retired_config_fields[name] = old_value
            if old_value != inactive:
                mismatches.append(f"config.{name}（基準曾啟用已移除功能）")
    if "atr_period" in previous_config:
        old_atr = previous_config.pop("atr_period")
        retired_config_fields["atr_period"] = old_atr
        # ATR affected no trading decision, but an unusually long historical
        # period could have postponed execution through the warm-up guard.
        history_bars = baseline.get("bars", 0) - baseline.get("trade_bars", 0)
        if (isinstance(old_atr, bool) or not isinstance(old_atr, int)
                or old_atr <= 0 or old_atr > history_bars):
            mismatches.append("config.atr_period（無法確認舊ATR未延後交易起點）")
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
                       "trade_cash_fraction", *legacy_cci_defaults,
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
        "baseline_retired_inactive_fields": retired_config_fields,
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
    config = config_from_args(args)
    if (config.leverage > 1 or config.adaptive_leverage) and not args.skip_tail:
        raise ValueError("槓桿模擬請使用完整區間模式（--skip-tail）。")
    specs = build_strategy_specs()
    catalog = {spec.strategy_id: spec for spec in specs}
    if args.strategy != "all" and args.strategy not in catalog:
        raise ValueError(f"Unknown strategy. Choose all or one of: {', '.join(catalog)}")
    selected = specs if args.strategy == "all" else [catalog[args.strategy]]
    # All selected strategies reference one Config; no per-strategy resolver exists.
    strategy_configs = {spec.strategy_id: config for spec in selected}
    validate_uniform_strategy_configs(config, strategy_configs)
    strategy_config_presets = {}
    strategy_config_sources = {spec.strategy_id: "shared_fallback" for spec in selected}
    strategy_config_overrides = {spec.strategy_id: {} for spec in selected}
    cli_fields = sorted(explicit_config_overrides(args))
    strategy_config_policy = {
        "enabled": False,
        "uniform_parameters": True,
        "unique_config_count": 1,
        "precedence": "shared Config -> explicit CLI (uniform across selected strategies)",
        "explicit_cli_fields": cli_fields,
        "selected_preset_count": 0,
        "selected_strategy_count": len(selected),
        "actual_config_file": "strategy_configs.csv",
        "config_semantics": "config is the one shared effective configuration; every strategy_configs row must equal it.",
        "preset_semantics": "Strategy-specific presets and overrides are removed; maps stay empty for saved-report compatibility.",
    }
    run_timestamp_utc = datetime.now(timezone.utc).isoformat()
    if args.no_excel:
        print("已明確指定 --no-excel：本次停用 Excel 匯出與下載副本，只保存 CSV／JSON。")
        excel_runtime = None
    else:
        excel_runtime = ensure_excel_runtime()
    detailed_excel = args.skip_tail and not args.no_excel
    report_input_hash = None
    if detailed_excel:
        from trade_report import describe_trade_results

        report_input_hash = _file_sha256(args.csv)
    raw = load_ohlcv(args.csv)
    window = resolve_trade_window(raw, config)
    raw = raw.iloc[:window["trade_end_index_exclusive"]].reset_index(drop=True)
    # All loaded history contributes causally to indicators; the configured
    # trading years contribute fills, positions and reported performance. The last
    # completed history candle may supply the first trading-open signal.
    # Indicators and entry gates use the same shared Config for every strategy;
    # only each strategy's declared components and C/D gates differ.
    data = raw
    trade_start = window["trade_start_index"]
    trade_bars = len(data) - trade_start
    samples = {"full": trade_start}
    oos_start = None
    if not args.skip_tail:
        oos_start = trade_start + int(trade_bars * (1.0 - args.oos_ratio))
        if len(data) - oos_start < 2:
            raise ValueError("--oos-ratio 對照期間至少需要兩根交易 K 線。")
        samples["oos"] = oos_start
    baseline_summary = None
    baseline_info = None
    if args.baseline_dir is not None:
        baseline_summary, baseline_info = load_comparison_baseline(
            args.baseline_dir, args.output_dir, config, symbol=args.symbol,
            csv_path=args.csv, trading_start=window["trade_start"],
            trading_end=window["trade_end_exclusive"],
            oos_start=None if oos_start is None else data["timestamp"].iloc[oos_start],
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
    leverage_label = "adaptive 1–3x" if config.adaptive_leverage else f"fixed {config.leverage:g}x"
    print(f"Per-lot margin: {config.trade_cash_fraction * 100:g}% of available cash; leverage {leverage_label}; fees on notional.")
    print(f"Shared parameters: all {len(selected)} selected strategies use one identical Config; strategy-specific overrides are disabled.")
    print(
        f"Shared CCI entry filter (identical across all selected strategies): {config.entry_cci_filter_enabled}; period {config.cci_period}, "
        f"long <= {config.cci_long_max:g}, short >= {config.cci_short_min:g}. "
        "SAR participates in multi-indicator combinations where selected."
    )
    # Recheck immediately before the first output write as an explicit research invariant.
    validate_uniform_strategy_configs(config, strategy_configs)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    catalog_frame = pd.DataFrame([{
        "strategy": spec.strategy_id,
        "layer": spec.layer,
        "components": "+".join(spec.components),
        "volume_filter": spec.volume_filter,
        "regime_filter": spec.regime_filter,
    } for spec in selected])
    catalog_frame.to_csv(args.output_dir / "strategy_catalog.csv", index=False)
    pd.DataFrame([{
        "strategy": spec.strategy_id,
        "config_source": strategy_config_sources[spec.strategy_id],
        "preset_fields": "|".join(sorted(strategy_config_presets.get(spec.strategy_id, {}))),
        "explicit_cli_fields": "|".join(cli_fields),
        **asdict(strategy_configs[spec.strategy_id]),
    } for spec in selected]).to_csv(args.output_dir / "strategy_configs.csv", index=False)
    summary_rows: list[dict[str, Any]] = []
    direction_frames: list[pd.DataFrame] = []
    trade_descriptions: list[dict[str, Any]] = []
    results: dict[str, Any] = {}
    prepared_data_cache: dict[str, pd.DataFrame] = {}
    for number, spec in enumerate(selected, start=1):
        print(f"[{number}/{len(selected)}] {spec.strategy_id}")
        strategy_config = strategy_configs[spec.strategy_id]
        prepared_key = json.dumps(asdict(strategy_config), sort_keys=True)
        if prepared_key not in prepared_data_cache:
            prepared_data_cache[prepared_key] = prepare_data(raw, strategy_config)
        strategy_data = prepared_data_cache[prepared_key]
        results[spec.strategy_id] = {}
        common = {"strategy": spec.strategy_id, "layer": spec.layer,
                  "components": "+".join(spec.components), "volume_filter": spec.volume_filter,
                  "regime_filter": spec.regime_filter}
        for sample, start_index in samples.items():
            trades, equity = run_backtest(strategy_data, spec, strategy_config, start_index)
            stats = metrics(trades, equity, strategy_config.initial_cash)
            results[spec.strategy_id][sample] = stats
            summary_row = {**common, "sample": sample, **stats}
            summary_rows.append(summary_row)
            direction_frames.append(build_direction_diagnostics(
                trades, equity, strategy_id=spec.strategy_id, sample=sample,
            ))
            if detailed_excel:
                trade_descriptions.append(describe_trade_results(trades, equity, summary_row, strategy_config))
            suffix = "" if sample == "full" else "_oos"
            trades.to_csv(args.output_dir / f"trades_{spec.strategy_id}{suffix}.csv", index=False)
            equity.to_csv(args.output_dir / f"equity_{spec.strategy_id}{suffix}.csv", index=False)
            pd.DataFrame(equity.attrs["open_positions"]).to_csv(
                args.output_dir / f"open_positions_{spec.strategy_id}{suffix}.csv", index=False
            )
    summary = pd.DataFrame(summary_rows)
    summary.to_csv(args.output_dir / "summary.csv", index=False)
    direction_summary = pd.concat(direction_frames, ignore_index=True)
    direction_summary.to_csv(args.output_dir / "direction_diagnostics.csv", index=False)
    comparison = (
        build_baseline_comparison(summary, baseline_summary)
        if baseline_summary is not None else pd.DataFrame(columns=BASELINE_COMPARISON_COLUMNS)
    )
    comparison.to_csv(args.output_dir / "baseline_comparison.csv", index=False)
    metadata = {
        "run_timestamp_utc": run_timestamp_utc,
        "engine_version": "multi_position_long_short_v6_cci_filter",
        "config_schema": "active_shared_config_v1",
        "exit_policy": "fixed_brackets_only",
        "position_model": "independent_lots",
        "entry_trigger": ENTRY_TRIGGER,
        "entry_cooldown_bars": ENTRY_COOLDOWN_BARS,
        "entry_filter_policy": {
            "scope": "all_selected_strategies_shared_parameters",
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
                "role": "multi_indicator_entry_component",
                "shared_confirmation_enabled": False,
            },
        },
        "position_sizing": {
            "mode": "available_cash_fraction",
            "basis": "available_cash_before_each_order",
            "fraction": config.trade_cash_fraction,
            "entry_fee_additional": True,
            "recalculate_after_each_order": True,
        },
        "symbol": args.symbol,
        "leverage_model": {"leverage": config.leverage, "adaptive": config.adaptive_leverage,
                           "tiers_by_indicator_count_2_to_4": LEVERAGE_BY_LAYER if config.adaptive_leverage else None,
                           "d_non_aligned_discount": 0.5 if config.adaptive_leverage else None,
                           "maintenance_margin_rate": MAINTENANCE_MARGIN_RATE,
                           "price_proxy": "spot_ohlcv", "funding_included": False},
        "position_direction": "long_short" if config.shorts_enabled else "long_only",
        "regime_long_entry_states": list(LONG_ENTRY_REGIMES),
        "regime_short_entry_states": list(LONG_ENTRY_REGIMES) if config.shorts_enabled else [],
        "entry_regime_lag_bars": 1,
        "countertrend_policy": {
            "configuration_scope": "all_selected_strategies_shared_parameters",
            "long_regime": "bear", "short_regime": "bull",
            "volume_multiple": config.countertrend_volume_multiple,
            "direction_confirmation": config.countertrend_direction_confirmation,
            "direction_reference": "previous_close",
        },
        "risk_short_policy": {
            "configuration_scope": "all_selected_strategies_shared_parameters",
            "enabled": config.risk_short_filter_enabled,
            "regime": "risk", "volume_multiple": config.risk_short_volume_multiple,
            "direction_confirmation": True, "direction_reference": "previous_close",
        },
        "baseline_comparison": baseline_info,
        "direction_diagnostics": {
            "file": "direction_diagnostics.csv",
            "accounting": "Closed gross less entry/exit fees; open gross less paid entry fees. Long + short total net reconciles to final equity minus initial cash.",
            "occupancy": "Mean positions, active bars and both-side bars use 15-minute end-of-bar snapshots, not exact intrabar holding durations. Average locked principal is the mean of actual summed entry notionals by side, not lot count times a fixed size. Cash rejection counts are observed skips, not missed-trade profit estimates.",
        },
        "short_collateral_model": ("full_notional_reserved_no_reusable_sale_proceeds" if config.leverage == 1
                                   else "per_lot_isolated_margin"),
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
        "timeframe": "15m",
        "trade_bars": trade_bars,
        "out_of_sample_start": None if oos_start is None else data["timestamp"].iloc[oos_start],
        "oos_ratio": None if oos_start is None else args.oos_ratio,
        "sample_definitions": {
            "full": "Main trading period only: the latter calendar years after indicator-only history; independent initial cash and no inherited positions.",
            **({"oos": "Independent empty-portfolio rerun over the final oos_ratio of the main trading period."}
               if oos_start is not None else {}),
        },
        "config": asdict(config),
        "strategy_configs": {sid: asdict(actual) for sid, actual in strategy_configs.items()},
        "strategy_config_sources": strategy_config_sources,
        "strategy_config_overrides": strategy_config_overrides,
        "strategy_config_presets": strategy_config_presets,
        "strategy_config_policy": strategy_config_policy,
        "strategy_entry_filter_policies": {sid: strategy_entry_policy(actual) for sid, actual in strategy_configs.items()},
        "strategy_catalog_version": STRATEGY_CATALOG_VERSION,
        "strategy_counts": {**{layer: sum(spec.layer == layer for spec in selected) for layer in ("B", "C", "D")}, "total": len(selected)},
        "assumptions": [
            "One shared Config, then explicit CLI fields, is used identically by every selected strategy. Strategy-specific presets and overrides are removed. metadata.config is authoritative; every strategy_configs and strategy_configs.csv row must equal it, and the invariant is checked before data preparation and output writes.",
            f"All {len(selected)} selected strategies use exactly the same indicator periods, thresholds and entry-filter settings. Only the declared indicator components and the C/D layer gates differ; there are zero strategy-specific presets.",
            f"The first {config.indicator_history_years} calendar years are indicator-only history. Trading starts at {window['trade_start'].isoformat()} and ends before {window['trade_end_exclusive'].isoformat()}. No history-period fills or positions are inherited; the last completed history candle may supply the known signal for the first trading open.",
            "Selected strategies are independent comparisons, not a shared-capital portfolio. Each sample starts with its own initial cash and zero positions.",
            "B compares every exact 2/3/4-indicator conjunction. A false-to-true entry condition on a completed candle can execute at the next open. After a fill, four intervening 15-minute candles block new entries in both directions for that strategy.",
            "CCI uses HLC3, each strategy's cci_period-bar mean, the mean absolute deviation of that SAME window about its current mean, and the 0.015 scaling constant. When enabled for that strategy, longs require finite CCI <= its cci_long_max and shorts require finite CCI >= its cci_short_min. Actual values are saved in strategy_configs and strategy_entry_filter_policies. Incomplete, nonfinite and zero-deviation windows reject both directions. These are per-bar states, not threshold crossings; CCI is not a fifth strategy component and does not create exits.",
            "SAR is included in the B/C/D combinations that require it. No extra shared EMA, SAR or rebound gate is applied; indicator components and shared quality filters only gate new entries.",
            "C/D apply the signal bar volume-ratio gate using the same shared volume_period and entry_volume_multiple. All B/C/D entry component parameters, quality filters, position sizing, costs and exits remain common.",
            f"Short entries enabled: {config.shorts_enabled}. D is C plus market context: bull/bear/choppy permit both directions; D blocks both directions in risk. B/C risk longs are unchanged; risk shorts use the separately configured risk-short gate. Opposite lots may coexist and never force reversal or close each other. Regime changes never close existing lots.",
            "When that strategy's risk_short_filter_enabled is true, an otherwise eligible risk short additionally requires a positive volume mean, volume >= its risk_short_volume_multiple times that mean, and close < previous close. This direction check is independent of the countertrend switch. D still blocks risk entries entirely.",
            "The signal bar uses the preceding completed bar's regime (entry_regime = regime.shift(1)). Indicators, volume and direction confirmation use the signal bar; execution is the next open. This avoids requiring a bear-classification down bar and rebound up bar at the same instant.",
            "Every bear-context long or bull-context short additionally requires volume >= its strategy's countertrend_volume_multiple times its rolling volume mean. When its countertrend_direction_confirmation is enabled, longs require close > previous close and shorts require close < previous close. Trend-aligned entries and both directions in choppy context use normal strategy conditions.",
            "All selected strategies use the same MFI period and bull/bear thresholds, volume_period, regime_volume_multiple, up/down-return thresholds and flat-return threshold. The common market classification is shared; D additionally blocks risk entries.",
            "RSI long/short thresholds and MACD, BB and SAR component periods/gaps are identical across all selected strategies. MACD, BB and SAR short states mirror their long states; BB shorts use the upper band with the shared buffer.",
            f"Each order reserves {config.trade_cash_fraction * 100:g}% of available cash as margin immediately before that order, with its entry fee paid additionally. Available cash excludes existing lots' reserved principal, unrealized PnL and reusable short-sale proceeds. Opening-gap settlements occur first. Long gets first priority when both directions qualify, and a fill starts the entry cooldown. No borrowing, leverage, arbitrary minimum order amount or fixed lot-count limit is imposed; only nonpositive/unrepresentable or unaffordable orders are skipped.",
            f"Each long lot stops {config.max_stop_loss_pct * 100:g}% below and targets {config.take_profit_pct * 100:g}% above entry; each short stops above and targets below by the same respective percentages. Either closes the entire lot; thresholds are before exit slippage and fees, not guaranteed net returns.",
            "Exits are stops and targets, plus liquidation when leveraged. No forced close at the end of the dataset.",
            "Each lot reserves its entry notional divided by leverage as collateral and pays entry fees separately; short-sale proceeds are not reusable cash. Each lot contributes its reserved collateral plus directional PnL. Available cash plus these lot values equals account equity. If both directions signal together, a successful long fill starts the cooldown before a short order can be attempted.",
            "Open-lot net unrealized PnL includes entry fees but no hypothetical future exit fee/slippage; open lots are exported separately and excluded from closed-trade win-rate statistics. Gross exposure and signed net quantity are not the same as marked settlement value.",
            "Shorts are a fully collateralized synthetic PnL model using spot OHLCV, not an executed OKX derivatives backtest. Leveraged runs use simplified per-lot liquidation at 0.5% maintenance margin plus the configured closing fee. Funding, borrow fees, spot/perpetual basis and exchange risk tiers are excluded. Gap losses can exceed the nominal stop percentage.",
            "Known opening gaps fill at the open; when both stop and target are touched within a candle that opens inside the bracket, the stop is assumed first.",
        ],
        "results": results,
    }
    validate_uniform_strategy_configs(config, strategy_configs)
    (args.output_dir / "run_metadata.json").write_text(json.dumps(make_json_safe(metadata), ensure_ascii=False, indent=2), encoding="utf-8")
    display = summary.loc[:, ["strategy", "sample", "final_equity", "total_return_pct", "sharpe_bar_annualized", "max_drawdown_pct", "round_trips", "long_round_trips", "short_round_trips"]]
    print("\nBacktest summary")
    print(display.to_string(index=False, float_format=lambda value: f"{value:,.4f}"))
    print(f"\nOutputs written to: {args.output_dir.resolve()}")
    if not args.no_excel:
        trade_report = None
        if detailed_excel:
            if report_input_hash != metadata["data_sha256"]:
                raise RuntimeError("回測期間行情檔已更新。請使用同一份固定行情重新執行。")
            trade_report = (metadata, trade_descriptions, direction_summary.to_dict("records"))
        export_excel_report(
            args.output_dir,
            runtime=excel_runtime,
            copy_dir=None if args.no_excel_copy else args.excel_copy_dir,
            trade_report=trade_report,
        )


if __name__ == "__main__":
    main()
