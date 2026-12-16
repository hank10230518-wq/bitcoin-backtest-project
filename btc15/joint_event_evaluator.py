"""Event-based evaluator for joint parameter search, with fixed exit mechanics."""

from __future__ import annotations

from functools import lru_cache
import heapq
import math

import numpy as np
from numba import njit, prange

import backtest_indicators as indicators
import btc_exhaustive_backtest as engine


@njit(cache=True, nogil=True)
def sar_series(high, low, close, step, maximum):
    result = np.empty(len(close))
    bull = close[1] >= close[0]
    sar = low[0] if bull else high[0]
    extreme = high[0] if bull else low[0]
    accel = step
    result[0] = sar
    for i in range(1, len(close)):
        candidate = sar + accel * (extreme - sar)
        prev = i - 2 if i > 1 else i - 1
        if bull:
            candidate = min(candidate, low[i-1], low[prev])
            if low[i] < candidate:
                bull, sar, extreme, accel = False, extreme, low[i], step
            else:
                sar = candidate
                if high[i] > extreme:
                    extreme, accel = high[i], min(maximum, accel + step)
        else:
            candidate = max(candidate, high[i-1], high[prev])
            if high[i] > candidate:
                bull, sar, extreme, accel = True, extreme, high[i], step
            else:
                sar = candidate
                if low[i] < extreme:
                    extreme, accel = low[i], min(maximum, accel + step)
        result[i] = sar
    return result


@njit(cache=True, nogil=True, parallel=True)
def exit_events(prices, left, stop_pct, take_pct, slip):
    """For a hypothetical lot at each open, record its first bracket event."""
    right = len(prices)
    event = np.full((2, right), -1, dtype=np.int64)
    price = np.zeros((2, right))
    for j in prange(2*(right-left)):
        k, i = j // (right-left), left + j % (right-left)
        side = 1 if k == 0 else -1
        entry = prices[i,0] * (1 + side*slip)
        stop = entry * (1 - side*stop_pct)
        take = entry * (1 + side*take_pct)
        for bar in range(i,right):
            op,hi,lo = prices[bar,0], prices[bar,1], prices[bar,2]
            if (op <= stop or op >= take) if k == 0 else (op >= stop or op <= take):
                event[k,i] = bar*2
                price[k,i] = op * (1 - side*slip)
                break
            if (lo <= stop) if k == 0 else (hi >= stop):
                event[k,i] = bar*2+1
                price[k,i] = stop * (1 - side*slip)
                break
            if (hi >= take) if k == 0 else (lo <= take):
                event[k,i] = bar*2+1
                price[k,i] = take * (1 - side*slip)
                break
    return event, price


@njit(cache=True, nogil=True)
def conditions(close, volume, returns, macd_gap, rsi, middle, deviation, sar, cci, mfi, vol_ma, cfg):
    """Pack four indicator states, then three layer-specific common gates."""
    long_bits = np.empty(len(close), np.uint8)
    short_bits = np.empty(len(close), np.uint8)
    long_gate = np.empty((3,len(close)), np.bool_)
    short_gate = np.empty((3,len(close)), np.bool_)
    mg, rl, rs, dev, bb_gap, sar_gap, cl, cs, vb, ct, rv, mb, ms, mv, up, down, flat, cci_on, direction_on, risk_on = cfg
    prior_regime = 0
    backgrounds = np.empty(len(close), np.uint8)
    for i in range(len(close)):
        backgrounds[i] = prior_regime
        c,v,avg = close[i],volume[i],vol_ma[i]
        prior_close = close[i-1] if i else np.nan
        upper = middle[i] + dev*deviation[i]
        lower = middle[i] - dev*deviation[i]
        long_bits[i] = ((1 if macd_gap[i] > mg else 0) + (2 if rsi[i] <= rl else 0)
                        + (4 if c <= lower*(1-bb_gap) else 0) + (8 if c > sar[i]*(1+sar_gap) else 0))
        short_bits[i] = ((1 if macd_gap[i] < -mg else 0) + (2 if rsi[i] >= rs else 0)
                         + (4 if c >= upper*(1+bb_gap) else 0) + (8 if c < sar[i]*(1-sar_gap) else 0))
        allow_long = (not cci_on or (math.isfinite(cci[i]) and cci[i] <= cl))
        allow_short = (not cci_on or (math.isfinite(cci[i]) and cci[i] >= cs))
        if prior_regime == 2:
            allow_long = allow_long and avg > 0 and v >= avg*ct and (not direction_on or c > prior_close)
        if prior_regime == 1:
            allow_short = allow_short and avg > 0 and v >= avg*ct and (not direction_on or c < prior_close)
        if prior_regime == 0 and risk_on:
            allow_short = allow_short and avg > 0 and v >= avg*rv and c < prior_close
        volume_pass = avg != 0 and v/avg >= vb
        long_gate[0,i] = allow_long
        short_gate[0,i] = allow_short
        long_gate[1,i] = allow_long and volume_pass
        short_gate[1,i] = allow_short and volume_pass
        long_gate[2,i] = long_gate[1,i] and prior_regime != 0
        short_gate[2,i] = short_gate[1,i] and prior_regime != 0
        reg_vol = v >= avg*mv
        if mfi[i] > mb and reg_vol and (returns[i] > up or abs(returns[i]) <= flat):
            prior_regime = 1
        elif mfi[i] < ms and reg_vol and returns[i] < -down:
            prior_regime = 2
        elif ms <= mfi[i] <= mb:
            prior_regime = 3
        else:
            prior_regime = 0
    return long_bits, short_bits, long_gate, short_gate, backgrounds


@njit(cache=True, nogil=True)
def simulate_case(prices, event, out_price, long_bits, short_bits, long_gate, short_gate,
                  component, start, initial_cash, fraction, fee, slip, cooldown,
                  backgrounds, tier, regime_adjust):
    """Use scheduled releases so an exit never funds an earlier entry."""
    cash = initial_cash
    marked = 0.0
    ending_price = prices[-1,3]
    pending = [(0, 0, 0.0)]
    pending.pop()
    next_entry = start
    prev_long = long_gate[start-2] and (long_bits[start-2] & component) == component
    prev_short = short_gate[start-2] and (short_bits[start-2] & component) == component
    long_closed, short_closed, wins, entries = 0,0,0,0
    for index in range(start,len(prices)):
        prev = index-1
        long_now = long_gate[prev] and (long_bits[prev] & component) == component
        short_now = short_gate[prev] and (short_bits[prev] & component) == component
        try_long = long_now and not prev_long
        try_short = short_now and not prev_short
        prev_long,prev_short = long_now,short_now
        if index < next_entry or not (try_long or try_short):
            continue
        while pending and pending[0][0] <= 2*index:
            _,_,recovered=heapq.heappop(pending)
            cash += recovered
        if cash <= 0:
            continue
        k=0 if try_long else 1
        side=1 if k==0 else -1
        entry=prices[index,0]*(1+side*slip)
        aligned = backgrounds[prev] == k + 1
        leverage = tier - 0.5 if regime_adjust and not aligned else tier
        qty=cash*fraction*leverage/entry
        notional=qty*entry
        fee_in=notional*fee
        margin = notional / leverage
        debit=margin+fee_in
        if not math.isfinite(debit) or debit <= 0 or debit>cash or cash-debit>=cash:
            continue
        entries+=1
        next_entry=index+cooldown+1
        cash-=debit
        when=event[k,index]
        if when<0:
            marked += margin + side*qty*(ending_price-entry)
        else:
            final=out_price[k,index]
            gross=side*qty*(final-entry)
            fee_out=qty*final*fee
            wins+=int(gross-fee_in-fee_out>0)
            long_closed+=int(k==0)
            short_closed+=int(k==1)
            proceeds = margin + gross - fee_out
            heapq.heappush(pending,(when,index,max(0.0, proceeds) if leverage > 1 else proceeds))
    while pending:
        _,_,recovered=heapq.heappop(pending)
        cash+=recovered
    return (cash+marked)/initial_cash*100-100, long_closed, short_closed, wins, entries


@njit(cache=True, nogil=True)
def evaluate_screen(prices, event, out_price, long_bits, short_bits, long_gate, short_gate,
                    backgrounds, components, layers, tiers, adaptive, config, minimum_side, allow_early_stop):
    results=np.zeros((len(components),5))
    for i in range(len(components)):
        row=simulate_case(prices,event,out_price,long_bits,short_bits,long_gate[layers[i]],short_gate[layers[i]],
                          components[i],int(config[0]),config[1],config[2],config[3],config[4],int(config[5]),
                          backgrounds, tiers[i], adaptive and layers[i] == 2)
        ret, longs, shorts, wins, entries = row
        results[i,0]=ret
        results[i,1]=longs
        results[i,2]=shorts
        results[i,3]=wins
        results[i,4]=entries
        if allow_early_stop and min(row[1],row[2])<minimum_side:
            return results,i+1
    return results,len(components)


class Evaluator:
    def __init__(self,raw,config,specs):
        self.raw=raw
        self.specs=specs
        self.close=raw.close.to_numpy(dtype=float)
        self.high=raw.high.to_numpy(dtype=float)
        self.low=raw.low.to_numpy(dtype=float)
        self.volume=raw.volume.to_numpy(dtype=float)
        self.returns=raw.close.pct_change().to_numpy()
        self.prices=np.ascontiguousarray(raw[["open","high","low","close"]].to_numpy())
        typical=(raw.high+raw.low+raw.close)/3.0
        flow=typical*raw.volume
        self.positive=flow.where(typical.diff()>0,0.0)
        self.negative=flow.where(typical.diff()<0,0.0)
        window=engine.resolve_trade_window(raw,config)
        self.start=window["trade_start_index"]
        self.slip=config.slippage_rate
        self.plan(config.max_stop_loss_pct,config.take_profit_pct)
        self.execution=np.array([self.start,config.initial_cash,config.trade_cash_fraction,config.fee_rate,
                                 config.slippage_rate,engine.ENTRY_COOLDOWN_BARS],dtype=float)
        weights={name: 1<<index for index,name in enumerate(engine.INDICATORS)}
        self.components=np.array([sum(weights[item] for item in spec.components) for spec in specs],np.uint8)
        self.layers=np.array(["BCD".index(spec.layer) for spec in specs],np.int64)
        self.tiers = np.array([engine.LEVERAGE_BY_LAYER[s.layer][len(s.components)-2] for s in specs])

    @lru_cache(maxsize=48)
    def plan(self,stop,take):
        return exit_events(self.prices,self.start,stop,take,self.slip)

    @lru_cache(maxsize=72)
    def ema(self,period):
        return self.raw.close.ewm(span=period,adjust=False,min_periods=period).mean()

    @lru_cache(maxsize=96)
    def macd(self,fast,slow,signal):
        macd=self.ema(fast)-self.ema(slow)
        line=macd.ewm(span=signal,adjust=False,min_periods=signal).mean()
        return ((macd-line)/self.raw.close).to_numpy()

    @lru_cache(maxsize=32)
    def rsi(self,period):
        return indicators.wilder_rsi(self.raw.close,period).to_numpy()

    @lru_cache(maxsize=32)
    def bb(self,period):
        basis=self.raw.close.rolling(period,min_periods=period)
        return basis.mean().to_numpy(),basis.std(ddof=0).to_numpy()

    @lru_cache(maxsize=64)
    def sar(self,step,cap):
        return sar_series(self.high,self.low,self.close,step,cap)

    @lru_cache(maxsize=36)
    def cci(self,period):
        return engine.calculate_cci(self.raw,period).to_numpy()

    @lru_cache(maxsize=32)
    def mfi(self,period):
        positive=self.positive.rolling(period,min_periods=period).sum()
        negative=self.negative.rolling(period,min_periods=period).sum()
        ratio=positive/negative.replace(0.0,np.nan)
        mfi=100.0-100.0/(1.0+ratio)
        mfi=mfi.mask((negative==0)&(positive>0),100.0)
        mfi=mfi.mask((positive==0)&(negative>0),0.0)
        return mfi.mask((positive==0)&(negative==0),50.0).to_numpy()

    @lru_cache(maxsize=48)
    def mean_volume(self,period):
        return self.raw.volume.rolling(period,min_periods=period).mean().to_numpy()

    def signal_masks(self,cfg,with_background=False):
        middle,deviation=self.bb(cfg.bb_period)
        gate=np.array([cfg.macd_signal_gap_bps/10_000,cfg.rsi_entry_oversold,cfg.rsi_entry_overbought,
                       cfg.bb_std,cfg.bb_entry_buffer_bps/10_000,cfg.psar_entry_gap_bps/10_000,
                       cfg.cci_long_max,cfg.cci_short_min,cfg.entry_volume_multiple,cfg.countertrend_volume_multiple,
                       cfg.risk_short_volume_multiple,cfg.mfi_bull,cfg.mfi_bear,cfg.regime_volume_multiple,
                       cfg.regime_up_return_bps/10_000,cfg.regime_down_return_bps/10_000,
                       cfg.flat_return_threshold_bps/10_000,cfg.entry_cci_filter_enabled,
                       cfg.countertrend_direction_confirmation,cfg.risk_short_filter_enabled])
        signals = conditions(self.close,self.volume,self.returns,self.macd(cfg.macd_fast,cfg.macd_slow,cfg.macd_signal),
                          self.rsi(cfg.rsi_period),middle,deviation,self.sar(cfg.psar_step,cfg.psar_maximum),
                          self.cci(cfg.cci_period),self.mfi(cfg.mfi_period),self.mean_volume(cfg.volume_period),gate)
        return signals if with_background else signals[:4]

    def evaluate(self,cfg,full=False):
        if cfg.leverage != 1 or cfg.max_stop_loss_pct > 0.1 or not cfg.shorts_enabled:
            raise ValueError("搜尋器支援雙向、固定 1 倍或分級槓桿，停損上限 10%。")
        masks=self.signal_masks(cfg,with_background=True)
        event,exit_price=self.plan(cfg.max_stop_loss_pct,cfg.take_profit_pct)
        execution=self.execution.copy()
        execution[1:4]=[cfg.initial_cash, cfg.trade_cash_fraction, cfg.fee_rate]
        if cfg.slippage_rate != self.slip:
            raise ValueError("搜尋期間不可變更滑價。")
        tiers = self.tiers if cfg.adaptive_leverage else np.ones(len(self.specs))
        results,count=evaluate_screen(self.prices,event,exit_price,*masks,self.components,self.layers,
                                      tiers,cfg.adaptive_leverage,execution,50,not full)
        return results,count
