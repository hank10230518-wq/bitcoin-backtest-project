const finite = Number.isFinite;
const BPS = 10000;
const names = ['MACD', 'RSI', 'BB', 'SAR'];

function ema(values, alpha, minPeriods) {
  let value = NaN, count = 0;
  return values.map(x => {
    if (!finite(x)) return NaN;
    value = count ? (1 - alpha) * value + alpha * x : x;
    count++;
    return count >= minPeriods ? value : NaN;
  });
}

function rolling(values, period, fn) {
  return values.map((_, i) => {
    if (i + 1 < period) return NaN;
    const window = values.slice(i + 1 - period, i + 1);
    return window.every(finite) ? fn(window) : NaN;
  });
}

function average(values) { return values.reduce((sum, x) => sum + x, 0) / values.length; }

function sarSeries(candles, step, maximum) {
  const result = Array(candles.length).fill(NaN);
  if (candles.length < 2) return result;
  let bull = candles[1].close >= candles[0].close;
  let sar = bull ? candles[0].low : candles[0].high;
  let extreme = bull ? candles[0].high : candles[0].low;
  let acceleration = step;
  result[0] = sar;
  for (let i = 1; i < candles.length; i++) {
    let candidate = sar + acceleration * (extreme - sar);
    if (bull) {
      candidate = Math.min(candidate, candles[i - 1].low, candles[Math.max(0, i - 2)].low);
      if (candles[i].low < candidate) {
        bull = false; sar = extreme; extreme = candles[i].low; acceleration = step;
      } else {
        sar = candidate;
        if (candles[i].high > extreme) {
          extreme = candles[i].high; acceleration = Math.min(maximum, acceleration + step);
        }
      }
    } else {
      candidate = Math.max(candidate, candles[i - 1].high, candles[Math.max(0, i - 2)].high);
      if (candles[i].high > candidate) {
        bull = true; sar = extreme; extreme = candles[i].high; acceleration = step;
      } else {
        sar = candidate;
        if (candles[i].low < extreme) {
          extreme = candles[i].low; acceleration = Math.min(maximum, acceleration + step);
        }
      }
    }
    result[i] = sar;
  }
  return result;
}

export function calculate(candles, config) {
  const close = candles.map(c => c.close);
  const volume = candles.map(c => c.volume);
  const fast = ema(close, 2 / (config.macd_fast + 1), config.macd_fast);
  const slow = ema(close, 2 / (config.macd_slow + 1), config.macd_slow);
  const macd = fast.map((value, i) => value - slow[i]);
  const macdSignal = ema(macd, 2 / (config.macd_signal + 1), config.macd_signal);
  const change = close.map((value, i) => i ? value - close[i - 1] : NaN);
  const gains = ema(change.map(x => Math.max(0, x)), 1 / config.rsi_period, config.rsi_period);
  const losses = ema(change.map(x => Math.max(0, -x)), 1 / config.rsi_period, config.rsi_period);
  const middle = rolling(close, config.bb_period, average);
  const deviation = rolling(close, config.bb_period, window => {
    const mean = average(window);
    return Math.sqrt(average(window.map(x => (x - mean) ** 2)));
  });
  const psar = sarSeries(candles, config.psar_step, config.psar_maximum);
  const typical = candles.map(c => (c.high + c.low + c.close) / 3);
  const cci = rolling(typical, config.cci_period, window => {
    const mean = average(window);
    const mad = average(window.map(x => Math.abs(x - mean)));
    return mad > 0 && Math.max(...window) > Math.min(...window)
      ? (window[window.length - 1] - mean) / (0.015 * mad) : NaN;
  });
  const positive = typical.map((value, i) => i && value > typical[i - 1] ? value * volume[i] : 0);
  const negative = typical.map((value, i) => i && value < typical[i - 1] ? value * volume[i] : 0);
  const posFlow = rolling(positive, config.mfi_period, window => window.reduce((a, b) => a + b, 0));
  const negFlow = rolling(negative, config.mfi_period, window => window.reduce((a, b) => a + b, 0));
  const volumeMean = rolling(volume, config.volume_period, average);
  const rows = candles.map((candle, i) => {
    const rsi = !finite(gains[i]) || !finite(losses[i]) ? NaN
      : gains[i] === 0 && losses[i] === 0 ? 50
      : losses[i] === 0 ? 100 : gains[i] === 0 ? 0
      : 100 - 100 / (1 + gains[i] / losses[i]);
    const mfi = !finite(posFlow[i]) || !finite(negFlow[i]) ? NaN
      : posFlow[i] === 0 && negFlow[i] === 0 ? 50
      : negFlow[i] === 0 ? 100 : posFlow[i] === 0 ? 0
      : 100 - 100 / (1 + posFlow[i] / negFlow[i]);
    const volumeRatio = volumeMean[i] > 0 ? volume[i] / volumeMean[i] : NaN;
    const ret = i ? close[i] / close[i - 1] - 1 : NaN;
    const volumeRising = volume[i] >= volumeMean[i] * config.regime_volume_multiple;
    const flat = Math.abs(ret) <= config.flat_return_threshold_bps / BPS;
    const bull = mfi > config.mfi_bull && volumeRising && (ret > config.regime_up_return_bps / BPS || flat);
    const bear = mfi < config.mfi_bear && volumeRising && ret < -config.regime_down_return_bps / BPS;
    const choppy = mfi >= config.mfi_bear && mfi <= config.mfi_bull;
    const regime = bull ? 'bull' : bear ? 'bear' : choppy ? 'choppy' : 'risk';
    const upper = middle[i] + config.bb_std * deviation[i];
    const lower = middle[i] - config.bb_std * deviation[i];
    const macdGap = (macd[i] - macdSignal[i]) / close[i];
    const counterVolume = volumeMean[i] > 0 && volume[i] >= volumeMean[i] * config.countertrend_volume_multiple;
    return {
      ...candle,
      macd: macd[i], macd_signal: macdSignal[i], rsi,
      bb_upper: upper, bb_lower: lower, bb_middle: middle[i],
      psar: psar[i], cci: cci[i], mfi, volume_ma: volumeMean[i], volume_ratio: volumeRatio,
      return_bar: ret, regime,
      MACD_long: macdGap > config.macd_signal_gap_bps / BPS,
      MACD_short: macdGap < -config.macd_signal_gap_bps / BPS,
      RSI_long: rsi <= config.rsi_entry_oversold,
      RSI_short: rsi >= config.rsi_entry_overbought,
      // A flat window has no channel breakout. Avoid a spurious edge on identical prices.
      BB_long: upper > lower && close[i] <= lower * (1 - config.bb_entry_buffer_bps / BPS),
      BB_short: upper > lower && close[i] >= upper * (1 + config.bb_entry_buffer_bps / BPS),
      SAR_long: close[i] > psar[i] * (1 + config.psar_entry_gap_bps / BPS),
      SAR_short: close[i] < psar[i] * (1 - config.psar_entry_gap_bps / BPS),
      volume_entry_ok: volumeRatio >= config.entry_volume_multiple,
      entry_quality_ok: !config.entry_cci_filter_enabled || finite(cci[i]) && cci[i] <= config.cci_long_max,
      entry_quality_short_ok: !config.entry_cci_filter_enabled || finite(cci[i]) && cci[i] >= config.cci_short_min,
      countertrend_long_ok: counterVolume && (!config.countertrend_direction_confirmation || i > 0 && close[i] > close[i - 1]),
      countertrend_short_ok: counterVolume && (!config.countertrend_direction_confirmation || i > 0 && close[i] < close[i - 1]),
      risk_short_ok: volumeMean[i] > 0 && volume[i] >= volumeMean[i] * config.risk_short_volume_multiple && i > 0 && close[i] < close[i - 1],
    };
  });
  rows.forEach((row, i) => { row.entry_regime = i ? rows[i - 1].regime : 'risk'; });
  return rows;
}

export function buildStrategies() {
  const base = [];
  function combinations(start, count, chosen = []) {
    if (!count) { base.push({layer: 'B', components: chosen}); return; }
    for (let i = start; i <= names.length - count; i++) combinations(i + 1, count - 1, [...chosen, names[i]]);
  }
  [2, 3, 4].forEach(count => combinations(0, count));
  return [
    ...base.map(s => ({id: `${s.layer}_${s.components.join('_')}`, ...s, volume_filter: false, regime_filter: false})),
    ...base.map(s => ({id: `C_${s.components.join('_')}_VOL`, layer: 'C', components: [...s.components], volume_filter: true, regime_filter: false})),
    ...base.map(s => ({id: `D_${s.components.join('_')}_VOL_REGIME`, layer: 'D', components: [...s.components], volume_filter: true, regime_filter: true})),
  ];
}

/** Reasons contain unmet conditions; an empty list means the direction qualifies. */
export function evaluate(row, previous, spec, config) {
  if (!row) return {long: false, short: false, longReasons: ['尚無已收盤 K 線'], shortReasons: ['尚無已收盤 K 線']};
  const longReasons = [], shortReasons = [];
  if (!config.shorts_enabled) shortReasons.push('空單未啟用');
  for (const component of spec.components) {
    if (!row[`${component}_long`]) longReasons.push(`${component} 多單條件未達`);
    if (!row[`${component}_short`]) shortReasons.push(`${component} 空單條件未達`);
  }
  if (spec.volume_filter && !row.volume_entry_ok) {
    longReasons.push('成交量確認未達'); shortReasons.push('成交量確認未達');
  }
  if (spec.regime_filter && !['bull', 'bear', 'choppy'].includes(row.entry_regime)) {
    longReasons.push('D 層排除 risk 背景'); shortReasons.push('D 層排除 risk 背景');
  }
  if (!row.entry_quality_ok) longReasons.push('共用 CCI 多單濾網未達');
  if (!row.entry_quality_short_ok) shortReasons.push('共用 CCI 空單濾網未達');
  if (row.entry_regime === 'bear' && !row.countertrend_long_ok) longReasons.push('熊市逆勢多單確認未達');
  if (row.entry_regime === 'bull' && !row.countertrend_short_ok) shortReasons.push('牛市逆勢空單確認未達');
  if (config.risk_short_filter_enabled && row.entry_regime === 'risk' && !row.risk_short_ok) shortReasons.push('risk 空單加嚴確認未達');
  return {long: !longReasons.length, short: !shortReasons.length, longReasons, shortReasons};
}

