# 比特幣45組策略與回溯滾動回測

目前正式程式版本與2026年12月4日研究報告使用的來源相同，於2026年12月5日同步。45組策略共用同一套39欄參數；每輪滾動只重新選策略，不重新調整指標數值。

## Windows執行方式

需要Python及套件環境。這是原始碼儲存庫，不含免安裝Python執行環境。

```powershell
git lfs install
git lfs pull
python -m pip install -r requirements.txt
python run_research.py
```

行情CSV沿用儲存庫既有Git LFS物件。若檔案內容只有`version https://git-lfs.github.com/spec/v1`等三行，請先執行`git lfs pull`取得實際行情。一般回測直接使用本機CSV，不需要另行下載行情。

環境備妥後也可雙擊`run_backtest.cmd`。它使用同資料夾的程式，依序尋找本機Python，不依賴作者電腦的Codex資料夾。

```powershell
# 不把Excel另複製至Downloads
python run_research.py --no-excel-copy

# 查看可用參數
python run_research.py --help
```

預設結果寫入`outputs/research`，合併Excel另複製到執行者的Downloads。執行中的紀錄由`launch_backtest.py`保存。全程使用固定CSV與預設Config即可對照正式研究；更換參數或資料將產生不同結果。

## 正式程式

| 檔案 | 用途 |
| --- | --- |
| `btc_exhaustive_backtest.py` | Config、45組策略、獨立lot、多空資金與成交模擬 |
| `backtest_indicators.py` | CSV檢查、可選OKX下載及指標 |
| `backtest_diagnostics.py` | 成本、已平倉／未平倉及方向診斷 |
| `walk_forward_btc_backtest.py` | 12個月訓練、3個月測試的回溯滾動選策略 |
| `report_metrics.py` | 等權研究曲線、分層與報告指標 |
| `excel_report.py` | XlsxWriter Excel匯出 |
| `run_research.py` | 串接主回測、滾動與合併Excel，保存來源及實際設定 |
| `launch_backtest.py` | 執行監控與UTF-8紀錄 |

`shared_config.json`是39欄預設值的核對快照；實際預設仍由主程式Config定義。

## 共用規則與資料

- A四組單指標、B十一組AND組合、C十五組加量能、D十五組再加市場背景，共45組。
- MACD 20／99／9；RSI 3，多≤42.1、空≥71.1；布林通道5期、0.3倍標準差、緩衝0.1bps；SAR步長0.003、上限0.1、距50bps。
- 共同CCI 13，多≤49.9、空≥120.1；95根均量，C／D一般門檻0.5倍；MFI 5，牛61.9、熊48.0。其餘值見完整Config。
- 每策略初始10,000 USDT，每單使用當時可用現金3%；可多空並存，空單全額保留本金。
- 已完成K線發出訊號、下一根開盤模擬成交。每lot固定停損及停利各5%，同根雙觸先停損；單邊手續費0.10%、不利滑價0.02%。
- Full與歷史尾段期末估值；回溯滾動各窗末平倉，測試資金連續承接。
- CSV SHA-256：`7249ca2f5c40125d33ed14c25ff2cf857e8fca33871a766e4e364857acb7e457`，52,584根BTC/USDT 1h，UTC 2020-10-01 05:00至2026-10-01 04:00。
- Full交易期UTC 2023-10-01 05:00至2026-10-01 05:00，不含迄時；26,304根。歷史尾段從2025-11-06 09:00起，7,892根。
- 回溯滾動測試UTC 2024-10-01 05:00至2026-10-01 05:00，不含迄時；八輪、17,520根。每輪訓練至少30筆平倉，依Sharpe、報酬、策略ID排序。

這套39欄曾使用完整歷史5,260套候選選取；歷史尾段和回溯滾動均非真正未見資料驗證，也不代表找到全域最佳參數。合成空單未包含借幣利息、資金費率或清算。

## 輸出與口徑

`automatic_backtest/`保存90列Full／尾段摘要、逐組交易／權益／未平倉、方向診斷與Config；`walk_forward/`保存八輪、排名、接續權益及交易；根目錄保存`research_run.json`、`report_metrics.json`和合併Excel。

完整Excel有9張工作表：回測總覽、結果明細、策略定義、設定與假設、多空與資金、各策略參數、滾動測試總覽、滾動八輪、報告摘要。

45帳戶的平均權益研究曲線不等於共用資金的實盤投組；個別MDD或Sharpe的平均也不等於平均曲線的風險。現行`report_metrics.py`部分`mean_gross_exposure_pct`欄實際使用`position_value`，這是部位帳面價值比；嚴格總名目曝險應以`position_notional`計算。本輪補算按後者定義，未為同步GitHub而改動正式研究引擎或參數。

## 教師修訂對照補算

`research_controls/`提供只做多、固定BTC／現金、事後同平均曝險及零成本的重跑入口，保留凍結來源快照、39欄設定與參考結果。

```powershell
python research_controls/reproduce_controls.py --output-dir outputs/replayed_controls --workers 2
```

請保留該資料夾的`source_snapshot`、`reference`及CSV位置。CSV同樣由Git LFS取得。`reference/automatic_backtest/run_metadata.json`是原正式紀錄中補算所需的設定子集；完整正式輸出保留在交付的研究重現資料附件。其他補算產出腳本保存當時的環境路徑，供追溯；搬移後以`reproduce_controls.py`為入口。

根目錄的`btc_research_backtest.py`、早期調參文件與舊輸出保留作歷史研究材料，正式入口不匯入退役研究版。`tests/`和早期工具保留原有版本，本次同步的檢查範圍記錄於`SOURCE_VERSION.json`。
