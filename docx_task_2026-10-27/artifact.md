# Template execution contract

## References

- Mapping form: `C:\Users\USER\OneDrive\文件\比特幣交易策略程式與資料對照表.docx`
  - SHA-256: `D269BEE1897253E4E1A524BEA3ED4A40B535FAE77615F5E21F385C68CCDC462A`
  - 9 pages, 1 section, no comments, tracked changes, images, fields, or content controls.
  - Source render: `qa_docx_source\mapping\page-1.png` through `page-9.png`.
- Diagnostic form: `C:\Users\USER\OneDrive\文件\比特幣交易策略報酬率接近零的診斷與改善指引.docx`
  - SHA-256: `249DBCACF3F06E1D1139E5AEF39761016D9EDF383D8350372BA9364288762AE8`
  - 5 pages, 1 section, no comments, tracked changes, images, fields, or content controls.
  - Source render: `qa_docx_source\diagnostic\page-1.png` through `page-5.png`.

## Page system

- US Letter portrait, 8.5 by 11 inches.
- Mapping margins: left/right 0.61, top 0.65, bottom 0.61 inches.
- Diagnostic margins: left/right 0.67, top 0.65, bottom 0.61 inches.
- One column, no first-page variation. Retain the centered gray footer with the document title.
- Long tables may continue across pages with repeated header rows. No fixed row heights.

## Typography and visual system

- Preserve the source title, heading, body, list, table, and footer formatting.
- Traditional Chinese body is visually set in a serif CJK font with Times New Roman for Latin text; do not introduce a second design system.
- Headings and titles remain black. Existing dark navy table headers use white bold text.
- Existing alternating table rows use white and pale blue-gray fills, with light gray borders.
- Keep the source's generous paragraph spacing and table padding. Narrative cells align left; short values and metrics center or right-align as appropriate.

## Editable slots

### Mapping form

- Basic information table: fill every value cell. Unknown student identity fields must say `未提供 請學生補填` rather than remain blank.
- Three program comparison tables: fill the `學生填寫內容` and `程式位置或輸出證據` columns for all 14 rows.
- Version comparison table: fill all 18 rows for all three programs.
- Checklist: mark evidence that exists and explicitly identify the missing README.
- Preserve explanatory text, headings, and existing table structure.

### Diagnostic form

- Add a `本次診斷結果` column to the first two instructional tables and fill all rows.
- Fill the 1.0, 1.5, and 2.0 volume-threshold comparison table.
- Fill the main strategy, Buy and Hold, and zero-cost comparison table.
- Add a completion/evidence column to the four requested-deliverables table.
- Replace checklist boxes with completed or incomplete status based on evidence.
- Append evidence tables for all 45 strategies using the same table style. Split exposure/exit diagnostics and profit/cost diagnostics into separate tables to maintain portrait readability.

## Content constraints

- The current 45-strategy run is authoritative for diagnostic values: `outputs\teacher_evidence_2026-10-27\current`.
- Each of the 45 strategies has an independent USD 10,000 account. Aggregated sums must be labeled as sums across independent accounts, not as one portfolio.
- The first three calendar years calculate indicators only. The main trading window is the following three years.
- The trailing 30 percent `OOS` period has already been observed and is a historical comparison, not a pristine unseen holdout.
- Strategy median values in the Buy and Hold table are descriptive medians across 45 accounts.
- Gross profit before fees and slippage equals net PnL plus reconstructed fee and slippage costs. Slippage is reconstructed exactly from recorded fills and the configured 2 bps per side.
- Do not claim profitability. The current median Full return is negative and no OOS strategy is positive.

## Fidelity gates

- Retained source files must keep their recorded SHA-256 hashes.
- Final files must preserve section geometry, footer, colors, paragraph styles, and all original instructions unless a filled response replaces a blank.
- All new tables must reuse the source table colors and borders, repeat header rows, and avoid text clipping.
- Render every final page through Word PDF export and inspect all page PNGs at 100 percent because the packaged LibreOffice renderer is unavailable on this host.
