import fs from "node:fs/promises";
import path from "node:path";
import { FileBlob, SpreadsheetFile, Workbook } from "@oai/artifact-tool";

const directory = path.resolve(process.argv[2]);
const receipt = JSON.parse(await fs.readFile(path.join(directory, "excel_export.json"), "utf8"));
const metadata = JSON.parse(await fs.readFile(path.join(directory, "run_metadata.json"), "utf8"));
const workbook = await SpreadsheetFile.importXlsx(await FileBlob.load(receipt.primary_path));
const csv = await Workbook.fromCSV(await fs.readFile(path.join(directory, "summary.csv"), "utf8"), { sheetName: "Source" });
const [header, ...rows] = csv.worksheets.getItem("Source").getUsedRange().values;
const source = rows.map(row => Object.fromEntries(header.map((key, i) => [key, row[i]])));
const fields = ["initial_equity", "final_equity", "total_return_pct", "annualized_return_pct", "closed_legs", "round_trips", "long_round_trips", "short_round_trips", "win_rate_pct", "profit_factor", "max_drawdown_pct", "sharpe_hourly_annualized", "time_in_market_pct"];
const detail = workbook.worksheets.getItem("結果明細");
const actual = detail.getRange("A6:S95").values;
let metrics = 0;
for (let i = 0; i < source.length; i++) {
  const row = source[i];
  if (actual[i][0] !== row.strategy || actual[i][5] !== row.sample) throw Error("Result row identity mismatch");
  for (let j = 0; j < fields.length; j++) {
    const field = fields[j], raw = row[field], value = actual[i][j + 6];
    if (raw == null || raw === "") {
      if (value != null && value !== "") throw Error(`Expected blank ${field}`);
    } else {
      const expected = Number(raw) * (field.endsWith("_pct") ? 0.01 : 1);
      if (typeof value !== "number" || Math.abs(value - expected) > 1e-8) throw Error(`Metric mismatch ${field}`);
      metrics++;
    }
  }
}
const compare = workbook.worksheets.getItem("調整比較");
const comparisons = compare.getRange("A6:M95").values;
const baseline = new Map(metadata.entry_filter_comparison.baseline_results.map(row => [`${row.strategy}|${row.sample}`, row]));
for (let i = 0; i < source.length; i++) {
  const row = source[i], old = baseline.get(`${row.strategy}|${row.sample}`), got = comparisons[i];
  const expected = [Number(old.final_equity), Number(row.final_equity), Number(row.final_equity) - Number(old.final_equity), Number(old.total_return_pct) / 100, Number(row.total_return_pct) / 100, Number(row.total_return_pct) - Number(old.total_return_pct)];
  for (let j = 0; j < expected.length; j++) if (Math.abs(got[j + 2] - expected[j]) > 1e-8) throw Error(`Comparison mismatch ${row.strategy}/${row.sample}`);
  const delta = expected[2];
  const label = Number(row.round_trips) === 0 ? "無交易" : delta > 1e-8 ? (Number(row.total_return_pct) < 0 ? "減虧" : "改善") : delta < -1e-8 ? "下降" : "相同";
  if (got[12] !== label) throw Error(`Comparison status mismatch ${row.strategy}/${row.sample}`);
}
// Disposable in-memory input edit: confirm links and differences actually recalc.
const saved = detail.getRange("H6:I6").values;
const before = compare.getRange("D6:H6").values[0];
detail.getRange("H6:I6").values = [[saved[0][0] + 1, saved[0][1] + 0.0001]];
workbook.recalculate();
const after = compare.getRange("D6:H6").values[0];
if (Math.abs(after[0] - before[0] - 1) > 1e-8 || Math.abs(after[1] - before[1] - 1) > 1e-8 || Math.abs(after[4] - before[4] - 0.01) > 1e-8) throw Error("Comparison input-change recalculation failed");
detail.getRange("H6:I6").values = saved;
workbook.recalculate();
const errors = await workbook.inspect({ kind: "match", searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!", options: { useRegex: true, maxResults: 50 }, summary: "Report formula scan" });
console.log(errors.ndjson);
if (/#REF!|#DIV\/0!|#VALUE!|#NAME\?|#N\/A|#NUM!|#NULL!|#SPILL!|#CALC!/.test(errors.ndjson.replace(/"searchTerm":"[^"]*"/g, ""))) throw Error("Formula error in saved report");
console.log((await workbook.inspect({ kind: "table", range: "調整比較!A5:H9", include: "values,formulas", tableMaxRows: 5, tableMaxCols: 8, maxChars: 1700 })).ndjson);
await fs.mkdir(path.join(directory, "qa"), { recursive: true });
const views = [
  ["回測總覽", "A2:Q14", "overview"],
  ["結果明細", "A2:S12", "detail"],
  ["策略定義", "A2:E14", "strategies"],
  ["設定與假設", "A2:C29", "settings"],
  ["設定與假設", "A61:C82", "notes"],
  ["調整比較", "A2:M15", "comparison"],
  ["調整比較", "O5:O11", "method"],
];
for (const [sheetName, range, name] of views) {
  if (process.argv.includes("--only-comparison") && sheetName !== "調整比較") continue;
  const preview = await workbook.render({ sheetName, range, scale: 1.3, format: "png" });
  await fs.writeFile(path.join(directory, "qa", name + ".png"), new Uint8Array(await preview.arrayBuffer()));
}
console.log(JSON.stringify({ verifiedResultRows: source.length, verifiedMetrics: metrics, verifiedComparisonRows: comparisons.length, testedInMemoryRecalculation: true, copyStatus: receipt.copy_status, primary: receipt.primary_path, copy: receipt.copy_path }));
