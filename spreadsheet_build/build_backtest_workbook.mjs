import fs from "node:fs/promises";
import path from "node:path";
import { parseArgs } from "node:util";
import { FileBlob, SpreadsheetFile, Workbook } from "@oai/artifact-tool";

const { values: args } = parseArgs({
  options: {
    "source-dir": { type: "string" },
    "output-path": { type: "string" },
    qa: { type: "boolean", default: false },
    "qa-sheet": { type: "string", multiple: true },
  },
});
if (!args["source-dir"] || !args["output-path"]) {
  throw new Error("Required: --source-dir <backtest directory> --output-path <report.xlsx> [--qa]");
}
const sourceDir = path.resolve(args["source-dir"]);
const outputPath = path.resolve(args["output-path"]);
const outputDir = path.dirname(outputPath);
const font = "Arial";

function parseCsv(text) {
  const [headerLine, ...lines] = text.trim().split(/\r?\n/);
  const headers = parseCsvLine(headerLine);
  return lines.filter(Boolean).map((line) => {
    const values = parseCsvLine(line);
    return Object.fromEntries(headers.map((header, index) => [header, values[index] ?? ""]));
  });
}

function parseCsvLine(line) {
  const values = [];
  let value = "";
  let quoted = false;
  for (let index = 0; index < line.length; index += 1) {
    const char = line[index];
    if (char === '"') {
      if (quoted && line[index + 1] === '"') {
        value += '"';
        index += 1;
      } else {
        quoted = !quoted;
      }
    } else if (char === "," && !quoted) {
      values.push(value);
      value = "";
    } else {
      value += char;
    }
  }
  values.push(value);
  return values;
}

function numberOrNull(value, scale = 1) {
  if (value === undefined || value === null || String(value).trim() === "") return null;
  const result = Number(value);
  return Number.isFinite(result) ? result * scale : null;
}

function utcText(value) {
  return String(value).replace("T", " ").replace("+00:00", " UTC");
}

function columnLetter(index) {
  let result = "";
  let current = index;
  while (current > 0) {
    const remainder = (current - 1) % 26;
    result = String.fromCharCode(65 + remainder) + result;
    current = Math.floor((current - 1) / 26);
  }
  return result;
}

function applyTitle(sheet, title, subtitle, widthEnd) {
  sheet.getRange("A2").values = [[title]];
  sheet.getRange(`A2:${widthEnd}2`).format = {
    font: { name: font, size: 15, bold: true, color: "#1F2937" },
    horizontalAlignment: "left",
    verticalAlignment: "center",
    borders: { bottom: { style: "thin", color: "#9CA3AF" } },
  };
  sheet.getRange("A3").values = [[subtitle]];
  sheet.getRange(`A3:${widthEnd}3`).format = {
    font: { name: font, size: 10, italic: true, color: "#4B5563" },
    horizontalAlignment: "left",
    verticalAlignment: "center",
  };
}

function styleHeader(range, fill = "#1F4E78") {
  range.format = {
    fill,
    font: { name: font, size: 10, bold: true, color: "#FFFFFF" },
    horizontalAlignment: "center",
    verticalAlignment: "center",
    wrapText: true,
    borders: { preset: "outside", style: "thin", color: "#FFFFFF" },
  };
}

function styleReturnRange(range) {
  // Discrete sign rules: zero remains neutral; no gradient or bracket negatives.
  range.format.numberFormat = "+0.00000%;-0.00000%;0.00000%";
  range.format.font.color = "#111827";
  range.conditionalFormats.add("cellIs", {
    operator: "greaterThan", formula: 0,
    format: { fill: "#C6EFCE", font: { color: "#006100" } },
  });
  range.conditionalFormats.add("cellIs", {
    operator: "lessThan", formula: 0,
    format: { fill: "#FFC7CE", font: { color: "#9C0006" } },
  });
}

function setWidths(sheet, widths) {
  for (const [column, width] of Object.entries(widths)) {
    sheet.getRange(`${column}:${column}`).format.columnWidthPx = width;
  }
}

async function optionalCsv(filename) {
  try {
    return parseCsv(await fs.readFile(path.join(sourceDir, filename), "utf8"));
  } catch (error) {
    if (error.code === "ENOENT") return [];
    throw error;
  }
}

function styleSignedMoney(range) {
  styleReturnRange(range);
  range.format.numberFormat = '+"$"#,##0.0000;-"$"#,##0.0000;"$"0.0000';
}

const [summaryText, catalogText, metadataText] = await Promise.all([
  fs.readFile(path.join(sourceDir, "summary.csv"), "utf8"),
  fs.readFile(path.join(sourceDir, "strategy_catalog.csv"), "utf8"),
  fs.readFile(path.join(sourceDir, "run_metadata.json"), "utf8"),
]);
const summary = parseCsv(summaryText);
const catalog = parseCsv(catalogText);
const metadata = JSON.parse(metadataText);
const symbol = metadata.symbol ?? "BTC/USDT";
const cciFilterEngine = metadata.engine_version === "multi_position_long_short_v6_cci_filter";
const cashSizingEngine = cciFilterEngine || metadata.engine_version === "multi_position_long_short_v5_cash_fraction";
const riskShortEngine = cashSizingEngine || metadata.engine_version === "multi_position_long_short_v4_risk_short_filter";
const longShortEngine = riskShortEngine || metadata.engine_version === "multi_position_long_short_v3";
const multiPosition = longShortEngine || metadata.engine_version === "multi_position_brackets_v2";
const shortsActive = longShortEngine && metadata.position_direction === "long_short";
// The saved run owns this rule. Missing metadata means the original v2
// bull/choppy gate, never today's expanded bear-market rule.
const dLongEntryStates = multiPosition ? (metadata.regime_long_entry_states ?? ["bull", "choppy"]) : [];
const dShortEntryStates = longShortEngine ? metadata.regime_short_entry_states : [];
const regimeLabels = { bull: "牛市", bear: "熊市", choppy: "盤整" };
if (multiPosition && (!Array.isArray(dLongEntryStates) || dLongEntryStates.length === 0
    || dLongEntryStates.some(state => !Object.hasOwn(regimeLabels, state)))) {
  throw new Error("Invalid saved D long-entry regime states");
}
const dLongEntryLabel = dLongEntryStates.map(state => regimeLabels[state]).join("／");
if (longShortEngine && (!Array.isArray(metadata.regime_long_entry_states) || !Array.isArray(dShortEntryStates)
    || (shortsActive && dShortEntryStates.length === 0) || dShortEntryStates.some(state => !Object.hasOwn(regimeLabels, state)))) {
  throw new Error("Missing or invalid saved v3 long/short regime states");
}
const dShortEntryLabel = dShortEntryStates.length ? dShortEntryStates.map(state => regimeLabels[state]).join("／") : "停用";
const countertrendPolicy = metadata.countertrend_policy ?? {};
const riskShortPolicy = metadata.risk_short_policy ?? {};
if (riskShortEngine && (typeof riskShortPolicy.enabled !== "boolean" || riskShortPolicy.regime !== "risk"
    || !Number.isFinite(riskShortPolicy.volume_multiple) || riskShortPolicy.direction_confirmation !== true)) {
  throw new Error("Missing or invalid saved risk-context short-entry policy");
}
if (longShortEngine && (countertrendPolicy.long_regime !== "bear" || countertrendPolicy.short_regime !== "bull"
    || !Number.isFinite(countertrendPolicy.volume_multiple) || typeof countertrendPolicy.direction_confirmation !== "boolean"
    || countertrendPolicy.direction_reference !== "previous_close" || metadata.entry_regime_lag_bars !== 1)) {
  throw new Error("Missing or invalid saved v3 countertrend policy");
}
const detailEnd = longShortEngine ? "AE" : multiPosition ? "Z" : "S";
const overviewEnd = longShortEngine ? "W" : multiPosition ? "U" : "Q";
const directionDiagnostics = longShortEngine ? await optionalCsv("direction_diagnostics.csv") : [];
const baselineComparison = longShortEngine ? await optionalCsv("baseline_comparison.csv") : [];
const entryComparisonFields = ["baseline_entries_count", "current_entries_count", "delta_entries_count"];
const hasEntryComparison = baselineComparison.some(row => entryComparisonFields.some(field => Object.hasOwn(row, field)));
const entryComparisonHeader = baselineComparison.length + 10;
const comparisonChanges = Object.entries(metadata.baseline_comparison?.changed_config_fields ?? {});
if (riskShortEngine && directionDiagnostics.length === 0) throw new Error("Missing v4 direction_diagnostics.csv rows");

const typedResults = summary.map((row) => ({
  strategy: row.strategy,
  layer: row.layer,
  components: row.components,
  volumeFilter: row.volume_filter === "True" || row.volume_filter === "true",
  regimeFilter: row.regime_filter === "True" || row.regime_filter === "true",
  sample: row.sample,
  initialEquity: numberOrNull(row.initial_equity),
  finalEquity: numberOrNull(row.final_equity),
  totalReturn: numberOrNull(row.total_return_pct, 0.01),
  annualizedReturn: numberOrNull(row.annualized_return_pct, 0.01),
  closedLegs: numberOrNull(row.closed_legs),
  roundTrips: numberOrNull(row.round_trips),
  longRoundTrips: numberOrNull(row.long_round_trips),
  shortRoundTrips: numberOrNull(row.short_round_trips),
  winRate: numberOrNull(row.win_rate_pct, 0.01),
  profitFactor: numberOrNull(row.profit_factor),
  maxDrawdown: numberOrNull(row.max_drawdown_pct, 0.01),
  sharpe: numberOrNull(row.sharpe_hourly_annualized),
  timeInMarket: numberOrNull(row.time_in_market_pct, 0.01),
  finalCash: numberOrNull(row.final_cash),
  realizedPnl: numberOrNull(row.realized_pnl),
  unrealizedPnl: numberOrNull(row.unrealized_pnl),
  openPositions: numberOrNull(row.open_positions),
  entriesCount: numberOrNull(row.entries_count),
  maxConcurrentPositions: numberOrNull(row.max_concurrent_positions),
  entriesRejectedCash: numberOrNull(row.entries_rejected_cash),
  openLongPositions: numberOrNull(row.open_long_positions),
  openShortPositions: numberOrNull(row.open_short_positions),
  longEntriesCount: numberOrNull(row.long_entries_count),
  shortEntriesCount: numberOrNull(row.short_entries_count),
  shortCollateral: numberOrNull(row.short_collateral),
}));

const fullByStrategy = new Map(typedResults.filter((row) => row.sample === "full").map((row) => [row.strategy, row]));
const oosByStrategy = new Map(typedResults.filter((row) => row.sample === "oos").map((row) => [row.strategy, row]));
const detailRowByKey = new Map(typedResults.map((row, index) => [`${row.strategy}|${row.sample}`, index + 6]));
if (catalog.length === 0 || typedResults.length !== catalog.length * 2) {
  throw new Error("Expected one Full and one OOS result for each selected strategy.");
}
for (const row of catalog) {
  if (!fullByStrategy.has(row.strategy) || !oosByStrategy.has(row.strategy)) {
    throw new Error(`Missing Full/OOS result for ${row.strategy}`);
  }
}
const diagnosticKey = row => `${row.strategy}|${row.sample}|${row.side}`;
const diagnosticByKey = new Map(directionDiagnostics.map(row => [diagnosticKey(row), row]));
if (directionDiagnostics.length && (directionDiagnostics.length !== typedResults.length * 2 || diagnosticByKey.size !== directionDiagnostics.length)) {
  throw new Error("Expected unique long/short diagnostics for every strategy/sample");
}
for (const result of typedResults) {
  if (directionDiagnostics.length && ["long", "short"].some(side => !diagnosticByKey.has(`${result.strategy}|${result.sample}|${side}`))) {
    throw new Error(`Missing direction diagnostics for ${result.strategy}/${result.sample}`);
  }
}
const workbook = Workbook.create();
const overview = workbook.worksheets.add("回測總覽");
const detail = workbook.worksheets.add("結果明細");
const strategies = workbook.worksheets.add("策略定義");
const assumptions = workbook.worksheets.add("設定與假設");
const directions = directionDiagnostics.length ? workbook.worksheets.add("多空與資金") : null;
const versionComparison = baselineComparison.length ? workbook.worksheets.add("改版比較") : null;

for (const sheet of [overview, detail, strategies, assumptions, directions, versionComparison].filter(Boolean)) {
  sheet.showGridLines = false;
}

// Result detail sheet: typed source data for every full / OOS row.
applyTitle(detail, "回測結果明細", multiPosition
  ? `${catalog.length} 組獨立回測，共 ${typedResults.length} 筆 Full／OOS 結果。Full 僅後 3 年；期末權益含未平倉浮損益。金額 USD。`
  : `${catalog.length} 個策略，共 ${typedResults.length} 筆 Full／OOS 結果。金額單位 USD，比例保留原始精度。`, detailEnd);
detail.getRange(`A5:${detailEnd}5`).values = [[
  "策略", "層級", "指標組合", "量價濾網", "市場狀態", "樣本", "初始資金", "最終資金", "總報酬", "年化報酬", "平倉腿", "完整交易", "多單交易", "空單交易", "勝率", "Profit Factor", "最大回撤", "Sharpe", "在場時間",
  ...(multiPosition ? ["期末現金", "已實現損益", "未實現損益", "期末未平倉數", "新開倉筆數", "最高同時倉位", "資金不足跳過"] : []),
  ...(longShortEngine ? ["期末未平多單", "期末未平空單", "新開多單筆數", "新開空單筆數", "未平空單保留本金"] : []),
]];
if (multiPosition) {
  detail.getRange("H5").values = [["期末權益"]];
  detail.getRange("L5:N5").values = [["已平倉筆數", "已平多單", "已平空單"]];
}
styleHeader(detail.getRange(`A5:${detailEnd}5`));
const detailRows = typedResults.map((row) => [
  row.strategy, row.layer, row.components, row.volumeFilter ? "是" : "否", row.regimeFilter ? "是" : "否", row.sample,
  row.initialEquity, row.finalEquity, row.totalReturn, row.annualizedReturn, row.closedLegs,
  row.roundTrips, row.longRoundTrips, row.shortRoundTrips, row.winRate, row.profitFactor,
  row.maxDrawdown, row.sharpe, row.timeInMarket,
  ...(multiPosition ? [row.finalCash, row.realizedPnl, row.unrealizedPnl, row.openPositions,
    row.entriesCount, row.maxConcurrentPositions, row.entriesRejectedCash] : []),
  ...(longShortEngine ? [row.openLongPositions, row.openShortPositions, row.longEntriesCount, row.shortEntriesCount, row.shortCollateral] : []),
]);
detail.getRange(`A6:${detailEnd}${5 + detailRows.length}`).values = detailRows;
detail.getRange(`A6:${detailEnd}${5 + detailRows.length}`).format.font = { name: font, size: 10, color: "#111827" };
detail.getRange(`G6:H${5 + detailRows.length}`).format.numberFormat = "\"$\"#,##0.0000;(\"$\"#,##0.0000);-";
styleReturnRange(detail.getRange(`I6:J${5 + detailRows.length}`));
detail.getRange(`K6:N${5 + detailRows.length}`).format.numberFormat = "#,##0";
detail.getRange(`O6:O${5 + detailRows.length}`).format.numberFormat = "0.00%;(0.00%);0.00%";
detail.getRange(`P6:P${5 + detailRows.length}`).format.numberFormat = "0.000";
detail.getRange(`Q6:Q${5 + detailRows.length}`).format.numberFormat = "0.00000%;-0.00000%;0.00000%";
detail.getRange(`R6:R${5 + detailRows.length}`).format.numberFormat = "0.000";
detail.getRange(`S6:S${5 + detailRows.length}`).format.numberFormat = "0.00%;(0.00%);0.00%";
detail.getRange(`A5:${detailEnd}${5 + detailRows.length}`).format.verticalAlignment = "center";
detail.getRange(`A6:F${5 + detailRows.length}`).format.horizontalAlignment = "left";
detail.getRange(`G6:${detailEnd}${5 + detailRows.length}`).format.horizontalAlignment = "right";
if (multiPosition) {
  detail.getRange(`T6:V${5 + detailRows.length}`).format.numberFormat = '"$"#,##0.0000;-"$"#,##0.0000;"$"0.0000';
  detail.getRange(`W6:Z${5 + detailRows.length}`).format.numberFormat = "#,##0";
}
if (longShortEngine) {
  detail.getRange(`AA6:AD${5 + detailRows.length}`).format.numberFormat = "#,##0";
  detail.getRange(`AE6:AE${5 + detailRows.length}`).format.numberFormat = '"$"#,##0.0000;-"$"#,##0.0000;"$"0.0000';
}
detail.tables.add(`A5:${detailEnd}${5 + detailRows.length}`, true, "ResultDetailTable");
detail.freezePanes.freezeRows(5);
detail.freezePanes.freezeColumns(1);
setWidths(detail, { A: 220, B: 55, C: 145, D: 75, E: 75, F: 60, G: 95, H: 100, I: 80, J: 90, K: 72, L: 78, M: 78, N: 78, O: 70, P: 88, Q: 88, R: 68, S: 80 });
if (multiPosition) setWidths(detail, { A: 300, T: 120, U: 120, V: 120, W: 100, X: 100, Y: 110, Z: 110 });
if (longShortEngine) setWidths(detail, { AA: 110, AB: 110, AC: 110, AD: 110, AE: 140 });

// Strategy catalog sheet.
applyTitle(strategies, "策略定義", cciFilterEngine ? "MACD、RSI、布林通道、SAR 維持原 45 組；CCI 是共用濾網，不是第五個組合指標。" : "策略 A、B、C、D 的入場條件與濾網設定。", "E");
strategies.getRange("A5:E5").values = [["策略", "層級", "指標組合", "量價濾網", "市場狀態"]];
styleHeader(strategies.getRange("A5:E5"));
const catalogRows = catalog.map((row) => [row.strategy, row.layer, row.components, (row.volume_filter === "True" || row.volume_filter === "true") ? "是" : "否", (row.regime_filter === "True" || row.regime_filter === "true") ? "是" : "否"]);
strategies.getRange(`A6:E${5 + catalogRows.length}`).values = catalogRows;
strategies.getRange(`A6:E${5 + catalogRows.length}`).format.font = { name: font, size: 10, color: "#111827" };
strategies.getRange(`A5:E${5 + catalogRows.length}`).format.verticalAlignment = "center";
strategies.tables.add(`A5:E${5 + catalogRows.length}`, true, "StrategyCatalogTable");
strategies.freezePanes.freezeRows(5);
strategies.freezePanes.freezeColumns(1);
setWidths(strategies, { A: 240, B: 60, C: 180, D: 90, E: 90 });
if (multiPosition) setWidths(strategies, { A: 300 });

// All settings are recorded from this run, including user-edited Config values.
applyTitle(assumptions, "設定與假設", "本次回測的實際參數。修改程式 Config 後，請重新執行回測更新報表。", "C");
assumptions.getRange("A5:C5").values = [["項目／參數", "實際值", "說明／單位"]];
styleHeader(assumptions.getRange("A5:C5"));
const config = metadata.config ?? {};
// Saved pre-v6 metadata has no CCI fields: that historical run had CCI OFF.
const cciEnabled = config.entry_cci_filter_enabled ?? false;
const cciPolicy = metadata.entry_filter_policy?.cci;
if (cciFilterEngine && (typeof cciEnabled !== "boolean" || !Number.isInteger(config.cci_period) || config.cci_period < 2
    || !Number.isFinite(config.cci_long_max) || !Number.isFinite(config.cci_short_min) || config.cci_long_max >= config.cci_short_min
    || !cciPolicy || cciPolicy.enabled !== cciEnabled || cciPolicy.period !== config.cci_period
    || cciPolicy.long_max !== config.cci_long_max || cciPolicy.short_min !== config.cci_short_min
    || cciPolicy.typical_price !== "(high + low + close) / 3"
    || cciPolicy.mean_deviation !== "mean(abs(window_typical_price - current_window_mean))"
    || cciPolicy.scaling_constant !== 0.015 || cciPolicy.comparison !== "inclusive_state_not_crossover"
    || cciPolicy.unavailable_values !== "fail_closed_when_enabled"
    || cciPolicy.scope !== "all_A_B_C_D_entries_not_a_strategy_component"
    || metadata.entry_filter_policy?.sar?.role !== "standalone_and_combination_entry_component"
    || metadata.entry_filter_policy?.sar?.shared_confirmation_enabled !== config.entry_sar_confirmation)) {
  throw new Error("CCI/SAR entry-filter metadata and saved Config do not match");
}
const cciFilterText = cciEnabled
  ? `CCI 共用進場濾網啟用：週期 ${config.cci_period}，全部 A/B/C/D 多單須 CCI≤${config.cci_long_max}，空單須 CCI≥${config.cci_short_min}。`
  : "CCI 共用進場濾網停用；舊版缺少 CCI 設定代表當時未使用 CCI，不套用目前預設值。";
const sarRoleText = config.entry_sar_confirmation === true
  ? "SAR 同時作為單獨與組合進場指標，以及已啟用的共用方向濾網。共用 SAR 使部分策略條件等價，45 個名稱不代表獨立策略數。"
  : "SAR 作為單獨與組合進場指標；共用 SAR 方向濾網停用，只有指定 SAR 的策略組合才要求 SAR 條件。45 組仍可能有相關或重疊訊號，不代表獨立策略數。";
const sizingPolicy = metadata.position_sizing ?? {};
const cashFractionSizing = cashSizingEngine && config.fixed_trade_notional == null;
if (cashSizingEngine && (sizingPolicy.mode !== (cashFractionSizing ? "available_cash_fraction" : "fixed_notional")
    || sizingPolicy.basis !== "available_cash_before_each_order" || sizingPolicy.entry_fee_additional !== true
    || sizingPolicy.fraction !== config.trade_cash_fraction || !Number.isFinite(config.trade_cash_fraction)
    || config.trade_cash_fraction <= 0 || config.trade_cash_fraction > 1)) {
  throw new Error("Position-sizing metadata and saved Config do not match");
}
const cashFractionLabel = `${Number(config.trade_cash_fraction * 100).toLocaleString("en-US", { maximumFractionDigits: 8 })}%`;
const orderNotionalText = cashFractionSizing ? `開倉當下可用現金的 ${cashFractionLabel}` : `$${config.fixed_trade_notional}`;
const longOnly = metadata.position_direction === "long_only";
const fixedStop = config.stop_loss_mode === "fixed";
const counts = Object.fromEntries(["A", "B", "C", "D"].map((layer) => [layer, catalog.filter((row) => row.layer === layer).length]));
const oosRatio = metadata.oos_ratio;
const parameterLabels = {
  initial_cash: ["初始資金", multiPosition ? "USD；45 組各自獨立，不共用資金" : "USD"], fixed_trade_notional: ["每筆固定下單額", multiPosition ? "USD；另收進場費，資金不足則跳過，不縮單或借款" : "USD；未設定時依風險比例計算"],
  trade_cash_fraction: ["每筆可用現金比例", "每次開倉前的可用現金×此比例為名義額；進場費另扣；固定額模式不使用此比例"],
  indicator_history_years: ["指標歷史期間", "年；只計算指標，不交易"], trading_years: ["主要交易期間", "年；接在指標歷史期間之後"],
  fee_rate: ["單邊手續費", "比例"], slippage_rate: ["單邊滑價", "比例"],
  risk_per_trade: ["單筆風險比例", "僅風險部位模式使用"], max_base_leverage: ["最大部位倍數", "名義額／權益"], min_notional: ["最小名義額", "USD；僅風險部位模式使用"],
  macd_fast: ["MACD 快線", "小時"], macd_slow: ["MACD 慢線", "小時"], macd_signal: ["MACD 訊號線", "小時"], macd_signal_gap_bps: ["MACD 最小訊號差距", "bps；以價格為分母"],
  entry_trend_ema_period: ["共用進場趨勢 EMA", "小時；0 停用，否則收盤需高於 EMA"], entry_sar_confirmation: ["共用進場 SAR 方向確認", multiPosition ? "TRUE 時收盤需高於 SAR；僅進場濾網" : "TRUE 時收盤需高於 SAR；不改出場"], entry_rebound_confirmation: ["共用進場反彈確認", "TRUE 時收盤需高於前根收盤"],
  entry_cci_filter_enabled: ["共用 CCI 進場濾網", "TRUE：全部 A/B/C/D 多空均須額外符合 CCI；不加入組合，不決定出場"],
  cci_period: ["CCI 週期", "根；以 HLC3 的當期視窗均值與同視窗平均絕對偏差計算，縮放常數 0.015"],
  cci_long_max: ["CCI 多單進場上限", "啟用共用 CCI 時，收盤 CCI <= 此值；每根狀態，不要求穿越"],
  cci_short_min: ["CCI 空單進場下限", "啟用共用 CCI 時，收盤 CCI >= 此值；每根狀態，不要求穿越"],
  rsi_period: ["RSI 週期", "小時"], rsi_entry_oversold: ["RSI 做多進場上限", "RSI <= 此值"], rsi_entry_overbought: ["舊 RSI 空方門檻", longOnly ? "未使用；目前只做多" : "RSI >= 此值；僅 D 層"],
  bb_period: ["布林通道週期", "小時"], bb_std: ["布林標準差", "倍數"], bb_entry_buffer_bps: ["布林額外突破距離", "bps"],
  psar_step: ["PSAR step", "加速因子"], psar_maximum: ["PSAR maximum", "加速因子上限"], psar_entry_gap_bps: ["PSAR 進場距離", "bps"], psar_exit_gap_bps: ["PSAR 出場距離", "bps"],
  volume_period: ["成交量均線", "小時"], entry_volume_multiple: ["進場成交量門檻", "成交量／均量倍數；C、D"],
  mfi_period: ["MFI 週期", "小時"], mfi_bull: ["牛市 MFI 下限", "MFI > 此值"], mfi_bear: ["熊市 MFI 上限", "MFI < 此值"], regime_volume_multiple: ["狀態判斷成交量門檻", "成交量／均量倍數"],
  regime_up_return_bps: ["上漲判斷門檻", "bps／小時"], regime_down_return_bps: ["下跌判斷門檻", "bps／小時"], flat_return_threshold_bps: ["近平盤容忍範圍", "bps／小時"],
  atr_period: ["ATR 週期", "小時"], stop_loss_mode: ["停損模式", "fixed：固定百分比；atr：ATR 停損"], stop_atr_multiple: ["ATR 停損", "倍數；僅 atr 模式使用"], min_stop_distance_bps: ["最小停損距離", "bps；僅 atr 模式使用"], max_stop_loss_pct: [fixedStop ? "固定停損" : "最大停損", "比例；相對成交進場價"],
  take_profit_pct: ["固定停利價差", "比例；相對成交進場價"], take_profit_fraction: ["固定停利平倉比例", "比例；1 表示全部平倉"], rsi_bb_exit_enabled: ["RSI／布林極端減倉", "TRUE 啟用；FALSE 關閉"], overbought_rsi: ["多頭極端 RSI 減倉", "RSI 門檻；須啟用極端減倉"], oversold_rsi: ["舊空頭極端 RSI 門檻", longOnly ? "未使用；目前只做多" : "RSI 門檻"], overbought_take_profit_fraction: ["極端 RSI／布林減倉比例", "比例；須啟用極端減倉"],
  max_holding_hours: ["最長持倉時間", "小時"], hourly_loss_limit: ["每小時損失保護", "權益比例"], cooldown_hours: ["保護後冷卻", "小時"],
  target_annual_volatility: ["目標年化波動率", "比例；0 表示停用"], volatility_window: ["波動率估計週期", "小時"], min_volatility_scale: ["最小波動率部位縮放", "比例；僅風險部位模式使用"],
};
if (multiPosition) {
  parameterLabels.max_stop_loss_pct = ["固定停損", "比例；相對各筆實際進場成交價，觸發全平"];
  parameterLabels.take_profit_pct = ["固定停利", "比例；相對各筆實際進場成交價，觸發全平"];
  parameterLabels.atr_period = ["ATR 指標週期", "小時；只計算指標，不決定出場"];
}
if (cashSizingEngine) {
  parameterLabels.fixed_trade_notional = ["固定下單額覆寫", "USD；未設定時依可用現金比例下單；設定正值則改用固定名義額，進場費另扣"];
}
if (longShortEngine) {
  parameterLabels.shorts_enabled = ["空單進場開關", "TRUE 允許全部 45 組的對稱空單；FALSE 停用空單"];
  parameterLabels.countertrend_volume_multiple = ["逆勢成交量門檻", "倍數；熊市多單／牛市空單，全部 45 組適用"];
  parameterLabels.countertrend_direction_confirmation = ["逆勢方向確認", "TRUE：熊市多單收盤高於前收，牛市空單低於前收"];
  parameterLabels.rsi_entry_overbought = ["RSI 做空進場下限", "RSI >= 此值；全部指標組合使用對稱空單規則"];
  parameterLabels.entry_trend_ema_period = ["共用進場趨勢 EMA", "0 停用；多單收盤高於 EMA，空單低於 EMA"];
  parameterLabels.entry_sar_confirmation = ["共用進場 SAR 方向確認", "FALSE：SAR 只在單獨／指定組合內；TRUE：所有多單收盤高於 SAR、空單低於 SAR"];
  parameterLabels.entry_rebound_confirmation = ["共用進場方向確認", "TRUE：多單收盤高於前收，空單低於前收"];
}
if (riskShortEngine) {
  if (riskShortPolicy.enabled !== config.risk_short_filter_enabled || riskShortPolicy.volume_multiple !== config.risk_short_volume_multiple) {
    throw new Error("risk-context short policy and saved Config do not match");
  }
  parameterLabels.risk_short_filter_enabled = ["risk 背景空單額外確認", "TRUE：原條件外再要求放量與收盤下跌；不影響多單"];
  parameterLabels.risk_short_volume_multiple = ["risk 背景空單量門檻", "量／均量倍數；只限 risk 背景空單"];
}
const contextRows = multiPosition ? [
  ["資料開始", new Date(metadata.data_start), `UTC；OKX ${symbol} 1 小時 OHLCV`],
  ["資料最後一根", new Date(metadata.data_end), "UTC；K 線時間戳"],
  ["K 線數", numberOrNull(metadata.bars), "根；含指標歷史與交易期"],
  ["指標歷史開始", new Date(metadata.history_start), "UTC；包含此時點"],
  ["指標歷史結束（不含）", new Date(metadata.history_end_exclusive), "UTC；前 3 年只計算指標，不進場"],
  ["主交易開始", new Date(metadata.trading_start), "UTC；包含此時點，Full 自此開始"],
  ["主交易最後一根", new Date(metadata.trading_end), "UTC；期末剩餘倉位估值，不強制平倉"],
  ["主交易結束（不含）", new Date(metadata.trading_end_exclusive), "UTC；交易期間的排他上界"],
  ["主交易 K 線數", numberOrNull(metadata.trade_bars), "根；前 3 年不計入績效"],
  ["OOS 對照起點", new Date(metadata.out_of_sample_start), "UTC；後 3 年尾段獨立重設資金的對照"],
  ["OOS 比例", oosRatio ?? null, "主交易期末段；與 Full 重疊，不是全新未見樣本"],
  ["執行時間", metadata.run_timestamp_utc ? new Date(metadata.run_timestamp_utc) : "未記錄", "UTC"],
  ["策略數", catalog.length, Object.entries(counts).map(([layer, count]) => `${layer}：${count}`).join("；")],
  ["交易方向", longShortEngine ? (shortsActive ? "可多空" : "只做多（空單停用）") : "只做多", longShortEngine ? "多空獨立倉位；不合併、不自動反轉" : "每組可同時持有多筆獨立倉位，不做空"],
  ["D 允許做多市況", dLongEntryLabel, "原指標、共用濾網及成交量仍須成立；risk 僅擋 D 新進場"],
  ...(longShortEngine ? [
    ["D 允許做空市況", dShortEntryLabel, shortsActive ? "對稱空單條件仍須成立；risk 擋 D 雙向新進場" : "本次空單停用；保留允許市況定義"],
    ["進場市況延遲", metadata.entry_regime_lag_bars, "根；前根判市況、本根收盤確認、下一根開盤成交"],
    ["逆勢成交量倍數", countertrendPolicy.volume_multiple, "熊市多單／牛市空單；全部 45 組額外要求量／均量"],
    ["逆勢方向確認", countertrendPolicy.direction_confirmation, "熊市多單收盤高於前收，牛市空單低於前收"],
  ] : []),
  ...(riskShortEngine ? [["risk 背景空單確認", riskShortPolicy.enabled, `啟用時量≥均量 ${riskShortPolicy.volume_multiple} 倍且收盤<前收；D 仍禁止 risk 新進場`]] : []),
  ...(cciFilterEngine ? [
    ["CCI 共用濾網", cciEnabled, cciEnabled ? `全部 45 組多單 CCI≤${config.cci_long_max}；空單 CCI≥${config.cci_short_min}；週期 ${config.cci_period}` : "本次停用，不增加 CCI 進場條件"],
    ["SAR 進場角色", "單獨指標與指標組合", config.entry_sar_confirmation ? "同時啟用額外共用方向確認" : "不作共用濾網；未包含 SAR 的組合不受 SAR 限制"],
  ] : []),
  ["進場觸發", metadata.entry_trigger, "每根收盤符合完整條件，下一根開盤新增一筆"],
  ["倉位模型", metadata.position_model, "每筆倉位獨立記錄進場價與停損停利"],
  ["出場規則", metadata.exit_policy, longShortEngine ? "多單下 5% 停損／上 5% 停利；空單方向相反，各筆全平" : "只依個別進場價下 5%／上 5% 全數平倉"],
  ...(cashSizingEngine ? [
    ["下單方式", sizingPolicy.mode, cashFractionSizing ? `每筆名義額＝開倉當下可用現金×${cashFractionLabel}` : "每筆依固定名義額覆寫下單"],
    ["下單資金基準", "每次開倉前可用現金", "先結算開盤已觸發的舊倉出場，再於各筆開倉前重新取現金；不含未平倉本金或浮盈"],
    ["進場費用", "另扣", "名義額以外另付進場費；同開盤若有多筆下單，後筆依前筆扣款後現金重新計算"],
  ] : []),
] : [
  ["資料開始", utcText(metadata.data_start), `UTC；OKX ${symbol} 1 小時 OHLCV`],
  ["資料結束", utcText(metadata.data_end), "UTC"],
  ["K 線數", numberOrNull(metadata.bars), "根"],
  ["樣本外起點", utcText(metadata.out_of_sample_start), "UTC"],
  ["OOS 比例", oosRatio ?? null, "最後一段資料；Full、OOS 各自重設初始資金"],
  ["執行時間", metadata.run_timestamp_utc ? utcText(metadata.run_timestamp_utc) : "未記錄", "UTC"],
  ["策略數", catalog.length, Object.entries(counts).map(([layer, count]) => `${layer}：${count}`).join("；")],
  ["交易方向", longOnly ? "只做多" : "A／B／C 做多；D 可做空", "以本次執行規則為準，舊報表保留當時設定"],
];
const settingRows = [
  ...contextRows,
  ...Object.entries(config).map(([key, value]) => [key, value ?? (cashSizingEngine && key === "fixed_trade_notional" ? "停用（依可用現金比例）" : "依風險計算"), parameterLabels[key] ? parameterLabels[key].join("；") : ""]),
];
const settingsLast = 5 + settingRows.length;
assumptions.getRange(`A6:C${settingsLast}`).values = settingRows;
assumptions.getRange(`A6:C${settingsLast}`).format = { font: { name: font, size: 10, color: "#111827" }, verticalAlignment: "center", rowHeight: 30 };
assumptions.getRange(`C6:C${settingsLast}`).format.wrapText = true;
assumptions.getRange(`B6:B${settingsLast}`).format.numberFormat = "0.########";
settingRows.forEach((row, index) => {
  if (row[1] instanceof Date) {
    assumptions.getRange(`B${index + 6}`).format.numberFormat = "yyyy-mm-dd hh:mm";
  }
  if (typeof row[1] === "number" && Number.isInteger(row[1])) {
    assumptions.getRange(`B${index + 6}`).format.numberFormat = "#,##0";
  }
  // These specific descriptions need three lines at the established C width.
  // Resolve by key so later Config ordering changes cannot target a wrong row.
  if (["cci_period", "risk_short_filter_enabled", "entry_sar_confirmation"].includes(row[0])) {
    assumptions.getRange(`A${index + 6}:C${index + 6}`).format.rowHeight = 48;
  }
});
assumptions.getRange(`B${6 + contextRows.findIndex(row => row[0] === "OOS 比例")}`).format.numberFormat = "0.0%";
const ratioFields = new Set(["trade_cash_fraction", "fee_rate", "slippage_rate", "risk_per_trade", "max_stop_loss_pct", "take_profit_pct", "take_profit_fraction", "overbought_take_profit_fraction", "hourly_loss_limit", "target_annual_volatility", "min_volatility_scale"]);
Object.keys(config).forEach((key, index) => {
  const row = 6 + contextRows.length + index;
  if (ratioFields.has(key)) assumptions.getRange(`B${row}`).format.numberFormat = "0.00%";
  if (["initial_cash", "fixed_trade_notional", "min_notional"].includes(key)) assumptions.getRange(`B${row}`).format.numberFormat = '"$"#,##0.00';
});
assumptions.tables.add(`A5:C${settingsLast}`, true, "RunSettingsTable");
assumptions.freezePanes.freezeRows(5);
const notesStart = settingsLast + 3;
assumptions.getRange(`A${notesStart}:C${notesStart}`).format = { fill: "#DCE6F1", font: { name: font, size: 10, bold: true, color: "#1F2937" } };
assumptions.getRange(`A${notesStart}`).values = [["策略與模型說明"]];
const notes = longShortEngine ? [
  `A 比較 MACD、RSI、布林通道、SAR 四個單獨指標；B 比較全部精確的 2／3／4 指標組合。各組獨立從 $${Number(config.initial_cash).toLocaleString("en-US")} 開始，結果不能加總視為同一帳戶。`,
  `本次${shortsActive ? "允許全部 45 組對稱做多／做空" : "停用空單，只做多"}。每根收盤完整條件成立，下一根開盤新增一筆名義額為${orderNotionalText}的獨立倉位；同組可同時持有多筆${shortsActive ? "多空" : "多單"}倉，不自動反轉。`,
  `多單：MACD 高於訊號、RSI≤${config.rsi_entry_oversold}、收盤≤布林下軌、收盤>SAR。空單各項對稱：MACD 低於訊號、RSI≥${config.rsi_entry_overbought}、收盤≥布林上軌、收盤<SAR；依各組指定指標取交集並套用設定距離。`,
  `共用進場濾網：EMA ${config.entry_trend_ema_period ?? 0}（0 停用）、SAR 確認 ${config.entry_sar_confirmation ?? false}、方向確認 ${config.entry_rebound_confirmation ?? false}。多單向上、空單向下對稱判定，僅用於進場。`,
  ...(cciFilterEngine || cciEnabled ? [cciFilterText,
    "CCI 不是第五個組合指標，45 組數目不變。CCI 採當根收盤數值的含等號狀態門檻，不要求穿越；資料不足、非有限值或同視窗平均偏差為零時，啟用濾網即禁止該次進場。不產生 CCI 出場。"] : []),
  `C 對每個 A/B 條件加上成交量濾網：MA${config.volume_period}、${config.entry_volume_multiple} 倍以上。D 再加市況：D 允許做多市況：${dLongEntryLabel}；D 允許做空市況：${dShortEntryLabel}${shortsActive ? "" : "（本次空單停用）"}。`,
  "原指標、共用濾網及成交量仍須全部成立。D 市場狀態只控制新進場，不決定持倉出場；risk 僅擋 D 雙向新進場，A/B/C 沒有這個 risk 禁入門檻。",
  `市況原分類公式不變，進場市況延遲 ${metadata.entry_regime_lag_bars} 根：前根判市況、本根收盤產生訊號、下一根開盤成交。牛熊市不是自動買賣指令。`,
  `全部 45 組：熊市做多／牛市做空均須額外成交量≥均量 ${countertrendPolicy.volume_multiple} 倍${countertrendPolicy.direction_confirmation ? "，並確認多單收盤高於前收、空單收盤低於前收" : "；本次逆勢方向確認停用"}。順勢及盤整仍依原各組條件，D 的 risk 禁入規則另行適用。`,
  ...(riskShortEngine ? [`risk 背景空單額外確認${riskShortPolicy.enabled ? "啟用" : "停用"}：${riskShortPolicy.enabled ? `原指標與濾網外，還需成交量≥均量 ${riskShortPolicy.volume_multiple} 倍，且收盤<前收` : "本次不增加 risk 空單的量與方向門檻"}。不改多單；D 仍擋 risk 雙向新進場，A/B/C 只額外限制 risk 空單。`] : []),
  `每筆多單或空單都保留該筆名義額本金，進場費在本金以外另扣。${cashFractionSizing ? `每次開倉前重新取可用現金×${cashFractionLabel}；同開盤後筆依前筆扣款後的現金重算，不以初始資金或帳戶權益計算。` : `每筆本金固定 $${config.fixed_trade_notional}。`}空單賣出所得不作可用現金；現金不足跳過、不縮單、不借款、不重複使用浮盈。`,
  "前 3 年只作指標歷史，零交易且不計入報酬；後 3 年為主要交易期（Full）。指標只使用當下與過去資料，交易期間持續更新。",
  `唯一出場：多單各筆成交進場價下方 ${config.max_stop_loss_pct * 100}% 停損、上方 ${config.take_profit_pct * 100}% 停利；空單上方 ${config.max_stop_loss_pct * 100}% 停損、下方 ${config.take_profit_pct * 100}% 停利，觸發僅該筆全部平倉。`,
  "百分比是價格門檻，不是扣費後淨報酬。跳空按開盤價再計滑價／費用；開盤在門檻內且同根雙觸及時，停損優先。",
  "回測期末不強制平倉。未平倉按最後收盤估值，僅計已發生的進場費，不預扣尚未發生的出場費或滑價。",
  "期末權益＝初始資金＋已實現損益＋未實現損益＝現金＋部位結算價值。未平倉的進場費列入未實現損益。",
  "部位結算價值：多單＝數量×最後收盤；空單＝保留本金＋數量×（進場價－最後收盤）。空單保留本金不屬可用現金，也不是額外收益。",
  "空單以現貨 OHLCV 近似衍生品損益，未計資金費率、借貸、清算、基差、交易所保證金與實際撮合限制，不是 OKX 實盤結果。",
  "已平倉筆數與勝率只計已結束倉位。新開倉筆數＝已平倉筆數＋期末未平倉數；多空分別統計，在場時間計至少一筆持倉的小時。",
  "OOS 僅後 3 年的末 30% 獨立對照，另從初始資金與空倉開始；與 Full 期間重疊，且歷史資料已檢視過，並非全新 holdout。",
  "無法計算的 Sharpe、Profit Factor 留白；沒有交易時的報酬率與交易次數仍顯示 0。報酬正值綠底、負值紅底，零值中性。",
  sarRoleText,
  "Excel 摘要外，逐筆多空交易、未平倉與逐小時權益保留在本次 CSV。",
  "資料來源：本次 summary.csv、strategy_catalog.csv、run_metadata.json；價格資料由 OKX 公開 OHLCV 取得。",
  "OKX API 文件：https://www.okx.com/docs-v5/en/",
] : multiPosition ? [
  "A 比較四個獨立指標；B 比較全部精確的 2／3／4 指標組合。45 組各自從 $10,000 開始，結果不能加總視為同一帳戶。",
  `共用進場濾網：EMA ${config.entry_trend_ema_period ?? 0}（0 停用）、SAR 方向確認 ${config.entry_sar_confirmation ?? false}、反彈確認 ${config.entry_rebound_confirmation ?? false}。`,
  `C 對每個 A/B 條件加上成交量濾網：MA${config.volume_period}、${config.entry_volume_multiple} 倍以上。D 允許做多市況：${dLongEntryLabel}；原指標、共用濾網及成交量仍須全部成立。`,
  `每根收盤完整條件成立，下一根開盤新增 $${config.fixed_trade_notional} 多單；同一組可同時持有多筆。D 市場狀態只控制新進場，不決定持倉出場。risk 僅擋 D 新進場，A/B/C 不套用市況 gate。${dLongEntryStates.includes("bear") ? "熊市不自動買，仍須原條件，不做空。" : "熊市不允許 D 新進場，不做空。"}`,
  `每筆需支付 $${config.fixed_trade_notional} 本金與進場手續費。現金不足則跳過該次進場，不縮小下單、不借款、不以浮盈當現金。`,
  "前 3 年只作指標歷史，零交易且不計入報酬；後 3 年為主要交易期（Full）。指標只使用當下與過去資料，交易期間持續更新。",
  `唯一出場條件：各筆實際成交進場價下方 ${config.max_stop_loss_pct * 100}% 停損或上方 ${config.take_profit_pct * 100}% 停利，觸發即全部平倉。`,
  "百分比是價格門檻，不是扣費後淨報酬。跳空按開盤價再計滑價／費用；開盤在門檻內且同根雙觸及時，停損優先。",
  "回測期末不強制平倉。未平倉按最後收盤估值，僅計已發生的進場費，不預扣尚未發生的出場費或滑價。",
  "期末權益＝初始資金＋已實現損益＋未實現損益；期末現金不含未平倉市值。未平倉的進場費列入未實現損益。",
  "已平倉筆數與勝率只計已結束倉位。新開倉筆數＝已平倉筆數＋期末未平倉數；在場時間只計至少有一筆持倉的小時。",
  "OOS 僅後 3 年的末 30% 獨立對照，另從初始資金與空倉開始；與 Full 期間重疊，且歷史資料已檢視過，並非全新 holdout。",
  "無法計算的 Sharpe、Profit Factor 留白；沒有交易時的報酬率與交易次數仍顯示 0。",
  "報酬率明確顯示正負號：正值綠底、負值紅底；零值維持中性底色。",
  sarRoleText,
  "Excel 包含結果摘要、部位統計、策略與參數；逐筆交易、未平倉與逐小時權益保留在本次輸出的 CSV。",
  "資料來源：本次 summary.csv、strategy_catalog.csv、run_metadata.json；價格資料由 OKX 公開 OHLCV 取得。",
  "OKX API 文件：https://www.okx.com/docs-v5/en/",
] : [
  "A 比較四個獨立指標；B 比較全部精確的 2／3／4 指標組合。",
  `共用進場濾網：EMA ${config.entry_trend_ema_period ?? 0}（0 停用）、SAR 方向確認 ${config.entry_sar_confirmation ?? false}、反彈確認 ${config.entry_rebound_confirmation ?? false}。所有濾網先加入完整條件，再取 false→true 進場；不改出場。`,
  `C 對每個 A/B 條件加上成交量濾網：MA${config.volume_period}、${config.entry_volume_multiple} 倍以上。未加入 Volume Bonus 加碼。`,
  longOnly ? "所有策略只做多。D 為 C 加上市場狀態：牛市／盤整可做多，熊市／風險不進場並於下根開盤退出多單，不反轉做空。" : "D 為 C 加上市場狀態：牛市僅做多、熊市僅對稱做空、盤整可雙向交易、風險狀態不進場。",
  longOnly ? "已取消所有空單入口及多轉空反轉交易。歷史報表仍保留當時的交易方向，不代表本次設定。" : "D 空單使用現貨 OHLCV 模擬合約損益，未包含資金費率、清算、借貸或交易所保證金規則。",
  fixedStop ? `以成交進場價為基準：下方 ${config.max_stop_loss_pct * 100}% 固定停損，上方 ${config.take_profit_pct * 100}% 停利，停利平倉 ${config.take_profit_fraction * 100}%。ATR 不調整固定停損。` : `出場共用 SAR、${config.stop_atr_multiple} ATR／${config.max_stop_loss_pct * 100}% 停損、${config.take_profit_pct * 100}% 停利（平倉 ${config.take_profit_fraction * 100}%）與${config.max_holding_hours}小時持倉上限。`,
  ...(longOnly ? [
    `RSI／布林極端部分減倉${config.rsi_bb_exit_enabled ? "已啟用" : "已關閉"}。SAR、${config.max_holding_hours} 小時持倉上限、市場狀態與每小時虧損保護仍可能提前平倉。`,
    "百分比是價格門檻，扣除滑價／手續費後的淨報酬可能不同。跳空以開盤價成交；棒內雙觸及且開盤在區間內時，採停損優先。",
  ] : []),
  "Full 是完整期間；OOS 是尾段樣本外期間，兩者各自從初始資金開始，使用同一組參數。",
  "無法計算的 Sharpe、Profit Factor 留白；沒有交易時的報酬率與交易次數仍顯示 0。",
  "報酬率明確顯示正負號：正值綠底、負值紅底；零值維持表格中性底色，不代表獲利。",
  "Excel 包含結果摘要、策略與參數；逐筆交易和逐小時權益保留在本次輸出的 CSV。",
  "資料來源：本次 summary.csv、strategy_catalog.csv、run_metadata.json；價格資料由 OKX 公開 OHLCV 取得。",
  "OKX API 文件：https://www.okx.com/docs-v5/en/",
];
for (let index = 0; index < notes.length; index += 1) {
  const row = notesStart + 1 + index;
  assumptions.getRange(`A${row}:C${row}`).merge();
  assumptions.getRange(`A${row}`).values = [[notes[index]]];
  assumptions.getRange(`A${row}:C${row}`).format = { font: { name: font, size: 10, color: "#374151" }, wrapText: true, verticalAlignment: "center", rowHeight: multiPosition && notes[index].length > 80 ? 44 : 34 };
}
setWidths(assumptions, { A: 245, B: 280, C: 360 });

// Formula-linked side-by-side comparison for the actual selected strategies.
const money = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const sizingText = cashFractionSizing ? `每筆可用現金 ${cashFractionLabel}（費用另扣）` : config.fixed_trade_notional == null ? "依風險計算部位" : `每筆 $${money.format(config.fixed_trade_notional)}`;
const oosText = oosRatio == null ? "尾段樣本外" : `${(oosRatio * 100).toFixed(1).replace(/\.0$/, "")}% ${multiPosition ? "對照" : "樣本外"}`;
applyTitle(overview, `${symbol} 1 小時回測總覽`, multiPosition
  ? `每組初始 $${money.format(config.initial_cash)}；${sizingText}；${longShortEngine ? (shortsActive ? "多空獨立倉位；" : "空單停用；") : ""}前 3 年計算指標，後 3 年交易；Full 與尾段 ${oosText} 並列。`
  : `初始 $${money.format(config.initial_cash)}；${sizingText}；${catalog.length} 個策略，Full 與 ${oosText} 結果並列。`, overviewEnd);
overview.getRange(`A6:${overviewEnd}6`).values = [[
  "策略", "層級", "指標組合", "量價", "市場狀態",
  ...(multiPosition ? ["後3年期末權益", "後3年報酬", "後3年 Sharpe", "後3年最大回撤", "後3年已平倉", "OOS 期末權益", "OOS 報酬", "OOS Sharpe", "OOS 最大回撤", "OOS 已平倉", "後3年已平多單", "後3年已平空單", "後3年未平倉", "後3年浮損益 USD", "後3年最高倉位", "後3年新開倉"]
    : ["完整期末資金", "完整報酬", "完整 Sharpe", "完整最大回撤", "完整交易", "OOS 期末資金", "OOS 報酬", "OOS Sharpe", "OOS 最大回撤", "OOS 交易", "完整多單", "完整空單"]),
  ...(longShortEngine ? ["後3年未平多單", "後3年未平空單"] : []),
]];
styleHeader(overview.getRange(`A6:${overviewEnd}6`));
const overviewStart = 7;
const overviewRows = catalog.map((row) => [row.strategy, row.layer, row.components, (row.volume_filter === "True" || row.volume_filter === "true") ? "是" : "否", (row.regime_filter === "True" || row.regime_filter === "true") ? "是" : "否"]);
overview.getRange(`A${overviewStart}:E${overviewStart + overviewRows.length - 1}`).values = overviewRows;
for (let rowIndex = 0; rowIndex < overviewRows.length; rowIndex += 1) {
  const excelRow = overviewStart + rowIndex;
  const strategy = catalog[rowIndex].strategy;
  const fullRow = detailRowByKey.get(`${strategy}|full`);
  const oosRow = detailRowByKey.get(`${strategy}|oos`);
  const link = (column, row) => `='結果明細'!${column}${row}`;
  const optionalLink = (column, row) => `=IF(ISNUMBER('結果明細'!${column}${row}),'結果明細'!${column}${row},\"\")`;
  overview.getRange(`F${excelRow}:${overviewEnd}${excelRow}`).formulas = [[
    link("H", fullRow), link("I", fullRow), optionalLink("R", fullRow), link("Q", fullRow), link("L", fullRow),
    link("H", oosRow), link("I", oosRow), optionalLink("R", oosRow), link("Q", oosRow), link("L", oosRow),
    link("M", fullRow), link("N", fullRow),
    ...(multiPosition ? [link("W", fullRow), link("V", fullRow), link("Y", fullRow), link("X", fullRow)] : []),
    ...(longShortEngine ? [link("AA", fullRow), link("AB", fullRow)] : []),
  ]];
}
overview.getRange(`A${overviewStart}:${overviewEnd}${overviewStart + overviewRows.length - 1}`).format.font = { name: font, size: 10, color: "#111827" };
overview.getRange(`A${overviewStart}:E${overviewStart + overviewRows.length - 1}`).format.horizontalAlignment = "left";
overview.getRange(`F${overviewStart}:${overviewEnd}${overviewStart + overviewRows.length - 1}`).format.horizontalAlignment = "right";
overview.getRange(`F${overviewStart}:${overviewEnd}${overviewStart + overviewRows.length - 1}`).format.font.color = "#008000";
overview.getRange(`F${overviewStart}:F${overviewStart + overviewRows.length - 1}`).format.numberFormat = "\"$\"#,##0.0000;(\"$\"#,##0.0000);-";
styleReturnRange(overview.getRange(`G${overviewStart}:G${overviewStart + overviewRows.length - 1}`));
overview.getRange(`H${overviewStart}:H${overviewStart + overviewRows.length - 1}`).format.numberFormat = "0.000";
overview.getRange(`I${overviewStart}:I${overviewStart + overviewRows.length - 1}`).format.numberFormat = "0.00000%;-0.00000%;0.00000%";
overview.getRange(`J${overviewStart}:J${overviewStart + overviewRows.length - 1}`).format.numberFormat = "#,##0";
overview.getRange(`K${overviewStart}:K${overviewStart + overviewRows.length - 1}`).format.numberFormat = "\"$\"#,##0.0000;(\"$\"#,##0.0000);-";
styleReturnRange(overview.getRange(`L${overviewStart}:L${overviewStart + overviewRows.length - 1}`));
overview.getRange(`M${overviewStart}:M${overviewStart + overviewRows.length - 1}`).format.numberFormat = "0.000";
overview.getRange(`N${overviewStart}:N${overviewStart + overviewRows.length - 1}`).format.numberFormat = "0.00000%;-0.00000%;0.00000%";
overview.getRange(`O${overviewStart}:Q${overviewStart + overviewRows.length - 1}`).format.numberFormat = "#,##0";
if (multiPosition) {
  overview.getRange(`R${overviewStart}:U${overviewStart + overviewRows.length - 1}`).format.numberFormat = "#,##0";
  overview.getRange(`S${overviewStart}:S${overviewStart + overviewRows.length - 1}`).format.numberFormat = '"$"#,##0.0000;-"$"#,##0.0000;"$"0.0000';
}
if (longShortEngine) overview.getRange(`V${overviewStart}:W${overviewStart + overviewRows.length - 1}`).format.numberFormat = "#,##0";
overview.tables.add(`A6:${overviewEnd}${overviewStart + overviewRows.length - 1}`, true, "OverviewTable");
overview.freezePanes.freezeRows(6);
overview.freezePanes.freezeColumns(1);
setWidths(overview, { A: 240, B: 55, C: 150, D: 65, E: 75, F: 105, G: 83, H: 74, I: 88, J: 78, K: 105, L: 83, M: 74, N: 88, O: 78, P: 75, Q: 75 });
if (multiPosition) setWidths(overview, { A: 300, F: 120, J: 90, P: 100, Q: 100, R: 100, S: 140, T: 110, U: 100 });
if (longShortEngine) setWidths(overview, { V: 110, W: 110 });

// Separate readers can inspect direction-level P&L and actual cash constraints
// without widening the established overview/detail layouts.
const capitalHeader = directionDiagnostics.length + 10;
const capitalStart = capitalHeader + 1;
function diagnosticNumber(row, field) {
  const value = numberOrNull(row[field]);
  if (value === null) throw new Error(`Missing direction metric ${diagnosticKey(row)}/${field}`);
  return value;
}
if (directions) {
  applyTitle(directions, "多空損益與資金使用", "每個策略／樣本的多空拆解（USD）。同一策略多空共用資金，不能當成兩個獨立帳戶。", "O");
  directions.getRange("A5:O5").values = [["策略", "樣本", "方向", "已平倉筆數", "勝率", "平倉毛損益", "平倉進場費", "平倉出場費", "平倉總費用", "已實現淨損益", "期末未平倉", "未平毛損益", "未平進場費", "未實現淨損益", "總淨損益"]];
  styleHeader(directions.getRange("A5:O5"));
  const pnlRows = directionDiagnostics.map(row => [row.strategy, row.sample, row.side === "long" ? "多單" : "空單",
    diagnosticNumber(row, "closed_trades"), numberOrNull(row.win_rate_pct, 0.01), diagnosticNumber(row, "gross_pnl"),
    diagnosticNumber(row, "closed_entry_fees"), diagnosticNumber(row, "exit_fees"), null, null,
    diagnosticNumber(row, "open_positions"), diagnosticNumber(row, "unrealized_gross_pnl"), diagnosticNumber(row, "open_entry_fees"), null, null]);
  const last = 5 + pnlRows.length;
  directions.getRange(`A6:O${last}`).values = pnlRows;
  for (let index = 0; index < pnlRows.length; index += 1) {
    const row = index + 6;
    directions.getRange(`I${row}:J${row}`).formulas = [[`=SUM(G${row}:H${row})`, `=F${row}-I${row}`]];
    directions.getRange(`N${row}:O${row}`).formulas = [[`=L${row}-M${row}`, `=SUM(J${row},N${row})`]];
  }
  directions.getRange(`A6:O${last}`).format = { font: { name: font, size: 10, color: "#111827" }, verticalAlignment: "center", rowHeight: 22 };
  directions.getRange(`D6:O${last}`).format.horizontalAlignment = "right";
  directions.getRange(`D6:D${last}`).format.numberFormat = "#,##0";
  directions.getRange(`E6:E${last}`).format.numberFormat = "0.00%";
  directions.getRange(`F6:O${last}`).format.numberFormat = '"$"#,##0.0000;-"$"#,##0.0000;"$"0.0000';
  directions.getRange(`K6:K${last}`).format.numberFormat = "#,##0";
  for (const column of ["J", "N", "O"]) styleSignedMoney(directions.getRange(`${column}6:${column}${last}`));
  directions.tables.add(`A5:O${last}`, true, "DirectionPnlTable");

  directions.getRange(`A${capitalHeader - 2}`).values = [["下單嘗試與資金限制"]];
  directions.getRange(`A${capitalHeader - 2}:L${capitalHeader - 2}`).format.font = { name: font, size: 12, bold: true, color: "#1F2937" };
  directions.getRange(`A${capitalHeader}:L${capitalHeader}`).values = [["策略", "樣本", "方向", "新開倉筆數", "下單嘗試", "資金不足跳過", "現金拒單率", "平均持倉筆數", "平均保留本金", "有倉快照數", "多空同持快照", "多空同持比例"]];
  styleHeader(directions.getRange(`A${capitalHeader}:L${capitalHeader}`));
  const capitalRows = directionDiagnostics.map(row => [row.strategy, row.sample, row.side === "long" ? "多單" : "空單",
    diagnosticNumber(row, "entries_count"), diagnosticNumber(row, "entry_attempts"), diagnosticNumber(row, "entries_rejected_cash"), null,
    diagnosticNumber(row, "mean_positions"), null, diagnosticNumber(row, "active_bars"), diagnosticNumber(row, "both_sides_bars"), numberOrNull(row.both_sides_time_pct, 0.01)]);
  const capitalLast = capitalHeader + capitalRows.length;
  directions.getRange(`A${capitalStart}:L${capitalLast}`).values = capitalRows;
  const notionalRow = 6 + contextRows.length + Object.keys(config).indexOf("fixed_trade_notional");
  if (cashSizingEngine) {
    directions.getRange(`N${capitalHeader}:O${capitalHeader}`).values = [["本金快照總和 USD", "快照根數"]];
    styleHeader(directions.getRange(`N${capitalHeader}:O${capitalHeader}`));
    directions.getRange(`N${capitalStart}:O${capitalLast}`).values = directionDiagnostics.map(source => [
      diagnosticNumber(source, "locked_principal_sum"), diagnosticNumber(source, "snapshot_bars")]);
    directions.getRange(`N${capitalStart}:O${capitalLast}`).format = {
      font: { name: font, size: 10, color: "#111827" }, horizontalAlignment: "right", verticalAlignment: "center", rowHeight: 22,
    };
    directions.getRange(`N${capitalStart}:N${capitalLast}`).format.numberFormat = '"$"#,##0.0000';
    directions.getRange(`O${capitalStart}:O${capitalLast}`).format.numberFormat = "#,##0";
  }
  for (let index = 0; index < capitalRows.length; index += 1) {
    const row = capitalStart + index;
    directions.getRange(`G${row}`).formulas = [[`=IF(E${row}=0,"",F${row}/E${row})`]];
    directions.getRange(`I${row}`).formulas = [[cashSizingEngine
      ? `=IF(O${row}=0,"",N${row}/O${row})`
      : `=H${row}*'設定與假設'!$B$${notionalRow}`]];
  }
  directions.getRange(`A${capitalStart}:L${capitalLast}`).format = { font: { name: font, size: 10, color: "#111827" }, verticalAlignment: "center", rowHeight: 22 };
  directions.getRange(`D${capitalStart}:L${capitalLast}`).format.horizontalAlignment = "right";
  directions.getRange(`D${capitalStart}:F${capitalLast}`).format.numberFormat = "#,##0";
  directions.getRange(`G${capitalStart}:G${capitalLast}`).format.numberFormat = "0.00%";
  directions.getRange(`H${capitalStart}:H${capitalLast}`).format.numberFormat = "0.0000";
  directions.getRange(`I${capitalStart}:I${capitalLast}`).format.numberFormat = '"$"#,##0.0000';
  directions.getRange(`J${capitalStart}:K${capitalLast}`).format.numberFormat = "#,##0";
  directions.getRange(`L${capitalStart}:L${capitalLast}`).format.numberFormat = "0.00%";
  directions.tables.add(`A${capitalHeader}:L${capitalLast}`, true, "DirectionCapitalTable");
  directions.freezePanes.freezeRows(5);
  directions.freezePanes.freezeColumns(1);
  setWidths(directions, { A: 300, B: 65, C: 65, D: 100, E: 95, F: 125, G: 115, H: 115, I: 130, J: 135, K: 120, L: 130, M: 115, N: 135, O: 135, P: 24, Q: 690 });
  directions.getRange("Q5:Q12").values = [["統計口徑"], ["損益以方向拆分，包含手續費及成交滑價。未平倉不預扣未發生的出場費。"],
    ["每組多空共用同一筆資金；拒單是條件已合格但開盤現金不足，不代表那筆必然能獲利。"],
    ["現金拒單率＝資金不足跳過／下單嘗試；沒有嘗試時留白，不顯示為 0%。"],
    ["平均持倉與有倉／同持時間為逐小時收盤快照，不是精確棒內持倉時間。"],
    ["多空同持快照／比例是同組同樣本的共同統計，兩方向重複列示，不可相加。"],
    ["各組初始資金獨立，Full／OOS 期間重疊；不同策略或樣本的損益不能加總成組合報酬。"],
    [cashSizingEngine ? "平均保留本金＝N 欄實際本金快照總和／O 欄快照根數，不以持倉筆數乘固定額。" : "來源：本次 direction_diagnostics.csv；損益費用與平均保留本金使用表內公式重算。"]];
  if (cashSizingEngine) {
    directions.getRange("Q13").values = [["來源：本次 direction_diagnostics.csv；N／O 欄為實際本金快照來源值，I 欄以公式重算。"]];
    directions.getRange("Q13").format = { font: { name: font, size: 10, color: "#374151" }, wrapText: false, verticalAlignment: "center" };
  }
  directions.getRange("Q5:Q12").format = { font: { name: font, size: 10, color: "#374151" }, wrapText: false, verticalAlignment: "center" };
}

if (versionComparison) {
  if (baselineComparison.length !== typedResults.length || new Set(baselineComparison.map(row => `${row.strategy}|${row.sample}`)).size !== typedResults.length) {
    throw new Error("Expected unique baseline comparison for every current strategy/sample");
  }
  applyTitle(versionComparison, cciFilterEngine ? "進場濾網調整前後比較" : cashSizingEngine ? "參數與下單方式前後比較" : "risk 空單調整前後比較", cciFilterEngine
    ? "同資料與指定基準的歷史比較。實際參數變更逐項列於右側；同時修改多項時，不能將差額歸因於單一參數。"
    : cashSizingEngine ? "同資料的歷史結果。本次改為每次下單前重算名義額，與指定基準比較；不是全新樣本或即時重算行情。"
    : "同資料與資金設定的歷史結果。僅改 risk 背景空單放量／下跌確認；不是全新樣本或即時重算行情。", "M");
  versionComparison.getRange("A5:M5").values = [["策略", "樣本", "原報酬", "新報酬", "報酬差（百分點）", "原期末權益", "新期末權益", "權益差 USD", "原最大回撤", "新最大回撤", "原平倉腿", "新平倉腿", "平倉腿差"]];
  styleHeader(versionComparison.getRange("A5:M5"));
  baselineComparison.forEach((source, index) => {
    const row = index + 6, detailRow = detailRowByKey.get(`${source.strategy}|${source.sample}`);
    if (!detailRow) throw new Error("Baseline comparison key is absent from current results");
    versionComparison.getRange(`A${row}:M${row}`).values = [[source.strategy, source.sample,
      numberOrNull(source.baseline_total_return_pct, 0.01), null, null, numberOrNull(source.baseline_final_equity), null, null,
      numberOrNull(source.baseline_max_drawdown_pct, 0.01), null, numberOrNull(source.baseline_closed_legs), null, null]];
    versionComparison.getRange(`D${row}:E${row}`).formulas = [[`='結果明細'!I${detailRow}`, `=(D${row}-C${row})*100`]];
    versionComparison.getRange(`G${row}:H${row}`).formulas = [[`='結果明細'!H${detailRow}`, `=G${row}-F${row}`]];
    versionComparison.getRange(`J${row}`).formulas = [[`='結果明細'!Q${detailRow}`]];
    versionComparison.getRange(`L${row}:M${row}`).formulas = [[`='結果明細'!K${detailRow}`, `=L${row}-K${row}`]];
  });
  const last = baselineComparison.length + 5;
  versionComparison.getRange(`A6:M${last}`).format = { font: { name: font, size: 10, color: "#111827" }, rowHeight: 22, verticalAlignment: "center" };
  versionComparison.getRange(`C6:M${last}`).format.horizontalAlignment = "right";
  styleReturnRange(versionComparison.getRange(`C6:D${last}`));
  styleReturnRange(versionComparison.getRange(`E6:E${last}`));
  versionComparison.getRange(`E6:E${last}`).format.numberFormat = "+0.00000;-0.00000;0.00000";
  versionComparison.getRange(`F6:H${last}`).format.numberFormat = '"$"#,##0.0000;-"$"#,##0.0000;"$"0.0000';
  versionComparison.getRange(`I6:J${last}`).format.numberFormat = "0.00000%;-0.00000%;0.00000%";
  versionComparison.getRange(`K6:M${last}`).format.numberFormat = "#,##0";
  versionComparison.tables.add(`A5:M${last}`, true, "RiskShortVersionComparison");
  versionComparison.freezePanes.freezeRows(5);
  versionComparison.freezePanes.freezeColumns(1);
  setWidths(versionComparison, { A: 300, B: 65, C: 100, D: 100, E: 140, F: 125, G: 125, H: 125, I: 115, J: 115, K: 100, L: 100, M: 100 });
  setWidths(versionComparison, { N: 24, O: 720 });
  versionComparison.getRange("O5:O8").values = [["比較口徑"], ["來源：本次 baseline_comparison.csv。原值為指定基準執行的靜態歷史結果，新值連到本次結果明細。"],
    ["Full 只交易後三年；OOS 是其中尾段重設帳戶對照，不是全新未見樣本。"],
    ["差額公式可更新，但此頁不會在 Excel 中重新跑行情；不同策略與樣本不可加總。"]];
  versionComparison.getRange("O5:O8").format = { font: { name: font, size: 10, color: "#374151" }, wrapText: false, verticalAlignment: "center" };
  if (cciFilterEngine) {
    const changeRows = [["實際參數變更（原值→新值）"],
      ...(comparisonChanges.length ? comparisonChanges.map(([key, value]) => [`${key} ${String(value.baseline)}→${String(value.current)}`]) : [["無已記錄的參數差異"]]),
      [comparisonChanges.length > 1 ? "本次同時修改多項參數，不是單變因實驗，不能將差額歸因於單一參數。" : "此頁僅列實際保存的參數差異，不是全新未見樣本的驗證。"]];
    versionComparison.getRange(`O9:O${8 + changeRows.length}`).values = changeRows;
    versionComparison.getRange(`O9:O${8 + changeRows.length}`).format = { font: { name: font, size: 10, color: "#374151" }, wrapText: false, verticalAlignment: "center" };
  }
  if (hasEntryComparison) {
    const header = entryComparisonHeader, start = header + 1, end = header + baselineComparison.length;
    versionComparison.getRange(`A${header - 2}`).values = [["實際進場筆數比較"]];
    versionComparison.getRange(`A${header - 2}:E${header - 2}`).format = { font: { name: font, size: 12, bold: true, color: "#1F2937" }, rowHeight: 24 };
    versionComparison.getRange(`A${header}:E${header}`).values = [["策略", "樣本", "原進場筆數", "新進場筆數", "進場筆數差"]];
    styleHeader(versionComparison.getRange(`A${header}:E${header}`));
    baselineComparison.forEach((source, index) => {
      const row = start + index, detailRow = detailRowByKey.get(`${source.strategy}|${source.sample}`);
      const oldEntries = numberOrNull(source.baseline_entries_count), newEntries = numberOrNull(source.current_entries_count);
      const currentResult = typedResults.find(result => result.strategy === source.strategy && result.sample === source.sample);
      if (newEntries !== null && newEntries !== currentResult.entriesCount) throw new Error("Current entry-count comparison does not match result detail");
      for (const value of [oldEntries, newEntries]) if (value !== null && (!Number.isInteger(value) || value < 0)) throw new Error("Invalid saved entry-count comparison");
      const delta = numberOrNull(source.delta_entries_count);
      if (oldEntries !== null && newEntries !== null && delta !== newEntries - oldEntries) throw new Error("Entry-count comparison delta does not reconcile");
      if ((oldEntries === null || newEntries === null) && delta !== null) throw new Error("Entry-count delta cannot be known without both entry counts");
      versionComparison.getRange(`A${row}:E${row}`).values = [[source.strategy, source.sample, oldEntries, null, null]];
      if (newEntries !== null) versionComparison.getRange(`D${row}`).formulas = [[`='結果明細'!X${detailRow}`]];
      versionComparison.getRange(`E${row}`).formulas = [[`=IF(AND(ISNUMBER(C${row}),ISNUMBER(D${row})),D${row}-C${row},"")`]];
    });
    versionComparison.getRange(`A${start}:E${end}`).format = { font: { name: font, size: 10, color: "#111827" }, rowHeight: 22, verticalAlignment: "center" };
    versionComparison.getRange(`C${start}:E${end}`).format.horizontalAlignment = "right";
    versionComparison.getRange(`C${start}:D${end}`).format.numberFormat = "#,##0";
    versionComparison.getRange(`E${start}:E${end}`).format.numberFormat = "+#,##0;-#,##0;0";
    versionComparison.tables.add(`A${header}:E${end}`, true, "EntryCountVersionComparison");
    const noteRow = Math.max(12, 11 + comparisonChanges.length);
    versionComparison.getRange(`O${noteRow}:O${noteRow + 2}`).values = [["進場筆數是實際成功開倉的獨立倉位數，含期末未平倉；不等於主表的已平倉腿數。"],
      ["未保存的歷史進場筆數與其差額留白，不以 0 代替。新筆數連到本次結果明細，差額由表內公式計算。"],
      ["未達條件不強制進場；門檻放寬不保證每組都增加成交或提高報酬。"]];
    versionComparison.getRange(`O${noteRow}:O${noteRow + 2}`).format = { font: { name: font, size: 10, color: "#374151" }, wrapText: false, verticalAlignment: "center" };
  }
}

// Optional comparison uses saved historical baseline results, not a second
// live model. Both sides keep the same cash, notional, exits, history and costs.
let comparisonSheet = null;
if (metadata.entry_filter_comparison) {
  const comparison = metadata.entry_filter_comparison;
  const baselineByKey = new Map(comparison.baseline_results.map(row => [`${row.strategy}|${row.sample}`, row]));
  comparisonSheet = workbook.worksheets.add("調整比較");
  comparisonSheet.showGridLines = false;
  applyTitle(comparisonSheet, "進場濾網調整比較", `共用設定：${comparison.selection.selected_profile}。只比較進場，不更動出場或資金；以下均為歷史回測結果。`, "M");
  comparisonSheet.getRange("A5:M5").values = [["策略", "樣本", "原期末資金", "新期末資金", "資金差額 USD", "原報酬", "新報酬", "報酬差（百分點）", "原交易", "新交易", "原最大回撤", "新最大回撤", "結果"]];
  styleHeader(comparisonSheet.getRange("A5:M5"));
  for (let i = 0; i < typedResults.length; i++) {
    const row = i + 6;
    const result = typedResults[i];
    const baseline = baselineByKey.get(`${result.strategy}|${result.sample}`);
    if (!baseline) throw Error(`Missing comparison baseline: ${result.strategy}/${result.sample}`);
    comparisonSheet.getRange(`A${row}:M${row}`).values = [[result.strategy, result.sample, Number(baseline.final_equity), null, null, Number(baseline.total_return_pct) / 100, null, null, Number(baseline.round_trips), null, Number(baseline.max_drawdown_pct) / 100, null, null]];
    comparisonSheet.getRange(`D${row}`).formulas = [[`='結果明細'!H${row}`]];
    comparisonSheet.getRange(`E${row}`).formulas = [[`=D${row}-C${row}`]];
    comparisonSheet.getRange(`G${row}`).formulas = [[`='結果明細'!I${row}`]];
    comparisonSheet.getRange(`H${row}`).formulas = [[`=(G${row}-F${row})*100`]];
    comparisonSheet.getRange(`J${row}`).formulas = [[`='結果明細'!L${row}`]];
    comparisonSheet.getRange(`L${row}`).formulas = [[`='結果明細'!Q${row}`]];
    comparisonSheet.getRange(`M${row}`).formulas = [[`=IF(J${row}=0,"無交易",IF(E${row}>0.00000001,IF(G${row}<0,"減虧","改善"),IF(E${row}<-0.00000001,"下降","相同")))`]];
  }
  const last = typedResults.length + 5;
  comparisonSheet.getRange(`A6:M${last}`).format = { font: { name: font, size: 10, color: "#111827" }, verticalAlignment: "center", rowHeight: 22 };
  comparisonSheet.getRange(`C6:L${last}`).format.horizontalAlignment = "right";
  comparisonSheet.getRange(`C6:E${last}`).format.numberFormat = '"$"#,##0.0000;-"$"#,##0.0000;"$"0.0000';
  styleReturnRange(comparisonSheet.getRange(`F6:G${last}`));
  comparisonSheet.getRange(`H6:H${last}`).format.numberFormat = "+0.00000;-0.00000;0.00000";
  comparisonSheet.getRange(`I6:J${last}`).format.numberFormat = "#,##0";
  comparisonSheet.getRange(`K6:L${last}`).format.numberFormat = "0.00000%;-0.00000%;0.00000%";
  comparisonSheet.tables.add(`A5:M${last}`, true, "EntryFilterComparison");
  comparisonSheet.freezePanes.freezeRows(5);
  comparisonSheet.freezePanes.freezeColumns(1);
  setWidths(comparisonSheet, { A: 240, B: 60, C: 110, D: 110, E: 110, F: 90, G: 90, H: 130, I: 75, J: 75, K: 100, L: 100, M: 65, O: 580 });
  comparisonSheet.getRange("O5").values = [["比較方法與限制"]];
  comparisonSheet.getRange("O6:O11").values = [["前 70% 分兩個連續區塊，只用這兩段選共同進場設定。"], ["末 30% 已在先前研究中看過，並非全新未見樣本。"], ["45 組指標高度重疊，各自重設資金，不能加總當作帳戶報酬。"], ["正報酬綠底、負報酬紅底；較少虧損不等於已經獲利。"], ["原值為研究開始前已保存的同資料、同部位與出場基準。"], ["修改程式後需重新跑回測，本表不會在 Excel 內重新計算行情。"]];
  comparisonSheet.getRange("O5:O11").format = { font: { name: font, size: 10 }, verticalAlignment: "center", wrapText: false };
}

workbook.recalculate();

if (directions) {
  const pnl = directions.getRange(`A6:O${directionDiagnostics.length + 5}`).values;
  const capital = directions.getRange(`A${capitalStart}:L${capitalStart + directionDiagnostics.length - 1}`).values;
  for (let index = 0; index < directionDiagnostics.length; index += 1) {
    const source = directionDiagnostics[index];
    for (const [column, field] of [[8, "closed_fees"], [9, "net_realized_pnl"], [13, "net_unrealized_pnl"], [14, "total_net_pnl"]]) {
      if (Math.abs(pnl[index][column] - diagnosticNumber(source, field)) > 1e-7) throw new Error(`Direction P&L does not reconcile: ${diagnosticKey(source)}/${field}`);
    }
    if (Math.abs(capital[index][8] - diagnosticNumber(source, "mean_locked_principal")) > 1e-7
        || diagnosticNumber(source, "entry_attempts") !== diagnosticNumber(source, "entries_count") + diagnosticNumber(source, "entries_rejected_cash")) {
      throw new Error(`Direction capital metrics do not reconcile: ${diagnosticKey(source)}`);
    }
  }
  for (const result of typedResults) {
    const sides = ["long", "short"].map(side => diagnosticByKey.get(`${result.strategy}|${result.sample}|${side}`));
    for (const [field, expected] of [["net_realized_pnl", result.realizedPnl], ["net_unrealized_pnl", result.unrealizedPnl],
      ["entries_count", result.entriesCount], ["entries_rejected_cash", result.entriesRejectedCash], ["open_positions", result.openPositions]]) {
      const sum = sides.reduce((total, row) => total + diagnosticNumber(row, field), 0);
      if (Math.abs(sum - expected) > 1e-7) throw new Error(`Combined direction metric does not reconcile: ${result.strategy}/${result.sample}/${field}`);
    }
  }
}
if (versionComparison) {
  const values = versionComparison.getRange(`A6:M${baselineComparison.length + 5}`).values;
  const checks = [[2, "baseline_total_return_pct", 0.01], [3, "current_total_return_pct", 0.01], [4, "return_change_pp", 1],
    [5, "baseline_final_equity", 1], [6, "current_final_equity", 1], [8, "baseline_max_drawdown_pct", 0.01],
    [9, "current_max_drawdown_pct", 0.01], [10, "baseline_closed_legs", 1], [11, "current_closed_legs", 1]];
  baselineComparison.forEach((source, index) => {
    checks.forEach(([column, field, scale]) => {
      const expected = numberOrNull(source[field], scale);
      if (expected === null || typeof values[index][column] !== "number" || Math.abs(values[index][column] - expected) > 1e-7) {
        throw new Error(`Baseline comparison does not reconcile: ${source.strategy}/${source.sample}/${field}`);
      }
    });
  });
}

// Reconcile the live formulas to the source results before saving every report.
for (let index = 0; index < catalog.length; index += 1) {
  const strategy = catalog[index].strategy;
  const expected = [fullByStrategy.get(strategy).finalEquity, oosByStrategy.get(strategy).finalEquity];
  const row = overviewStart + index;
  const actual = [overview.getRange(`F${row}`).values[0][0], overview.getRange(`K${row}`).values[0][0]];
  for (let sample = 0; sample < 2; sample += 1) {
    if (typeof actual[sample] !== "number" || Math.abs(actual[sample] - expected[sample]) > 1e-8) {
      throw new Error(`Final equity does not reconcile for ${strategy}`);
    }
  }
  if (multiPosition) {
    for (const result of [fullByStrategy.get(strategy), oosByStrategy.get(strategy)]) {
      if ([result.finalCash, result.realizedPnl, result.unrealizedPnl, result.openPositions,
        result.entriesCount, result.maxConcurrentPositions, result.entriesRejectedCash].some(value => value === null)) {
        throw new Error(`Missing multi-position metric for ${strategy}/${result.sample}`);
      }
      if (Math.abs(result.finalEquity - result.initialEquity - result.realizedPnl - result.unrealizedPnl) > 1e-7) {
        throw new Error(`Realized/unrealized equity does not reconcile for ${strategy}/${result.sample}`);
      }
      if (result.entriesCount !== result.roundTrips + result.openPositions || result.finalCash < -1e-8) {
        throw new Error(`Lot count or cash does not reconcile for ${strategy}/${result.sample}`);
      }
      if (longShortEngine) {
        if ([result.openLongPositions, result.openShortPositions, result.longEntriesCount,
          result.shortEntriesCount, result.shortCollateral].some(value => value === null)) {
          throw new Error(`Missing long/short metric for ${strategy}/${result.sample}`);
        }
        if (result.openPositions !== result.openLongPositions + result.openShortPositions
            || result.entriesCount !== result.longEntriesCount + result.shortEntriesCount
            || result.longEntriesCount !== result.longRoundTrips + result.openLongPositions
            || result.shortEntriesCount !== result.shortRoundTrips + result.openShortPositions
            || result.roundTrips !== result.longRoundTrips + result.shortRoundTrips
            || (!cashSizingEngine && Math.abs(result.shortCollateral - result.openShortPositions * config.fixed_trade_notional) > 1e-7)) {
          throw new Error(`Long/short lot counts or reserved principal do not reconcile for ${strategy}/${result.sample}`);
        }
        if (cashSizingEngine) {
          const suffix = result.sample === "oos" ? "_oos" : "";
          const openLots = await optionalCsv(`open_positions_${strategy}${suffix}.csv`);
          const shortPrincipal = openLots.filter(lot => lot.side === "short").reduce((sum, lot) => {
            const principal = numberOrNull(lot.notional_at_entry);
            if (principal === null || principal <= 0) throw new Error("Missing actual reserved short-lot principal");
            return sum + principal;
          }, 0);
          if (openLots.length !== result.openPositions || Math.abs(result.shortCollateral - shortPrincipal) > 1e-7) {
            throw new Error(`Actual open-lot reserved principal does not reconcile for ${strategy}/${result.sample}`);
          }
        }
      }
    }
  }
}
await fs.mkdir(outputDir, { recursive: true });
const formulaErrors = await workbook.inspect({ kind: "match", searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!", options: { useRegex: true, maxResults: 100 }, summary: "formula error scan" });
if (args.qa) {
  const overviewCheck = await workbook.inspect({ kind: "table", range: "回測總覽!A6:Q10", include: "values,formulas", tableMaxRows: 5, tableMaxCols: 17, maxChars: 2500 });
  console.log(overviewCheck.ndjson);
  console.log(formulaErrors.ndjson);
  const previewSpecs = [
    ["回測總覽", "A2:Q14", "overview_preview.png"],
    ["結果明細", "A2:S12", "detail_preview.png"],
    ["策略定義", "A2:E14", "catalog_preview.png"],
    ["設定與假設", "A2:C29", "assumptions_preview.png"],
    ["設定與假設", `A${notesStart}:C${notesStart + notes.length}`, "notes_preview.png"],
  ];
  if (multiPosition) {
    previewSpecs.push(["結果明細", "T5:Z16", "positions_preview.png"]);
    previewSpecs.push(["回測總覽", "P6:U17", "overview_positions_preview.png"]);
  }
  if (longShortEngine) {
    previewSpecs.push(["結果明細", "AA5:AE16", "long_short_preview.png"]);
    previewSpecs.push(["回測總覽", "P6:W17", "overview_long_short_preview.png"]);
  }
  if (directions) {
    previewSpecs.push(["多空與資金", "A2:O14", "direction_pnl_preview.png"]);
    previewSpecs.push(["多空與資金", `A${capitalHeader - 2}:L${capitalStart + 8}`, "direction_capital_preview.png"]);
    if (cashSizingEngine) previewSpecs.push(["多空與資金", `N${capitalHeader}:O${capitalStart + 8}`, "direction_principal_source_preview.png"]);
    previewSpecs.push(["多空與資金", cashSizingEngine ? "Q5:Q13" : "Q5:Q12", "direction_method_preview.png"]);
  }
  if (versionComparison) {
    previewSpecs.push(["改版比較", "A2:M14", "version_comparison_preview.png"]);
    previewSpecs.push(["改版比較", `O5:O${Math.max(10, 13 + comparisonChanges.length)}`, "version_comparison_method_preview.png"]);
    if (hasEntryComparison) previewSpecs.push(["改版比較", `A${entryComparisonHeader - 2}:E${entryComparisonHeader + 10}`, "version_comparison_entries_preview.png"]);
  }
  if (comparisonSheet) previewSpecs.push(["調整比較", "A2:M15", "comparison_preview.png"]);
  for (const [sheetName, range, filename] of previewSpecs) {
    if (args["qa-sheet"] && !args["qa-sheet"].includes(sheetName)) continue;
    const preview = await workbook.render({ sheetName, range, scale: 1.4, format: "png" });
    await fs.writeFile(path.join(outputDir, filename), new Uint8Array(await preview.arrayBuffer()));
  }
}
// Fail rather than distributing a workbook containing an Excel formula error.
if (/#REF!|#DIV\/0!|#VALUE!|#NAME\?|#N\/A|#NUM!|#NULL!|#SPILL!|#CALC!/.test(formulaErrors.ndjson.replace(/"searchTerm":"[^"]*"/g, ""))) {
  throw new Error(`Excel formula error: ${formulaErrors.ndjson}`);
}
const xlsx = await SpreadsheetFile.exportXlsx(workbook);
await xlsx.save(outputPath);
if (args.qa) {
  const exportedWorkbook = await SpreadsheetFile.importXlsx(await FileBlob.load(outputPath));
  const exportedCheck = await exportedWorkbook.inspect({ kind: "table", range: "回測總覽!A6:Q10", include: "values,formulas", tableMaxRows: 5, tableMaxCols: 17, maxChars: 2000 });
  console.log(exportedCheck.ndjson);
}
console.log(`Saved ${outputPath}`);
