import fs from "node:fs/promises";
import path from "node:path";
import crypto from "node:crypto";
import { FileBlob, SpreadsheetFile, Workbook } from "@oai/artifact-tool";

// Read-only saved-report QA. Temporary input edits are restored in memory;
// this script never exports or modifies the delivered workbook.
const directory = path.resolve(process.argv[2] ?? "");
if (!process.argv[2]) throw Error("Usage: verify_multi_report.mjs <backtest output directory>");
const receipt = JSON.parse(await fs.readFile(path.join(directory, "excel_export.json"), "utf8"));
const metadata = JSON.parse(await fs.readFile(path.join(directory, "run_metadata.json"), "utf8"));
const cciFilterEngine = metadata.engine_version === "multi_position_long_short_v6_cci_filter";
const cashSizingEngine = cciFilterEngine || metadata.engine_version === "multi_position_long_short_v5_cash_fraction";
const riskShortEngine = cashSizingEngine || metadata.engine_version === "multi_position_long_short_v4_risk_short_filter";
const longShortEngine = riskShortEngine || metadata.engine_version === "multi_position_long_short_v3";
const shortsActive = longShortEngine && metadata.position_direction === "long_short";
if ((!longShortEngine && metadata.engine_version !== "multi_position_brackets_v2") || metadata.exit_policy !== "fixed_brackets_only"
    || metadata.position_model !== "independent_lots" || metadata.entry_trigger !== "every_eligible_bar") {
  throw Error("Expected multi-position fixed-bracket report metadata");
}
const deletedConfigFields = ["risk_per_trade", "max_base_leverage", "min_notional", "stop_loss_mode", "stop_atr_multiple",
  "min_stop_distance_bps", "psar_exit_gap_bps", "max_holding_hours", "hourly_loss_limit", "cooldown_hours",
  "rsi_bb_exit_enabled", "take_profit_fraction", "overbought_rsi", "oversold_rsi", "overbought_take_profit_fraction",
  "target_annual_volatility", "volatility_window", "min_volatility_scale"];
for (const key of deletedConfigFields) if (key in metadata.config) throw Error(`Removed configuration still present: ${key}`);
const workbook = await SpreadsheetFile.importXlsx(await FileBlob.load(receipt.primary_path));
const csv = await Workbook.fromCSV(await fs.readFile(path.join(directory, "summary.csv"), "utf8"), { sheetName: "Source" });
const [header, ...rows] = csv.worksheets.getItem("Source").getUsedRange().values;
const source = rows.map(row => Object.fromEntries(header.map((key, i) => [key, row[i]])));
if (source.length !== 90) throw Error(`Expected 90 Full/OOS rows, got ${source.length}`);
async function csvRows(filename, required = false) {
  let contents;
  try { contents = await fs.readFile(path.join(directory, filename), "utf8"); }
  catch (error) { if (!required && error.code === "ENOENT") return []; throw error; }
  const imported = await Workbook.fromCSV(contents, { sheetName: "Source" });
  const [columns, ...data] = imported.worksheets.getItem("Source").getUsedRange().values;
  return data.map(row => Object.fromEntries(columns.map((field, index) => [field, row[index]])));
}
const diagnostics = longShortEngine ? await csvRows("direction_diagnostics.csv", riskShortEngine) : [];
const baselineRows = longShortEngine ? await csvRows("baseline_comparison.csv") : [];
const entryComparisonFields = ["baseline_entries_count", "current_entries_count", "delta_entries_count"];
const hasEntryComparison = baselineRows.some(row => entryComparisonFields.some(field => Object.hasOwn(row, field)));
const entryComparisonHeader = baselineRows.length + 10;
const comparisonChanges = Object.entries(metadata.baseline_comparison?.changed_config_fields ?? {});
if (riskShortEngine && diagnostics.length !== source.length * 2) throw Error("Expected 180 direction diagnostic rows");
const diagnosticKey = row => `${row.strategy}|${row.sample}|${row.side}`;
const diagnosticsByKey = new Map(diagnostics.map(row => [diagnosticKey(row), row]));
if (diagnosticsByKey.size !== diagnostics.length) throw Error("Duplicate direction diagnostic keys");
const directions = diagnostics.length ? workbook.worksheets.getItem("多空與資金") : null;
const versionComparison = baselineRows.length ? workbook.worksheets.getItem("改版比較") : null;
const capitalHeader = diagnostics.length + 10;
const capitalStart = capitalHeader + 1;
const fields = ["initial_equity", "final_equity", "total_return_pct", "annualized_return_pct", "closed_legs", "round_trips",
  "long_round_trips", "short_round_trips", "win_rate_pct", "profit_factor", "max_drawdown_pct", "sharpe_hourly_annualized",
  "time_in_market_pct", "final_cash", "realized_pnl", "unrealized_pnl", "open_positions", "entries_count",
  "max_concurrent_positions", "entries_rejected_cash",
  ...(longShortEngine ? ["open_long_positions", "open_short_positions", "long_entries_count", "short_entries_count", "short_collateral"] : [])];
const detail = workbook.worksheets.getItem("結果明細");
const overview = workbook.worksheets.getItem("回測總覽");
const assumptions = workbook.worksheets.getItem("設定與假設");
const actual = detail.getRange(`A6:${longShortEngine ? "AE" : "Z"}${source.length + 5}`).values;
const sourceByKey = new Map(source.map((row, i) => [`${row.strategy}|${row.sample}`, { row, detailRow: i + 6 }]));
let metrics = 0, blanks = 0;
const close = (got, expected, label, tolerance = 1e-8) => {
  if (typeof got !== "number" || !Number.isFinite(got) || Math.abs(got - expected) > tolerance) {
    throw Error(`${label}: expected ${expected}, got ${got}`);
  }
};
const requiredNumber = (row, field) => {
  const raw = row[field];
  const number = Number(raw);
  if (raw === null || raw === undefined || raw === "" || !Number.isFinite(number)) throw Error(`Missing numeric source ${field}`);
  return number;
};
for (let i = 0; i < source.length; i++) {
  const row = source[i];
  if (actual[i][0] !== row.strategy || actual[i][5] !== row.sample) throw Error("Result row identity mismatch");
  for (let j = 0; j < fields.length; j++) {
    const field = fields[j], raw = row[field], value = actual[i][j + 6];
    if (raw == null || raw === "") {
      if (value != null && value !== "") throw Error(`Expected blank ${row.strategy}/${row.sample}/${field}`);
      blanks++;
    } else {
      const expected = Number(raw) * (field.endsWith("_pct") ? 0.01 : 1);
      close(value, expected, `${row.strategy}/${row.sample}/${field}`);
      metrics++;
    }
  }
  close(Number(row.final_equity), Number(row.initial_equity) + Number(row.realized_pnl) + Number(row.unrealized_pnl),
    `Equity/P&L reconciliation ${row.strategy}/${row.sample}`, 1e-7);
  if (Number(row.entries_count) !== Number(row.round_trips) + Number(row.open_positions)) throw Error("Opened/closed/open lot counts do not reconcile");
  if (Number(row.final_cash) < -1e-8) throw Error("Negative cash found");
  if ((!longShortEngine || !shortsActive) && Number(row.short_round_trips) !== 0) throw Error("Short trade found when shorts disabled");
  if (Number(row.round_trips) !== Number(row.long_round_trips) + Number(row.short_round_trips)) throw Error("Long/short closed counts do not reconcile");
  if (longShortEngine) {
    for (const field of ["open_long_positions", "open_short_positions", "long_entries_count", "short_entries_count", "short_collateral"]) {
      if (row[field] == null || row[field] === "") throw Error(`Missing long/short metric: ${field}`);
    }
    if (Number(row.open_positions) !== Number(row.open_long_positions) + Number(row.open_short_positions)
        || Number(row.entries_count) !== Number(row.long_entries_count) + Number(row.short_entries_count)
        || Number(row.long_entries_count) !== Number(row.long_round_trips) + Number(row.open_long_positions)
        || Number(row.short_entries_count) !== Number(row.short_round_trips) + Number(row.open_short_positions)) {
      throw Error(`Long/short lot counts do not reconcile: ${row.strategy}/${row.sample}`);
    }
    if (cashSizingEngine) {
      const suffix = row.sample === "oos" ? "_oos" : "";
      const openLots = await csvRows(`open_positions_${row.strategy}${suffix}.csv`, true);
      const shortPrincipal = openLots.filter(lot => lot.side === "short").reduce((sum, lot) => sum + requiredNumber(lot, "notional_at_entry"), 0);
      if (openLots.length !== Number(row.open_positions)) throw Error("Saved open-lot count does not reconcile");
      close(Number(row.short_collateral), shortPrincipal, `Actual reserved short principal ${row.strategy}/${row.sample}`, 1e-7);
    } else close(Number(row.short_collateral), Number(row.open_short_positions) * metadata.config.fixed_trade_notional,
      `Reserved short principal ${row.strategy}/${row.sample}`, 1e-7);
    if (!shortsActive && Number(row.short_entries_count) !== 0) throw Error("Short entry found when shorts disabled");
  }
}

const strategies = overview.getRange("A7:A51").values.flat();
const overviewFields = ["final_equity", "total_return_pct", "sharpe_hourly_annualized", "max_drawdown_pct", "round_trips"];
for (let i = 0; i < strategies.length; i++) {
  const strategy = strategies[i], excelRow = i + 7;
  for (const [sample, firstCol] of [["full", 5], ["oos", 10]]) {
    const { row } = sourceByKey.get(`${strategy}|${sample}`);
    const got = overview.getRangeByIndexes(excelRow - 1, firstCol, 1, 5).values[0];
    overviewFields.forEach((field, j) => {
      const value = row[field];
      if (value == null || value === "") {
        if (got[j] !== null && got[j] !== "") throw Error(`Optional overview metric should be blank: ${field}`);
      } else close(got[j], Number(value) * (field.endsWith("_pct") ? 0.01 : 1), `Overview ${strategy}/${sample}/${field}`);
    });
  }
  const { row, detailRow } = sourceByKey.get(`${strategy}|full`);
  const newMetrics = overview.getRange(`R${excelRow}:U${excelRow}`).values[0];
  ["open_positions", "unrealized_pnl", "max_concurrent_positions", "entries_count"].forEach((field, j) => {
    close(newMetrics[j], Number(row[field]), `Overview ${strategy}/${field}`);
  });
  const formulas = overview.getRange(`R${excelRow}:U${excelRow}`).formulas[0];
  ["W", "V", "Y", "X"].forEach((column, j) => {
    if (formulas[j] !== `='結果明細'!${column}${detailRow}`) throw Error("Shifted position metric formula");
  });
  if (longShortEngine) {
    const sideValues = overview.getRange(`V${excelRow}:W${excelRow}`).values[0];
    ["open_long_positions", "open_short_positions"].forEach((field, j) => close(sideValues[j], Number(row[field]), `Overview ${strategy}/${field}`));
    const sideFormulas = overview.getRange(`V${excelRow}:W${excelRow}`).formulas[0];
    ["AA", "AB"].forEach((column, j) => {
      if (sideFormulas[j] !== `='結果明細'!${column}${detailRow}`) throw Error("Shifted long/short position formula");
    });
  }
}

let diagnosticMetrics = 0;
let entryComparisonRows = 0;
if (directions) {
  if (diagnostics.length !== source.length * 2) throw Error("Incomplete direction diagnostic coverage");
  const pnlValues = directions.getRange(`A6:O${diagnostics.length + 5}`).values;
  const capitalValues = directions.getRange(`A${capitalStart}:L${capitalStart + diagnostics.length - 1}`).values;
  const pnlFields = [[3, "closed_trades", 1], [4, "win_rate_pct", 0.01], [5, "gross_pnl", 1], [6, "closed_entry_fees", 1],
    [7, "exit_fees", 1], [8, "closed_fees", 1], [9, "net_realized_pnl", 1], [10, "open_positions", 1],
    [11, "unrealized_gross_pnl", 1], [12, "open_entry_fees", 1], [13, "net_unrealized_pnl", 1], [14, "total_net_pnl", 1]];
  const capitalFields = [[3, "entries_count", 1], [4, "entry_attempts", 1], [5, "entries_rejected_cash", 1],
    [7, "mean_positions", 1], [8, "mean_locked_principal", 1], [9, "active_bars", 1], [10, "both_sides_bars", 1], [11, "both_sides_time_pct", 0.01]];
  diagnostics.forEach((row, index) => {
    const keys = [row.strategy, row.sample, row.side === "long" ? "多單" : "空單"];
    if (!["long", "short"].includes(row.side) || !sourceByKey.has(`${row.strategy}|${row.sample}`)) throw Error("Unknown direction diagnostic identity");
    keys.forEach((key, column) => {
      if (pnlValues[index][column] !== key || capitalValues[index][column] !== key) throw Error("Direction table key mismatch");
    });
    for (const [values, checks] of [[pnlValues[index], pnlFields], [capitalValues[index], capitalFields]]) {
      checks.forEach(([column, field, scale]) => {
        if (field === "win_rate_pct" && (row[field] === null || row[field] === undefined || row[field] === "")) {
          if (values[column] !== null && values[column] !== "") throw Error("Undefined direction win rate should be blank");
        } else {
          close(values[column], requiredNumber(row, field) * scale, `Direction ${diagnosticKey(row)}/${field}`, 1e-7);
          diagnosticMetrics++;
        }
      });
    }
    const attempts = requiredNumber(row, "entry_attempts"), rejected = requiredNumber(row, "entries_rejected_cash");
    if (attempts === 0) {
      if (capitalValues[index][6] !== "" && capitalValues[index][6] !== null) throw Error("No-attempt rejection rate should be blank");
    } else close(capitalValues[index][6], rejected / attempts, "Cash rejection rate");
    close(requiredNumber(row, "closed_fees"), requiredNumber(row, "closed_entry_fees") + requiredNumber(row, "exit_fees"), "Closed fee sum", 1e-7);
    close(requiredNumber(row, "net_realized_pnl"), requiredNumber(row, "gross_pnl") - requiredNumber(row, "closed_fees"), "Net realized P&L", 1e-7);
    close(requiredNumber(row, "net_unrealized_pnl"), requiredNumber(row, "unrealized_gross_pnl") - requiredNumber(row, "open_entry_fees"), "Net unrealized P&L", 1e-7);
    close(requiredNumber(row, "total_net_pnl"), requiredNumber(row, "net_realized_pnl") + requiredNumber(row, "net_unrealized_pnl"), "Direction total P&L", 1e-7);
    if (cashSizingEngine) {
      const sum = requiredNumber(row, "locked_principal_sum"), bars = requiredNumber(row, "snapshot_bars");
      if (sum < 0 || bars <= 0 || !Number.isInteger(bars)) throw Error("Invalid actual principal snapshot sources");
      close(requiredNumber(row, "mean_locked_principal"), sum / bars, "Mean actual reserved principal", 1e-7);
      const capitalRow = capitalStart + index;
      const helpers = directions.getRange(`N${capitalRow}:O${capitalRow}`).values[0];
      close(helpers[0], sum, "Principal snapshot sum source", 1e-7);
      close(helpers[1], bars, "Snapshot count source");
      if (directions.getRange(`I${capitalRow}`).formulas[0][0] !== `=IF(O${capitalRow}=0,"",N${capitalRow}/O${capitalRow})`) {
        throw Error("Actual principal average formula shifted");
      }
    } else close(requiredNumber(row, "mean_locked_principal"), requiredNumber(row, "mean_positions") * metadata.config.fixed_trade_notional, "Mean reserved principal", 1e-7);
    if (attempts !== requiredNumber(row, "entries_count") + rejected
        || requiredNumber(row, "entries_count") !== requiredNumber(row, "closed_trades") + requiredNumber(row, "open_positions")) {
      throw Error("Direction attempts/open/closed counts do not reconcile");
    }
    const excelRow = index + 6;
    for (const [column, formula] of [["I", `=SUM(G${excelRow}:H${excelRow})`], ["J", `=F${excelRow}-I${excelRow}`],
      ["N", `=L${excelRow}-M${excelRow}`], ["O", `=SUM(J${excelRow},N${excelRow})`]]) {
      if (directions.getRange(`${column}${excelRow}`).formulas[0][0] !== formula) throw Error("Direction P&L formula shifted");
    }
  });
  source.forEach(result => {
    const sides = ["long", "short"].map(side => diagnosticsByKey.get(`${result.strategy}|${result.sample}|${side}`));
    if (sides.some(row => !row)) throw Error("Missing direction coverage for a result");
    for (const [field, summaryField] of [["net_realized_pnl", "realized_pnl"], ["net_unrealized_pnl", "unrealized_pnl"],
      ["entries_count", "entries_count"], ["entries_rejected_cash", "entries_rejected_cash"], ["open_positions", "open_positions"], ["closed_trades", "round_trips"]]) {
      close(sides.reduce((sum, row) => sum + requiredNumber(row, field), 0), Number(result[summaryField]), `Direction total vs summary ${summaryField}`, 1e-7);
    }
    ["both_sides_bars", "both_sides_time_pct"].forEach(field => close(requiredNumber(sides[0], field), requiredNumber(sides[1], field), "Shared both-side snapshot metric"));
  });
}
if (versionComparison) {
  if (baselineRows.length !== source.length || new Set(baselineRows.map(row => `${row.strategy}|${row.sample}`)).size !== source.length) throw Error("Expected 90 unique baseline comparison rows");
  const values = versionComparison.getRange(`A6:M${baselineRows.length + 5}`).values;
  const checks = [[2, "baseline_total_return_pct", 0.01], [3, "current_total_return_pct", 0.01], [4, "return_change_pp", 1],
    [5, "baseline_final_equity", 1], [6, "current_final_equity", 1], [8, "baseline_max_drawdown_pct", 0.01],
    [9, "current_max_drawdown_pct", 0.01], [10, "baseline_closed_legs", 1], [11, "current_closed_legs", 1]];
  baselineRows.forEach((row, index) => {
    if (values[index][0] !== row.strategy || values[index][1] !== row.sample) throw Error("Baseline comparison identity mismatch");
    checks.forEach(([column, field, scale]) => close(values[index][column], requiredNumber(row, field) * scale, `Baseline comparison ${field}`, 1e-7));
    close(values[index][7], requiredNumber(row, "current_final_equity") - requiredNumber(row, "baseline_final_equity"), "Baseline equity difference", 1e-7);
    close(values[index][12], requiredNumber(row, "current_closed_legs") - requiredNumber(row, "baseline_closed_legs"), "Baseline closed-leg difference");
    const current = sourceByKey.get(`${row.strategy}|${row.sample}`);
    if (!current) throw Error("Baseline comparison not present in summary");
    for (const [comparisonField, summaryField] of [["current_total_return_pct", "total_return_pct"], ["current_max_drawdown_pct", "max_drawdown_pct"],
      ["current_final_equity", "final_equity"], ["current_closed_legs", "closed_legs"]]) {
      close(requiredNumber(row, comparisonField), Number(current.row[summaryField]), `Baseline current vs summary ${comparisonField}`, 1e-7);
    }
  });
  if (hasEntryComparison) {
    const start = entryComparisonHeader + 1;
    const entryValues = versionComparison.getRange(`A${start}:E${start + baselineRows.length - 1}`).values;
    const savedNumber = (row, field) => row[field] == null || row[field] === "" ? null : requiredNumber(row, field);
    baselineRows.forEach((row, index) => {
      const excelRow = start + index, values = entryValues[index], current = sourceByKey.get(`${row.strategy}|${row.sample}`);
      if (values[0] !== row.strategy || values[1] !== row.sample) throw Error("Entry-count comparison identity mismatch");
      const oldCount = savedNumber(row, "baseline_entries_count"), newCount = savedNumber(row, "current_entries_count");
      const delta = savedNumber(row, "delta_entries_count");
      for (const [value, column, label] of [[oldCount, 2, "baseline"], [newCount, 3, "current"]]) {
        if (value === null) {
          if (values[column] !== "" && values[column] !== null) throw Error(`Missing historical ${label} entry count must stay blank`);
        } else {
          if (!Number.isInteger(value) || value < 0) throw Error("Entry counts must be nonnegative integers");
          close(values[column], value, `Saved ${label} entry-count comparison`);
        }
      }
      if (newCount !== null) {
        close(newCount, Number(current.row.entries_count), "Current entry-count comparison vs summary");
        if (versionComparison.getRange(`D${excelRow}`).formulas[0][0] !== `='結果明細'!X${current.detailRow}`) throw Error("Current entry-count formula shifted");
      }
      if (oldCount === null || newCount === null) {
        if (delta !== null || (values[4] !== null && values[4] !== "")) throw Error("Unavailable historical entry-count difference must stay blank");
      } else {
        close(delta, newCount - oldCount, "CSV entry-count difference");
        close(values[4], delta, "Entry-count difference formula");
      }
      if (versionComparison.getRange(`E${excelRow}`).formulas[0][0] !== `=IF(AND(ISNUMBER(C${excelRow}),ISNUMBER(D${excelRow})),D${excelRow}-C${excelRow},"")`) throw Error("Entry-count delta formula shifted");
      entryComparisonRows++;
    });
  }
}

// Confirm date cutoffs and essential model definitions in the saved artifact.
// Anchor at row 1 so the note row indices remain Excel row numbers even though
// the intentional title layout leaves the first row blank.
const settings = assumptions.getRange("A1:C200").values;
const settingsByKey = new Map(settings.filter(row => typeof row[0] === "string").map(row => [row[0], row]));
if (cashSizingEngine) {
  const policy = metadata.position_sizing, fractionMode = metadata.config.fixed_trade_notional == null;
  if (!policy || policy.mode !== (fractionMode ? "available_cash_fraction" : "fixed_notional")
      || policy.basis !== "available_cash_before_each_order" || policy.entry_fee_additional !== true
      || policy.fraction !== metadata.config.trade_cash_fraction || policy.fraction <= 0 || policy.fraction > 1
      || settingsByKey.get("下單方式")?.[1] !== policy.mode) {
    throw Error("Saved position-sizing policy, Config and report context do not agree");
  }
  close(settingsByKey.get("trade_cash_fraction")?.[1], policy.fraction, "Order cash fraction");
  if (fractionMode && settingsByKey.get("fixed_trade_notional")?.[1] !== "停用（依可用現金比例）") throw Error("Fixed-size override should be inactive");
}
for (const [label, field] of [["指標歷史開始", "history_start"], ["指標歷史結束（不含）", "history_end_exclusive"],
  ["主交易開始", "trading_start"], ["主交易最後一根", "trading_end"], ["主交易結束（不含）", "trading_end_exclusive"],
  ["OOS 對照起點", "out_of_sample_start"]]) {
  const expected = new Date(metadata[field]).getTime() / 86400000 + 25569;
  const savedDate = settingsByKey.get(label)?.[1];
  // Imported typed Excel dates are Date objects, while some engines expose
  // numeric serials. Compare the UTC instant in either supported form.
  const serial = savedDate instanceof Date ? savedDate.getTime() / 86400000 + 25569 : savedDate;
  close(serial, expected, `Date cutoff ${label}`);
}
const noteIndex = settings.findIndex(row => row[0] === "策略與模型說明");
if (noteIndex < 0) throw Error("Missing model notes");
const notes = settings.slice(noteIndex + 1).map(row => row[0]).filter(value => typeof value === "string");
const joinedNotes = notes.join("\n");
if (cciFilterEngine) {
  const config = metadata.config, policy = metadata.entry_filter_policy?.cci, sar = metadata.entry_filter_policy?.sar;
  if (!policy || typeof config.entry_cci_filter_enabled !== "boolean" || policy.enabled !== config.entry_cci_filter_enabled
      || !Number.isInteger(config.cci_period) || config.cci_period < 2 || policy.period !== config.cci_period
      || !Number.isFinite(config.cci_long_max) || !Number.isFinite(config.cci_short_min)
      || config.cci_long_max >= config.cci_short_min || policy.long_max !== config.cci_long_max || policy.short_min !== config.cci_short_min
      || policy.typical_price !== "(high + low + close) / 3"
      || policy.mean_deviation !== "mean(abs(window_typical_price - current_window_mean))"
      || policy.scaling_constant !== 0.015 || policy.comparison !== "inclusive_state_not_crossover"
      || policy.unavailable_values !== "fail_closed_when_enabled" || policy.scope !== "all_A_B_C_D_entries_not_a_strategy_component"
      || sar?.role !== "standalone_and_combination_entry_component" || sar?.shared_confirmation_enabled !== config.entry_sar_confirmation
      || settingsByKey.get("CCI 共用濾網")?.[1] !== policy.enabled
      || settingsByKey.get("entry_cci_filter_enabled")?.[1] !== policy.enabled
      || settingsByKey.get("entry_sar_confirmation")?.[1] !== config.entry_sar_confirmation
      || settingsByKey.get("SAR 進場角色")?.[1] !== "單獨指標與指標組合") {
    throw Error("CCI/SAR entry-filter policy, Config and report context do not agree");
  }
  for (const field of ["cci_period", "cci_long_max", "cci_short_min"]) close(settingsByKey.get(field)?.[1], config[field], `CCI parameter ${field}`);
  for (const phrase of [policy.enabled ? `CCI 共用進場濾網啟用：週期 ${policy.period}` : "CCI 共用進場濾網停用",
    ...(policy.enabled ? [`全部 A/B/C/D 多單須 CCI≤${policy.long_max}，空單須 CCI≥${policy.short_min}`] : []),
    "CCI 不是第五個組合指標，45 組數目不變", "含等號狀態門檻，不要求穿越", "平均偏差為零", "不產生 CCI 出場",
    config.entry_sar_confirmation ? "SAR 同時作為單獨與組合進場指標" : "只有指定 SAR 的策略組合才要求 SAR 條件"]) {
    if (!joinedNotes.includes(phrase)) throw Error(`Missing CCI/SAR entry-filter explanation: ${phrase}`);
  }
  if (!config.entry_sar_confirmation && joinedNotes.includes("共用 SAR 使部分策略條件等價")) throw Error("Disabled shared-SAR report falsely attributes duplicate strategies to a shared SAR gate");
  const catalog = await csvRows("strategy_catalog.csv", true);
  if (catalog.length !== 45 || ["A", "B", "C", "D"].some((layer, i) => catalog.filter(row => row.layer === layer).length !== [4, 11, 15, 15][i])) {
    throw Error("CCI filter must preserve the original 45-strategy layer counts");
  }
  if (catalog.some(row => row.components.split("+").some(component => !["MACD", "RSI", "BB", "SAR"].includes(component)))
      || !catalog.some(row => row.strategy === "A_SAR") || !catalog.some(row => row.strategy === "B_MACD_SAR")) {
    throw Error("CCI must not become a strategy component and SAR must retain standalone/combination entries");
  }
  if (versionComparison) {
    const text = versionComparison.getRange(`A2:O${Math.max(10, 13 + comparisonChanges.length)}`).values.flat().filter(value => typeof value === "string").join("\n");
    for (const phrase of ["不是全新未見樣本", ...(comparisonChanges.length > 1 ? ["不是單變因實驗"] : [])]) {
      if (!text.includes(phrase)) throw Error(`Missing multi-change historical comparison caveat: ${phrase}`);
    }
    if (!text.includes("不能將差額歸因於單一參數") && !text.includes("不能把差額單獨歸因於 CCI")) throw Error("Missing historical comparison attribution caveat");
    for (const [key, change] of comparisonChanges) {
      if (!text.includes(`${key} ${String(change.baseline)}→${String(change.current)}`)) throw Error(`Missing actual baseline change: ${key}`);
    }
    if (versionComparison.getRange("O9").values[0][0] === "實際參數變更（原值→新值）") {
      comparisonChanges.forEach(([key, change], index) => {
        if (versionComparison.getRange(`O${10 + index}`).values[0][0] !== `${key} ${String(change.baseline)}→${String(change.current)}`) throw Error("Actual parameter differences must each have a readable row");
      });
      if (!comparisonChanges.some(([key]) => key === "entry_sar_confirmation") && /CCI 與共用 SAR 的實際變更|同時改動 CCI 與共用 SAR/.test(text)) throw Error("Comparison falsely claims shared SAR changed");
    }
    if (hasEntryComparison) {
      for (const phrase of ["實際成功開倉的獨立倉位數", "不等於主表的已平倉腿數", "未達條件不強制進場"]) {
        if (!text.includes(phrase)) throw Error(`Missing actual-entry comparison definition: ${phrase}`);
      }
    }
  }
}
if (cashSizingEngine && metadata.config.fixed_trade_notional == null) {
  for (const phrase of ["每次開倉前重新取可用現金", "進場費在本金以外另扣", "不以初始資金或帳戶權益計算"]) {
    if (!joinedNotes.includes(phrase)) throw Error(`Missing cash-fraction sizing explanation: ${phrase}`);
  }
  if (/\$null|\$undefined|\$100\s*本金|新增\s*\$100/.test(joinedNotes)) throw Error("Stale fixed-size text in cash-fraction report");
}
const dLongEntryStates = metadata.regime_long_entry_states ?? ["bull", "choppy"];
const regimeLabels = { bull: "牛市", bear: "熊市", choppy: "盤整" };
if (!Array.isArray(dLongEntryStates) || dLongEntryStates.length === 0 || dLongEntryStates.some(state => !Object.hasOwn(regimeLabels, state))) {
  throw Error("Invalid saved D long-entry regime states");
}
const dLongEntryLabel = dLongEntryStates.map(state => regimeLabels[state]).join("／");
const dRegimeRow = settingsByKey.get("D 允許做多市況");
if (longShortEngine) {
  const shortStates = metadata.regime_short_entry_states;
  if (dLongEntryStates.length !== 3 || !Array.isArray(shortStates) || (shortsActive ? shortStates.length !== 3 : shortStates.length !== 0)
      || ["bull", "bear", "choppy"].some(state => !dLongEntryStates.includes(state) || (shortsActive && !shortStates.includes(state)))) {
    throw Error("v3 must save all three permitted D long/short regimes");
  }
  const shortLabel = shortStates.length ? shortStates.map(state => regimeLabels[state]).join("／") : "停用";
  if (dRegimeRow?.[1] !== dLongEntryLabel || settingsByKey.get("D 允許做空市況")?.[1] !== shortLabel
      || !joinedNotes.includes(`D 允許做多市況：${dLongEntryLabel}`) || !joinedNotes.includes(`D 允許做空市況：${shortLabel}`)) {
    throw Error("v3 D entry states do not match report text");
  }
  const policy = metadata.countertrend_policy;
  if (!policy || policy.long_regime !== "bear" || policy.short_regime !== "bull" || policy.direction_reference !== "previous_close"
      || policy.volume_multiple !== metadata.config.countertrend_volume_multiple
      || policy.direction_confirmation !== metadata.config.countertrend_direction_confirmation
      || typeof policy.direction_confirmation !== "boolean" || metadata.entry_regime_lag_bars !== 1) {
    throw Error("v3 countertrend policy, Config, and lag metadata do not agree");
  }
  if (metadata.short_collateral_model !== "full_notional_reserved_no_reusable_sale_proceeds" || metadata.allow_opposite_lots !== true) {
    throw Error("v3 short collateral or independent opposite-lot policy does not match the report model");
  }
  close(settingsByKey.get("進場市況延遲")?.[1], 1, "Entry regime lag");
  close(settingsByKey.get("逆勢成交量倍數")?.[1], policy.volume_multiple, "Countertrend volume multiple");
  if (settingsByKey.get("逆勢方向確認")?.[1] !== policy.direction_confirmation) throw Error("Countertrend direction confirmation mismatch");
  if (typeof metadata.config.shorts_enabled !== "boolean" || shortsActive !== metadata.config.shorts_enabled
      || settingsByKey.get("交易方向")?.[1] !== (shortsActive ? "可多空" : "只做多（空單停用）")) {
    throw Error("Long/short direction and Config do not match");
  }
  for (const phrase of ["原指標、共用濾網及成交量仍須全部成立", "risk 僅擋 D 雙向新進場", "A/B/C 沒有這個 risk 禁入門檻",
    "前根判市況、本根收盤產生訊號、下一根開盤成交", `額外成交量≥均量 ${policy.volume_multiple} 倍`,
    policy.direction_confirmation ? "多單收盤高於前收、空單收盤低於前收" : "本次逆勢方向確認停用",
    "空單賣出所得不作可用現金", "現金＋部位結算價值", "空單＝保留本金＋數量×（進場價－最後收盤）",
    "不是 OKX 實盤結果", "不自動反轉", shortsActive ? "允許全部 45 組對稱做多／做空" : "停用空單，只做多"]) {
    if (!joinedNotes.includes(phrase)) throw Error(`Missing v3 model explanation: ${phrase}`);
  }
} else if (metadata.regime_long_entry_states != null || dRegimeRow) {
  if (dRegimeRow?.[1] !== dLongEntryLabel || !joinedNotes.includes(`D 允許做多市況：${dLongEntryLabel}`)) {
    throw Error("Saved D regime metadata and workbook text do not match");
  }
  for (const phrase of ["原指標、共用濾網及成交量仍須全部成立", "risk 僅擋 D 新進場", "A/B/C 不套用市況 gate",
    dLongEntryStates.includes("bear") ? "熊市不自動買，仍須原條件，不做空" : "熊市不允許 D 新進場，不做空"]) {
    if (!joinedNotes.includes(phrase)) throw Error(`Missing D regime explanation: ${phrase}`);
  }
} else if (!joinedNotes.includes("只在牛市／盤整進場")) {
  // Saved original-v2 files predate the context row and expanded notes.
  throw Error("Original v2 report must retain its bull/choppy-only D entry rule");
}
for (const phrase of ["每根收盤完整條件成立", "前 3 年只作指標歷史", "期末不強制平倉", "未平倉的進場費列入未實現損益", "並非全新 holdout"]) {
  if (!joinedNotes.includes(phrase)) throw Error(`Missing model explanation: ${phrase}`);
}
if (/false→true|持倉上限|下根開盤退出|仍可能提前平倉/.test(joinedNotes)) throw Error("Legacy exit/edge-trigger text leaked into new report");
if (riskShortEngine) {
  const policy = metadata.risk_short_policy;
  if (!policy || typeof policy.enabled !== "boolean" || policy.enabled !== metadata.config.risk_short_filter_enabled
      || policy.regime !== "risk" || policy.direction_confirmation !== true
      || !Number.isFinite(policy.volume_multiple) || policy.volume_multiple !== metadata.config.risk_short_volume_multiple
      || settingsByKey.get("risk 背景空單確認")?.[1] !== policy.enabled) {
    throw Error("risk short policy, Config, and report context do not agree");
  }
  for (const phrase of [`risk 背景空單額外確認${policy.enabled ? "啟用" : "停用"}`, "不改多單；D 仍擋 risk 雙向新進場",
    ...(policy.enabled ? [`成交量≥均量 ${policy.volume_multiple} 倍，且收盤<前收`] : ["本次不增加 risk 空單的量與方向門檻"])]) {
    if (!joinedNotes.includes(phrase)) throw Error(`Missing risk short policy text: ${phrase}`);
  }
}

// In-memory perturbations test genuine formula and sign-format recalculation.
const saved = detail.getRange("H6:I6").values;
const savedPositions = detail.getRange("V6:Y6").values;
const savedSidePositions = longShortEngine ? detail.getRange("AA6:AB6").values : null;
const savedSharpe = detail.getRange("R6").values;
const firstSource = source[0];
const firstOverviewRow = strategies.indexOf(firstSource.strategy) + 7;
const firstBaselineRow = versionComparison ? baselineRows.findIndex(row => row.strategy === firstSource.strategy && row.sample === firstSource.sample) + 6 : null;
if (firstSource.sample !== "full" || firstOverviewRow < 7) throw Error("Unexpected first result order");
async function returnColor(sheet, address) {
  const result = await workbook.inspect({ kind: "computedStyle", sheetId: sheet, range: address, maxChars: 2000 });
  const record = result.ndjson.trim().split(/\r?\n/).map(line => JSON.parse(line)).find(record => record.kind === "computedStyle");
  if (!record) throw Error("No computed conditional format style returned");
  return JSON.stringify(record.style.fill ?? {}).toUpperCase();
}
try {
  detail.getRange("H6:I6").values = [[saved[0][0] + 1, 0.01]];
  detail.getRange("V6:Y6").values = [[12.5, 3, 9, 4]];
  detail.getRange("R6").values = [[null]];
  if (longShortEngine) detail.getRange("AA6:AB6").values = [[2, 1]];
  workbook.recalculate();
  close(overview.getRange(`F${firstOverviewRow}`).values[0][0], saved[0][0] + 1, "Equity link recalculation");
  close(overview.getRange(`G${firstOverviewRow}`).values[0][0], 0.01, "Return link recalculation");
  if (versionComparison) {
    const oldReturn = versionComparison.getRange(`C${firstBaselineRow}`).values[0][0];
    close(versionComparison.getRange(`D${firstBaselineRow}`).values[0][0], 0.01, "Comparison current return link");
    close(versionComparison.getRange(`E${firstBaselineRow}`).values[0][0], (0.01 - oldReturn) * 100, "Comparison percentage-point difference");
    close(versionComparison.getRange(`G${firstBaselineRow}`).values[0][0], saved[0][0] + 1, "Comparison current equity link");
    if (hasEntryComparison) {
      const entryRow = entryComparisonHeader + firstBaselineRow - 5;
      const oldEntries = versionComparison.getRange(`C${entryRow}`).values[0][0];
      const sourceEntry = baselineRows[firstBaselineRow - 6].current_entries_count;
      if (sourceEntry != null && sourceEntry !== "") {
        close(versionComparison.getRange(`D${entryRow}`).values[0][0], 9, "Comparison entry-count link recalculation");
        if (typeof oldEntries === "number") close(versionComparison.getRange(`E${entryRow}`).values[0][0], 9 - oldEntries, "Comparison entry-count delta recalculation");
      }
    }
  }
  const perturbed = overview.getRange(`R${firstOverviewRow}:U${firstOverviewRow}`).values[0];
  [3, 12.5, 4, 9].forEach((expected, j) => close(perturbed[j], expected, "Position link recalculation"));
  if (longShortEngine) {
    const sides = overview.getRange(`V${firstOverviewRow}:W${firstOverviewRow}`).values[0];
    [2, 1].forEach((expected, j) => close(sides[j], expected, "Long/short link recalculation"));
  }
  const optional = overview.getRange(`H${firstOverviewRow}`).values[0][0];
  if (optional !== "" && optional !== null) throw Error("Missing Sharpe was converted to zero");
  for (const [sheet, address] of [["結果明細", "I6"], ["回測總覽", `G${firstOverviewRow}`], ...(versionComparison ? [["改版比較", `D${firstBaselineRow}`]] : [])]) {
    if (!(await returnColor(sheet, address)).includes("C6EFCE")) throw Error("Positive return is not green");
  }
  detail.getRange("I6").values = [[-0.01]];
  workbook.recalculate();
  for (const [sheet, address] of [["結果明細", "I6"], ["回測總覽", `G${firstOverviewRow}`], ...(versionComparison ? [["改版比較", `D${firstBaselineRow}`]] : [])]) {
    if (!(await returnColor(sheet, address)).includes("FFC7CE")) throw Error("Negative return is not red");
  }
  detail.getRange("I6").values = [[0]];
  workbook.recalculate();
  for (const [sheet, address] of [["結果明細", "I6"], ["回測總覽", `G${firstOverviewRow}`], ...(versionComparison ? [["改版比較", `D${firstBaselineRow}`]] : [])]) {
    const fill = await returnColor(sheet, address);
    if (/C6EFCE|FFC7CE/.test(fill)) throw Error("Zero return should be neutral");
  }
} finally {
  detail.getRange("H6:I6").values = saved;
  detail.getRange("V6:Y6").values = savedPositions;
  detail.getRange("R6").values = savedSharpe;
  if (longShortEngine) detail.getRange("AA6:AB6").values = savedSidePositions;
  workbook.recalculate();
}
if (versionComparison && hasEntryComparison) {
  const row = entryComparisonHeader + 1;
  const savedCounts = versionComparison.getRange(`C${row}:D${row}`).values;
  const savedCurrentFormula = versionComparison.getRange(`D${row}`).formulas[0][0];
  try {
    versionComparison.getRange(`C${row}:D${row}`).values = [[null, 12]];
    workbook.recalculate();
    if (versionComparison.getRange(`E${row}`).values[0][0] !== "") throw Error("Missing baseline entry count must not become zero in delta");
    versionComparison.getRange(`C${row}`).values = [[0]];
    workbook.recalculate();
    close(versionComparison.getRange(`E${row}`).values[0][0], 12, "True zero baseline entry count remains valid");
    versionComparison.getRange(`C${row}:D${row}`).values = [[5, null]];
    workbook.recalculate();
    if (versionComparison.getRange(`E${row}`).values[0][0] !== "") throw Error("Missing current entry count must stay unavailable");
    versionComparison.getRange(`D${row}`).values = [[0]];
    workbook.recalculate();
    close(versionComparison.getRange(`E${row}`).values[0][0], -5, "True zero current entry count remains valid");
  } finally {
    versionComparison.getRange(`C${row}:D${row}`).values = savedCounts;
    if (typeof savedCurrentFormula === "string" && savedCurrentFormula.startsWith("=")) versionComparison.getRange(`D${row}`).formulas = [[savedCurrentFormula]];
    workbook.recalculate();
  }
}
if (directions) {
  const savedClosed = directions.getRange("F6:H6").values;
  const savedOpen = directions.getRange("L6:M6").values;
  const savedAttempts = directions.getRange(`E${capitalStart}:F${capitalStart}`).values;
  const savedMean = directions.getRange(`H${capitalStart}`).values;
  const savedPrincipalSources = cashSizingEngine ? directions.getRange(`N${capitalStart}:O${capitalStart}`).values : null;
  const before = directions.getRange("I6:O6").values[0];
  try {
    directions.getRange("F6:H6").values = [[savedClosed[0][0] + 10, savedClosed[0][1] + 1, savedClosed[0][2] + 2]];
    directions.getRange("L6:M6").values = [[savedOpen[0][0] + 4, savedOpen[0][1] + 1]];
    directions.getRange(`E${capitalStart}:F${capitalStart}`).values = [[10, 2]];
    directions.getRange(`H${capitalStart}`).values = [[2]];
    if (cashSizingEngine) directions.getRange(`N${capitalStart}:O${capitalStart}`).values = [[750, 3]];
    workbook.recalculate();
    const after = directions.getRange("I6:O6").values[0];
    [[0, 3], [1, 7], [5, 3], [6, 10]].forEach(([column, increase]) => close(after[column], before[column] + increase, "Direction formula recalculation", 1e-7));
    close(directions.getRange(`G${capitalStart}`).values[0][0], 0.2, "Cash rejection formula recalculation");
    close(directions.getRange(`I${capitalStart}`).values[0][0], cashSizingEngine ? 250 : metadata.config.fixed_trade_notional * 2, "Mean principal formula recalculation");
    if (cashSizingEngine) {
      directions.getRange(`H${capitalStart}`).values = [[999]];
      workbook.recalculate();
      close(directions.getRange(`I${capitalStart}`).values[0][0], 250, "Actual principal independent of lot-count mean");
      directions.getRange(`O${capitalStart}`).values = [[0]];
      workbook.recalculate();
      if (directions.getRange(`I${capitalStart}`).values[0][0] !== "") throw Error("Zero snapshot count should remain unavailable, not zero");
      directions.getRange(`N${capitalStart}:O${capitalStart}`).values = [[0, 3]];
      workbook.recalculate();
      close(directions.getRange(`I${capitalStart}`).values[0][0], 0, "Zero actual principal remains valid");
    }
    directions.getRange(`E${capitalStart}:F${capitalStart}`).values = [[0, 0]];
    workbook.recalculate();
    if (directions.getRange(`G${capitalStart}`).values[0][0] !== "") throw Error("Zero-attempt rate should recalculate to blank");
    directions.getRange("F6").values = [[1000000]];
    workbook.recalculate();
    if (!(await returnColor("多空與資金", "J6")).includes("C6EFCE")) throw Error("Positive direction P&L is not green");
    directions.getRange("F6").values = [[-1000000]];
    workbook.recalculate();
    if (!(await returnColor("多空與資金", "J6")).includes("FFC7CE")) throw Error("Negative direction P&L is not red");
  } finally {
    directions.getRange("F6:H6").values = savedClosed;
    directions.getRange("L6:M6").values = savedOpen;
    directions.getRange(`E${capitalStart}:F${capitalStart}`).values = savedAttempts;
    directions.getRange(`H${capitalStart}`).values = savedMean;
    if (cashSizingEngine) directions.getRange(`N${capitalStart}:O${capitalStart}`).values = savedPrincipalSources;
    workbook.recalculate();
  }
}
const errors = await workbook.inspect({ kind: "match", searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!",
  options: { useRegex: true, maxResults: 50 }, summary: "Multi-position report formula scan" });
if (/#REF!|#DIV\/0!|#VALUE!|#NAME\?|#N\/A|#NUM!|#NULL!|#SPILL!|#CALC!/.test(errors.ndjson.replace(/"searchTerm":"[^"]*"/g, ""))) {
  throw Error(`Formula error in saved report: ${errors.ndjson}`);
}
console.log((await workbook.inspect({ kind: "table", range: "回測總覽!P6:U10", include: "values,formulas",
  tableMaxRows: 5, tableMaxCols: 6, maxChars: 2200 })).ndjson);

const qaDir = path.join(directory, "qa");
await fs.mkdir(qaDir, { recursive: true });
const views = [
  ["回測總覽", "A2:Q14", "overview"],
  ["回測總覽", "P6:U17", "overview_positions"],
  ["結果明細", "A2:S12", "detail"],
  ["結果明細", "T5:Z16", "positions"],
  ["策略定義", "A2:E14", "strategies"],
  ["設定與假設", "A2:C30", "settings"],
  ["設定與假設", `A${noteIndex + 1}:C${noteIndex + notes.length + 1}`, "notes"],
];
if (dLongEntryStates.includes("bear")) {
  // The changed D results sit below the default A/B preview ranges.
  views.push(["回測總覽", "A43:Q51", "d_results"]);
  views.push(["回測總覽", `P43:${longShortEngine ? "W" : "U"}51`, "d_positions"]);
}
if (longShortEngine) {
  views.push(["結果明細", "AA5:AE16", "long_short_positions"]);
  views.push(["回測總覽", "P6:W17", "overview_long_short"]);
  views.push(["設定與假設", "A19:C37", "direction_policy"]);
}
if (cciFilterEngine) {
  const parameterRows = ["entry_cci_filter_enabled", "cci_period", "cci_long_max", "cci_short_min", "entry_sar_confirmation"]
    .map(key => settings.findIndex(row => row[0] === key) + 1);
  views.push(["設定與假設", `A${Math.min(...parameterRows)}:C${Math.max(...parameterRows)}`, "cci_filter_parameters"]);
}
if (directions) {
  views.push(["多空與資金", "A2:O14", "direction_pnl"]);
  views.push(["多空與資金", `A${capitalHeader - 2}:L${capitalStart + 8}`, "direction_capital"]);
  if (cashSizingEngine) views.push(["多空與資金", `N${capitalHeader}:O${capitalStart + 8}`, "direction_principal_source"]);
  views.push(["多空與資金", cashSizingEngine ? "Q5:Q13" : "Q5:Q12", "direction_method"]);
  const dRow = diagnostics.findIndex(row => row.strategy.startsWith("D_"));
  if (dRow >= 0) views.push(["多空與資金", `A${dRow + 6}:O${Math.min(dRow + 14, diagnostics.length + 5)}`, "direction_d"]);
}
if (versionComparison) {
  views.push(["改版比較", "A2:M14", "version_comparison"]);
  views.push(["改版比較", cciFilterEngine ? `O5:O${Math.max(10, 13 + comparisonChanges.length)}` : "O5:O8", "version_comparison_method"]);
  if (hasEntryComparison) views.push(["改版比較", `A${entryComparisonHeader - 2}:E${entryComparisonHeader + 10}`, "version_comparison_entries"]);
}
for (const [sheetName, range, name] of views) {
  const preview = await workbook.render({ sheetName, range, scale: 1.3, format: "png" });
  await fs.writeFile(path.join(qaDir, `${name}.png`), new Uint8Array(await preview.arrayBuffer()));
}
const primaryBytes = await fs.readFile(receipt.primary_path);
const hash = bytes => crypto.createHash("sha256").update(bytes).digest("hex");
let copyHashVerified = false;
if (receipt.copy_status === "complete") {
  const copiedBytes = await fs.readFile(receipt.copy_path);
  if (hash(primaryBytes) !== hash(copiedBytes)) throw Error("Downloads copy differs from primary report");
  copyHashVerified = true;
}
console.log(JSON.stringify({ verifiedResultRows: source.length, verifiedNumericMetrics: metrics, verifiedMissingMetrics: blanks,
  verifiedDirectionRows: diagnostics.length, verifiedDirectionMetrics: diagnosticMetrics, verifiedBaselineComparisonRows: baselineRows.length,
  verifiedEntryComparisonRows: entryComparisonRows,
  verifiedOverviewRows: strategies.length, testedInMemoryRecalculation: true, testedConditionalFormatting: true,
  copyStatus: receipt.copy_status, copyHashVerified, renderedViews: views.length, primary: receipt.primary_path, copy: receipt.copy_path }));
