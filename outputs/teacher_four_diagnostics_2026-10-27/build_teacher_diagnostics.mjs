import fs from "node:fs/promises";
import path from "node:path";
import { SpreadsheetFile, Workbook } from "@oai/artifact-tool";

const root = "C:/Users/USER/OneDrive/文件/ChatGPT/New project";
const outDir = path.join(root, "outputs/teacher_four_diagnostics_2026-10-27");
const csvPath = path.join(root, "docx_task_2026-10-27/strategy_diagnostics.csv");
const evidencePath = path.join(root, "docx_task_2026-10-27/teacher_evidence.json");
const outputPath = path.join(outDir, "比特幣交易策略四份診斷資料_2026-10-27.xlsx");

const csvText = await fs.readFile(csvPath, "utf8");
const evidence = JSON.parse(await fs.readFile(evidencePath, "utf8"));

function parseCsv(text) {
  const lines = text.replace(/^\uFEFF/, "").trim().split(/\r?\n/);
  const headers = lines[0].split(",");
  return lines.slice(1).map((line) => {
    const parts = line.split(",");
    return Object.fromEntries(headers.map((h, i) => [h, parts[i] ?? ""]));
  });
}

const n = (value) => Number(value);
const rows = parseCsv(csvText);
const full = rows.filter((row) => row.sample === "full");
if (full.length !== 45) throw new Error(`Expected 45 full-sample strategies, found ${full.length}`);

const wb = Workbook.create();
const exposure = wb.worksheets.add("部位與曝險");
const pnl = wb.worksheets.add("損益拆解");
const conditions = wb.worksheets.add("策略條件");
const comparison = wb.worksheets.add("Buy Hold比較");

const FONT = "Arial";
const NAVY = "#1F4E78";
const BLUE = "#D9EAF7";
const LIGHT_BLUE = "#EAF3F8";
const BORDER = "#B7C9D6";
const TEXT = "#1F2937";
const MUTED = "#5B6573";
const GREEN_FILL = "#E2F0D9";
const GREEN_TEXT = "#006100";
const RED_FILL = "#FCE4D6";
const RED_TEXT = "#9C0006";
const MONEY = '$#,##0.00;[Red]($#,##0.00);-';
const PCT = '0.00%;[Red](0.00%);-';
const NUM = '#,##0;[Red](#,##0);-';
const DEC = '0.00;[Red](0.00);-';

function styleBase(sheet, usedRange) {
  sheet.showGridLines = false;
  sheet.getRange(usedRange).format.font = { name: FONT, size: 10, color: TEXT };
  sheet.getRange(usedRange).format.verticalAlignment = "center";
  sheet.getRange("A2").format.font = { name: FONT, size: 15, bold: true, color: NAVY };
  sheet.getRange("A3:F3").format.borders = { bottom: { style: "medium", color: NAVY } };
  sheet.getRange("A4:K4").format.font = { name: FONT, size: 9, italic: true, color: MUTED };
}

function styleSummary(sheet, labelRange, valueRange) {
  sheet.getRange(labelRange).format = {
    fill: LIGHT_BLUE,
    font: { name: FONT, size: 9, bold: true, color: NAVY },
    horizontalAlignment: "center",
    verticalAlignment: "center",
    wrapText: true,
    borders: { bottom: { style: "thin", color: BORDER } },
  };
  sheet.getRange(valueRange).format.font = { name: FONT, size: 12, bold: true, color: TEXT };
  sheet.getRange(valueRange).format.horizontalAlignment = "center";
}

function styleTable(sheet, address, tableName) {
  const table = sheet.tables.add(address, true, tableName);
  table.style = "TableStyleMedium2";
  table.showBandedRows = true;
  table.showFilterButton = true;
  table.getHeaderRowRange().format = {
    fill: NAVY,
    font: { name: FONT, size: 10, bold: true, color: "#FFFFFF" },
    horizontalAlignment: "center",
    verticalAlignment: "center",
    wrapText: true,
    borders: {
      insideVertical: { style: "thin", color: "#FFFFFF" },
      bottom: { style: "medium", color: NAVY },
    },
  };
  return table;
}

function addPositiveNegativeFormatting(range) {
  range.conditionalFormats.add("cellIs", {
    operator: "greaterThan",
    formula: 0,
    format: { fill: GREEN_FILL, font: { color: GREEN_TEXT } },
  });
  range.conditionalFormats.add("cellIs", {
    operator: "lessThan",
    formula: 0,
    format: { fill: RED_FILL, font: { color: RED_TEXT } },
  });
}

// 1. 部位與曝險診斷表
exposure.getRange("A2:F2").values = [["部位與曝險診斷表", null, null, null, null, null]];
exposure.getRange("A4:F4").values = [["期間：2023-10-01 至 2026-10-01｜每組策略獨立使用 USD 10,000｜每次下單為下單當下可用現金的 3%", null, null, null, null, null]];
exposure.getRange("A5:F5").values = [["每組初始資金", "45 組總進場次數", "全部進場加權平均下單", "各組平均曝險中位數", "各組 Time in Market 中位數", "策略組數"]];
exposure.getRange("A6:F6").formulas = [[
  "=B11",
  "=SUM(C11:C55)",
  "=SUMPRODUCT(C11:C55,D11:D55)/SUM(C11:C55)",
  "=MEDIAN(E11:E55)",
  "=MEDIAN(F11:F55)",
  "=ROWS(A11:A55)",
]];
exposure.getRange("A10:F55").values = [[
  "策略組合", "初始資金 (USD)", "進場次數", "平均下單金額 (USD)", "平均持倉比率", "Time in Market",
], ...full.map((r) => [
  r.strategy,
  evidence.current_config.initial_cash,
  n(r.entries),
  n(r.average_order_usd),
  n(r.average_exposure_pct) / 100,
  n(r.time_in_market_pct) / 100,
])];
styleBase(exposure, "A2:F55");
styleSummary(exposure, "A5:F5", "A6:F6");
styleTable(exposure, "A10:F55", "ExposureDiagnostics");
exposure.getRange("A6").format.numberFormat = MONEY;
exposure.getRange("B6").format.numberFormat = NUM;
exposure.getRange("C6").format.numberFormat = MONEY;
exposure.getRange("D6:E6").format.numberFormat = PCT;
exposure.getRange("F6").format.numberFormat = NUM;
exposure.getRange("B11:B55").format.numberFormat = MONEY;
exposure.getRange("C11:C55").format.numberFormat = NUM;
exposure.getRange("D11:D55").format.numberFormat = MONEY;
exposure.getRange("E11:F55").format.numberFormat = PCT;
exposure.getRange("A2:A55").format.columnWidth = 27;
exposure.getRange("B2:B55").format.columnWidth = 18;
exposure.getRange("C2:C55").format.columnWidth = 15;
exposure.getRange("D2:D55").format.columnWidth = 22;
exposure.getRange("E2:F55").format.columnWidth = 19;
exposure.getRange("A5:F6").format.rowHeight = 28;
exposure.getRange("A10:F10").format.rowHeight = 30;
exposure.freezePanes.freezeRows(10);
exposure.freezePanes.freezeColumns(1);
exposure.tabColor = NAVY;

// 2. 損益拆解表
pnl.getRange("A2:K2").values = [["損益拆解表", null, null, null, null, null, null, null, null, null, null]];
pnl.getRange("A4:K4").values = [["下列加總是 45 個獨立帳戶的研究統計，不代表一個共用 USD 450,000 的投資組合；總淨利包含期末未平倉市價損益。", null, null, null, null, null, null, null, null, null, null]];
pnl.getRange("A5:H5").values = [["總毛利", "手續費", "滑價", "總交易成本", "總淨利", "已平倉交易", "加權平均持有時間", "期末未平倉"]];
pnl.getRange("A6:H6").formulas = [[
  "=SUM(B11:B55)",
  "=SUM(C11:C55)",
  "=SUM(D11:D55)",
  "=SUM(E11:E55)",
  "=SUM(H11:H55)",
  "=SUM(I11:I55)",
  "=SUMPRODUCT(I11:I55,J11:J55)/SUM(I11:I55)",
  "=SUM(L11:L55)",
]];
pnl.getRange("A10:L55").values = [[
  "策略組合", "毛利（成本前）", "手續費", "滑價", "總成本", "已實現淨利", "未實現淨利", "總淨利", "已平倉交易", "平均持有時間（小時）", "總報酬率", "期末未平倉",
], ...full.map((r) => [
  r.strategy,
  n(r.gross_pnl_before_fee_slippage),
  n(r.fees),
  n(r.slippage),
  n(r.total_cost),
  n(r.realized_net_pnl),
  n(r.unrealized_net_pnl),
  n(r.net_pnl),
  n(r.take_profit_exits) + n(r.stop_loss_exits) + n(r.other_exits),
  n(r.average_holding_hours),
  n(r.total_return_pct) / 100,
  n(r.open_positions),
])];
styleBase(pnl, "A2:L55");
styleSummary(pnl, "A5:H5", "A6:H6");
styleTable(pnl, "A10:L55", "PnlDiagnostics");
pnl.getRange("A6:E6").format.numberFormat = MONEY;
pnl.getRange("F6").format.numberFormat = NUM;
pnl.getRange("G6").format.numberFormat = '0.0 "小時"';
pnl.getRange("H6").format.numberFormat = NUM;
pnl.getRange("B11:H55").format.numberFormat = MONEY;
pnl.getRange("I11:I55").format.numberFormat = NUM;
pnl.getRange("J11:J55").format.numberFormat = '0.0 "小時"';
pnl.getRange("K11:K55").format.numberFormat = PCT;
pnl.getRange("L11:L55").format.numberFormat = NUM;
addPositiveNegativeFormatting(pnl.getRange("B11:B55"));
addPositiveNegativeFormatting(pnl.getRange("F11:H55"));
addPositiveNegativeFormatting(pnl.getRange("K11:K55"));
pnl.getRange("A2:A55").format.columnWidth = 27;
pnl.getRange("B2:H55").format.columnWidth = 17;
pnl.getRange("I2:I55").format.columnWidth = 15;
pnl.getRange("J2:J55").format.columnWidth = 21;
pnl.getRange("K2:L55").format.columnWidth = 16;
pnl.getRange("A5:H6").format.rowHeight = 28;
pnl.getRange("A10:L10").format.rowHeight = 32;
pnl.freezePanes.freezeRows(10);
pnl.freezePanes.freezeColumns(1);
pnl.tabColor = "#4472C4";

// 3. 策略條件診斷表
conditions.getRange("A2:I2").values = [["策略條件診斷表", null, null, null, null, null, null, null, null]];
conditions.getRange("A4:I4").values = [["訊號符合後即嘗試進場；同一組合可同時持有多筆倉位。出場僅有停利 +5%、停損 -5%；期末未平倉不列入出場。", null, null, null, null, null, null, null, null]];
conditions.getRange("A5:I5").values = [["總訊號", "實際成交", "拒絕成交", "停利出場", "停損出場", "其他出場", "期末未平倉", "成交率", "已平倉率"]];
conditions.getRange("A6:I6").formulas = [[
  "=SUM(B11:B55)",
  "=SUM(D11:D55)",
  "=SUM(C11:C55)",
  "=SUM(E11:E55)",
  "=SUM(F11:F55)",
  "=SUM(G11:G55)",
  "=SUM(H11:H55)",
  "=B6/A6",
  "=(B6-G6)/B6",
]];
conditions.getRange("A10:J55").values = [[
  "策略組合", "訊號次數", "拒絕次數", "實際成交", "停利次數", "停損次數", "其他出場", "期末未平倉", "成交率", "已平倉率",
], ...full.map((r) => {
  const signals = n(r.signals);
  const entries = n(r.entries);
  const open = n(r.open_positions);
  return [
    r.strategy,
    signals,
    n(r.rejected),
    entries,
    n(r.take_profit_exits),
    n(r.stop_loss_exits),
    n(r.other_exits),
    open,
    signals ? entries / signals : null,
    entries ? (entries - open) / entries : null,
  ];
})];
styleBase(conditions, "A2:J55");
styleSummary(conditions, "A5:I5", "A6:I6");
styleTable(conditions, "A10:J55", "ConditionDiagnostics");
conditions.getRange("A6:G6").format.numberFormat = NUM;
conditions.getRange("H6:I6").format.numberFormat = PCT;
conditions.getRange("B11:H55").format.numberFormat = NUM;
conditions.getRange("I11:J55").format.numberFormat = PCT;
conditions.getRange("A2:A55").format.columnWidth = 27;
conditions.getRange("B2:H55").format.columnWidth = 14;
conditions.getRange("I2:J55").format.columnWidth = 14;
conditions.getRange("A5:I6").format.rowHeight = 28;
conditions.getRange("A10:J10").format.rowHeight = 30;
conditions.freezePanes.freezeRows(10);
conditions.freezePanes.freezeColumns(1);
conditions.tabColor = "#5B9BD5";

// 4. Buy and Hold 比較表
const actual = evidence.comparison.strategy_median_actual;
const hold = evidence.comparison.buy_and_hold;
const zero = evidence.comparison.strategy_median_zero_cost;
comparison.getRange("A2:D2").values = [["Buy and Hold 比較表", null, null, null]];
comparison.getRange("A4:D4").values = [["相同期間：2023-10-01 至 2026-10-01｜相同初始資金：USD 10,000", null, null, null]];
comparison.getRange("A5:D5").values = [["策略欄為 45 個獨立帳戶的中位數。Buy and Hold 於期初買入並持有至期末，成本只計期初買入的手續費與滑價。", null, null, null]];
comparison.getRange("A8:D16").values = [[
  "比較指標", "45 組策略中位數（實際成本）", "Buy and Hold", "45 組策略中位數（零成本）",
],
  ["初始資金 (USD)", evidence.current_config.initial_cash, hold.initial_equity, evidence.current_config.initial_cash],
  ["期末資產 (USD)", null, null, null],
  ["總報酬率", actual.total_return_pct / 100, hold.total_return_pct / 100, zero.total_return_pct / 100],
  ["年化報酬率", actual.annualized_return_pct / 100, hold.annualized_return_pct / 100, zero.annualized_return_pct / 100],
  ["最大回撤", actual.max_drawdown_pct / 100, hold.max_drawdown_pct / 100, zero.max_drawdown_pct / 100],
  ["Sharpe Ratio", actual.sharpe, hold.sharpe, zero.sharpe],
  ["交易成本 (USD)", actual.trading_cost, hold.entry_fee + hold.entry_slippage, zero.trading_cost],
  ["Time in Market", actual.time_in_market_pct / 100, hold.time_in_market_pct / 100, zero.time_in_market_pct / 100],
];
comparison.getRange("B10:D10").formulas = [["=B9*(1+B11)", "=C9*(1+C11)", "=D9*(1+D11)"]];
styleBase(comparison, "A2:D16");
styleTable(comparison, "A8:D16", "BuyHoldComparison");
comparison.getRange("B9:D10").format.numberFormat = MONEY;
comparison.getRange("B11:D13").format.numberFormat = PCT;
comparison.getRange("B14:D14").format.numberFormat = DEC;
comparison.getRange("B15:D15").format.numberFormat = MONEY;
comparison.getRange("B16:D16").format.numberFormat = PCT;
addPositiveNegativeFormatting(comparison.getRange("B11:D14"));
comparison.getRange("A2:A16").format.columnWidth = 24;
comparison.getRange("B2:B16").format.columnWidth = 31;
comparison.getRange("C2:C16").format.columnWidth = 22;
comparison.getRange("D2:D16").format.columnWidth = 31;
comparison.getRange("A8:D8").format.rowHeight = 34;
comparison.getRange("A9:A16").format.font = { name: FONT, size: 10, bold: true, color: TEXT };
comparison.tabColor = "#70AD47";

// Alignment and final calculation.
for (const sheet of [exposure, pnl, conditions, comparison]) {
  const used = sheet.getUsedRange();
  used.format.verticalAlignment = "center";
}

wb.recalculate();

await fs.mkdir(outDir, { recursive: true });
for (const spec of [
  ["部位與曝險", "A1:F22", "preview_01_exposure.png"],
  ["損益拆解", "A1:L22", "preview_02_pnl.png"],
  ["策略條件", "A1:J22", "preview_03_conditions.png"],
  ["Buy Hold比較", "A1:D18", "preview_04_buy_hold.png"],
]) {
  const [sheetName, range, fileName] = spec;
  const preview = await wb.render({ sheetName, range, scale: 1.25, format: "png" });
  await fs.writeFile(path.join(outDir, fileName), new Uint8Array(await preview.arrayBuffer()));
}

const keyInspect = await wb.inspect({
  kind: "table",
  range: "Buy Hold比較!A8:D16",
  include: "values,formulas",
  tableMaxRows: 12,
  tableMaxCols: 6,
  maxChars: 5000,
});
await fs.writeFile(path.join(outDir, "verification_buy_hold.txt"), keyInspect.ndjson, "utf8");

const errors = await wb.inspect({
  kind: "match",
  searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!",
  options: { useRegex: true, maxResults: 300 },
  summary: "final formula error scan",
  maxChars: 5000,
});
await fs.writeFile(path.join(outDir, "verification_formula_errors.txt"), errors.ndjson, "utf8");

const output = await SpreadsheetFile.exportXlsx(wb);
await output.save(outputPath);

console.log(JSON.stringify({ outputPath, fullRows: full.length, sheets: 4 }, null, 2));
