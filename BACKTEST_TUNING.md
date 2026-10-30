# 回測調參說明

所有可調整的數字都集中在 [`btc_exhaustive_backtest.py`](btc_exhaustive_backtest.py) 的 `Config` 類別。只要修改等號右邊的數字，再重新執行回測即可；不用改進場或出場的策略程式。

目前版本是 **多空獨立多倉位、前三年指標歷史＋後三年交易、僅固定停損停利** 的 v6 引擎。全部45組各自獨立回測，每組初始資金10,000美金；預設每次下單名義額為**成交當下可用現金的3%**，組與組不共用資金，同組多空則共用現金。這不是帳戶總權益的3%，也不是停損風險比例。

## 2026-10-22 中度放寬進場門檻

目標是讓45組都有更多進場機會，不強制湊成交。仍保留每組命名指標的 **AND交集**，CCI共用濾網、逆勢方向確認、D市場狀態限制均沒有刪除；不改成OR、延遲確認視窗或投票制，也不改資金、成本、出場和資料時窗。

| 條件 | 2026-10-20 CCI版 | 目前預設 |
|---|---|---|
| RSI 多單上限／空單下限 | 30／70 | 40／60 |
| 布林標準差倍數 | 1.5 | 1.0 |
| CCI 多單上限／空單下限 | -100／100 | -50／50 |
| C／D 成交量／20期均量 | 2倍 | 1.5倍 |
| 熊市多單／牛市空單成交量 | 3倍 | 2倍，仍須價格方向確認 |
| risk背景空單成交量 | 3倍 | 2倍，仍須收盤低於前收 |

MACD12／24／9、RSI14期、布林18期、CCI20期及SAR參數不變。一般C／D量門檻為1.5倍，逆勢仍提高至2倍，並未讓逆勢單與一般單完全相同。

先比較預先指定的原版、中度及更寬鬆門檻，只檢查訊號覆蓋，不用歷史獲利挑選參數。中度已使Full與OOS各45組都有可於下一根開盤執行的訊號，且保留原版每個方向的全部合格時點，因此不繼續採更寬鬆版本。這不是未見資料上的驗證，也不是收益改善保證；最少樣本組在OOS訊號檢查仍只有2次，不能據此估計可靠勝率。

實際成交仍以完整回測的 `entries_count` 為準。新Excel「改版比較」另列原／新開倉筆數與差異，開倉包括已平及未平倉，不等於已平倉筆數，也不是保證可在實盤成交的訊號。

## CCI 作共用進場濾網，SAR 保留單獨及組合進場

四個基礎指標仍是 **MACD、RSI、布林通道、SAR**。A 為4組單指標，B為11組兩項／三項／四項交集，C在全部15種條件上加成交量，D再加市況，合計仍是45組。CCI不加入指標排列，不增加 `A_CCI` 或其他 CCI 組合。

目前預設 `entry_cci_filter_enabled = True`、`cci_period = 20`、`cci_long_max = -50.0`、`cci_short_min = 50.0`。全部45組的多單額外要求 **CCI ≤ -50**，空單額外要求 **CCI ≥ 50**。這是偏離均值的均值回歸版本，不是突破 +100 追多的版本；10月20日較嚴格版本採-100／+100，仍保留當時的結果。這些數值是可修改的起始設定，並非已證實的最佳參數。

CCI使用典型價格 `TP = (high + low + close) / 3`，計算 `CCI = (TP - SMA(TP, n)) / (0.015 × MD)`。週期n必須是至少2的整數，避免回測接受週期1、報表卻無法匯出的不一致。其中MD是同一個n根視窗中，每個TP與**該視窗平均TP**之差的絕對值平均，不是價格標準差，也不是把每天不同均線的誤差再平均。資料不足、MD為零或CCI不是有限數值時，啟用中的CCI濾網不放行。只使用本根及更早已完成的資料。

`entry_sar_confirmation = False` 為新版預設：SAR不再強制限制所有策略。只有指定SAR的單獨策略／組合才要求多單收盤高於SAR、空單低於SAR。例如 `A_MACD` 是MACD加CCI及其他共用條件，`A_SAR` 是SAR加CCI及其他共用條件，`B_MACD_SAR` 則同時要求MACD與SAR再加CCI。A的「單指標」指命名的基礎條件，不代表跳過CCI、逆勢或risk專用濾網。

CCI和SAR都不觸發出場，進場仍在本根收盤確認、下一根開盤成交，符合條件的每根都可新增獨立倉位。CCI與RSI／布林通道有資訊重疊，相關高階組合可能樣本很少或沒有交易；不能只因條件同時成立就推論報酬提高。

可單次調整或停用CCI，例如：

```powershell
.\run_backtest.cmd --cci-period 20 --cci-long-max -120 --cci-short-min 120 --output-dir outputs\cci_120
.\run_backtest.cmd --no-entry-cci-filter --output-dir outputs\without_cci
```

`--no-entry-cci-filter`只停用CCI，不會自動重開舊版共用SAR。若要重現v5的進場設定，須明確同時指定 `--no-entry-cci-filter --entry-sar-confirmation`，並核對其他設定、行情及時窗。舊共用SAR開關僅保留給明確的歷史實驗，不是本次預設。

## 下單金額：每筆重算可用現金3%

預設 `fixed_trade_notional = None`、`trade_cash_fraction = 0.03`。每次開倉前，以最新可用現金乘比例；已占用本金、未實現浮盈、空單賣出所得不納入基數。進場手續費另扣。初始現金10,000美元時第一筆名義額300美元，另付0.30美元進場費，剩9,699.70美元；若無其他收支，下一筆名義額為290.991美元，再另扣其進場費。不強制四捨五入成整數或美分，也不新增交易所最低單限制。

開盤已發生的停損／停利先結算，再計算新單金額；尚未發生的盤中出場不提前提供資金。同一開盤若有兩方向訊號，先多後空，第二筆用第一筆扣本金及費用後的最新現金重算。多空相同，已持倉仍可加新倉，出場仍各筆±5%。

當次可用 `--trade-cash-fraction 0.03` 指定比例（0.03=3%，不是3），會明確啟用比例模式。為重現舊研究，保留 `--trade-notional 100` 或把 `fixed_trade_notional` 設正數切固定模式；兩個CLI選項互斥。比例模式才是新版預設，單純雙擊不會再固定100美元。

10月18日的階段報告及舊Excel都是當時固定100美元的歷史快照，不會因修改程式而改寫。

`shorts_enabled = True` 讓全部 45 組都可依原指標的對稱條件做空；設 `False` 或當次使用 `--no-shorts` 可停用空單。多空倉獨立，不因相反方向訊號而自動反轉或平掉既有倉位。MACD 保留 12／24／9，布林保留18期、標準差倍數目前為1.0。D 允許在 **牛市 bull、熊市 bear、盤整 choppy** 三種狀態新增多單或空單，risk 擋 D 的雙向新進場。A／B／C 的 risk 多單條件不變，risk 空單則套用專用濾網。**市場狀態變化不會退出既有倉位**。

v4 當時唯一新增的交易限制：`risk_short_filter_enabled = True` 時，背景為 **risk** 的空單，除了原組合全部條件，還必須成交量至少為正值均量的3倍，並且本根收盤低於前根收盤。**目前中度放寬版把這個量門檻降為2倍，方向確認不變**。risk 是未符合牛、熊、盤整分類的剩餘背景，不代表熊市。`risk_short_volume_multiple` 可改倍數；方向確認固定啟用，與逆勢方向開關分開。`--no-risk-short-filter` 只移除此risk空單加嚴條件，不自動還原v3的其他設定，也不等於更早的只做多版本。

v4／v5當時保留共用SAR。v6依新需求改為共用CCI、預設停用共用SAR；仍不加入冷卻、只交叉進場、倉數上限或其他出場條件。

全部 45 組的**逆勢進場**再加較強確認：熊市做多或牛市做空，必須符合原指標、共用濾網、所屬 C／D 條件，且成交量至少為均量 **2 倍**。`countertrend_direction_confirmation = True` 時，熊市多單還要求收盤高於前根收盤，牛市空單要求收盤低於前根收盤。順勢及盤整不加這個逆勢門檻，仍須滿足原各組條件。可用 `countertrend_volume_multiple` 調整倍數，不能把牛熊市判定本身當作自動進場指令。

目前共用CCI啟用，共用SAR、EMA與一般方向確認預設停用。每根已完成 K 線，只要該方向的完整指標及濾網條件成立，就安排下一根開盤新增一筆獨立倉位；**不要求 false→true，也不要求目前空手**。同組可同時有多筆多空倉，均有獨立 position ID。停用共用SAR解除了舊版對所有策略的強制SAR限制，但45組仍會重疊，不是45個獨立樣本。舊進場濾網研究見 [`STRATEGY_ADJUSTMENT.md`](STRATEGY_ADJUSTMENT.md)，其績效不是目前版本結果。

市況原分類公式不變，自 v3 起均用**前一根已完成 K 線的市況**判斷本根是否逆勢及 D 是否允許進場：`entry_regime = regime.shift(1)`。時間順序是「前根判市況 → 本根收盤檢查指標、成交量與方向 → 下一根開盤成交」。這避免同根 bear 分類要求下跌，卻又要求做多反彈上漲的互斥問題；沒有使用未來資料。

## 資料與交易期間：前三年＋後三年

`indicator_history_years = 3`、`trading_years = 3` 採用日曆年，而不是把列數除以二或固定 365 天；閏年也按日期計算。以資料第一根為起點，前三年只提供指標歷史，接著三年才允許成交及計算交易績效。指標會在後三年持續使用當時以前已完成的行情更新，不會一次偷看未來資料。

預設本地行情從 2020-10-01 05:00 UTC 開始，因此主要交易區間是 **2023-10-01 05:00 UTC 至 2026-10-01 05:00 UTC（不含結束時間）**。資料必須完整覆蓋所設定的歷史與交易年數，資料不足會明確停止；超過結束時間的 K 線不納入本次交易。前三年不成交、不產生損益、不繼承任何倉位。第一個交易開盤可使用最後一根歷史期已完成 K 線的訊號，這不是在歷史期成交。

| 樣本名稱 | 真正涵蓋的交易時間 | 初始帳戶 |
|---|---|---|
| Full | 後三年完整主要交易區間，不包含前三年績效 | 每組 10,000 美金、空倉 |
| OOS | 後三年最後 30% 的 K 線區間，另行重跑 | 每組再從 10,000 美金、空倉開始，不繼承 Full 的部位 |

OOS 名稱為了報表相容而保留。這段資料已在先前研究看過，**只是既有歷史對照，不是全新未見資料驗證**。Full 和 OOS 不能相加，45 組報酬也不能相加當成共用帳戶績效。

可用 `--indicator-history-years 3 --trading-years 3` 單次覆寫年數、`--oos-ratio 0.30` 覆寫末段比例；若改年數，CSV 必須覆蓋新的完整期間。`--years 6` 只控制明確加上 `--fetch` 時的下載年數，雙擊入口預設不下載。

## 新增多空診斷與改版比較

每次執行皆產生 `direction_diagnostics.csv`；45 組 × Full/OOS × 多空，共 180 列。Excel 的「多空與資金」列出每方向的已平倉毛利、進出場費用、淨利、未平倉淨損益、下單嘗試、成交、現金不足拒單與平均占用本金。兩方向總淨損益可對帳最終權益減初始資金。未平倉只計已付進場費，不假設已支付未來出場費。

持倉及雙向混持比例取每小時收盤快照，不是精確的盤中持倉時間；雙向混持根數在多空兩列重複呈現，不可相加。現金拒單數也不是「錯失的獲利」。

目前可附加 `--baseline-dir outputs\backtest_cci_filter_2026-10-20`，比較10月20日嚴格CCI版與本次中度放寬版；兩者均是v6，CCI啟用、共用SAR停用、3%下單方式相同。程式先核對設定，再輸出 `baseline_comparison.csv` 與Excel「改版比較」，逐一記錄8個門檻差異；報酬差異使用百分點，不是倍數，並另列原／新實際開倉筆數與差值。歷史缺少開倉欄位時標示無資料，不冒充零筆。這次改動RSI、布林、CCI與量門檻，不能把差異全部歸因於某一指標，也不能稱單變因實驗。10月20日v5→v6對照另有啟用CCI、停用共用SAR的差異；舊v4／v3基準若還包含金額或risk濾網差異，須依metadata分別說明。未指定基準時比較CSV為空表，避免重用輸出資料夾誤用過期比較。這只是已見歷史資料的對照，不是未見資料驗證。

## 多筆倉位與可用資金（執行規則）

每個合格收盤訊號安排下一根開盤新增「當下可用現金×3%」名義額的多單或空單，即使同一策略已有同方向或相反方向未平倉，也可以新增。每筆有自己的金額、成交價、方向、停損價、停利價及position ID，互不合併平均成本，也不自動反轉。

每筆多單與空單開倉時，均從可用現金保留／扣除**當筆名義額＋進場手續費**。目前3%比例及單邊0.1%費率，每筆共使用成交前現金的3.003%。空單賣出所得不加入可用現金，不借款、不把浮盈當現金，也不設固定筆數上限。平倉釋放該筆實際本金與損益並扣出場費，才可供後續訊號使用。零現金或浮點數無法表示的有效金額不下單；沒有任意美元最低單，未實作交易所最小張數限制。

因每筆金額不同，平均保留本金取逐小時各筆實際進場本金總和的平均，不再用平均倉位數乘100。多空各自保留本金仍須合計等於帳戶總保留本金。

空單使用現貨 OHLCV 近似衍生品損益，未計資金費率、借貸、清算、基差、交易所保證金及實際撮合限制；這不是 OKX 實盤結果，也不是實際現貨裸賣空。

## 新版執行入口

修改 `Config` 後，直接雙擊同一資料夾中的 [`run_backtest.cmd`](run_backtest.cmd)，就會以目前的設定重新執行全部 45 組策略。它使用本地的 `BTC_USDT_OKX_1h_6y_2026-10-01.csv`，不下載新行情、不連線下單；預設結果存放於 `outputs\automatic_backtest`，Excel 會自動匯出並複製一份到 Windows 的 Downloads（下載）資料夾。雙擊執行結束後視窗會保留，方便閱讀成功或錯誤訊息。

這個入口會切換到專案目錄，優先使用此電腦的 Codex 內建 Python，再依序嘗試 `python`、`py -3`。也可以從專案目錄用 PowerShell 執行，附加的參數會傳給新版主程式；有附加參數時不會在結束後暫停：

```powershell
.\run_backtest.cmd --trade-cash-fraction 0.03 --output-dir outputs\my_new_backtest
```

### 雙擊後如何確認有在執行

黑色視窗出現後請先不要關閉。程式會先讀取行情、計算指標，再顯示 `[1/45]` 至 `[45/45]`；每組都要計算 Full 與 OOS，並非點兩下就立刻產生 Excel。最後還要完成 Excel 匯出與 Downloads 副本，看到 `SUCCESS` 才代表該指令成功結束。實際報告與副本位置會印在視窗內。

新版入口透過 `launch_backtest.py` 把畫面訊息和錯誤同步保存到 `outputs\launcher_logs\launcher_日期時間_程序編號.log`。每次執行都有獨立日誌，不會覆寫上一份。如果失敗，請提供最新日誌末尾的錯誤文字；如果只剩 `strategy_catalog.csv`、沒有 `summary.csv` 和 `excel_export.json`，代表回測尚未完整完成。強制關閉視窗仍可能中止回測，但已寫入的進度會留在日誌。

想先驗證啟動方式、不計算回測，可以在 PowerShell 執行：

```powershell
.\run_backtest.cmd --help
```

這個指令只檢查啟動及選項列印，不會產生回測結果或 Excel，也不能替代完整回測驗證。請保留 `run_backtest.cmd`、`launch_backtest.py` 與主程式在同一資料夾。

`btc_research_backtest.py` 與 `walk_forward_btc_backtest.py` 是保留的舊研究版本，策略數量、出場規則及輸出流程不同，不代表目前的 45 組新版。舊文件 [`PROJECT_DESIGN.md`](PROJECT_DESIGN.md) 也僅保留原研究設計。請以本指南和 `btc_exhaustive_backtest.py` 為目前版本依據。

## 常用進場門檻

| 指標／條件 | 可調欄位 | 預設規則 |
|---|---|---|
| MACD | `macd_fast`、`macd_slow`、`macd_signal`、`macd_signal_gap_bps` | 多單 MACD 高於訊號線，空單低於訊號線；gap 為 0 不要求額外距離。 |
| RSI | `rsi_period`、`rsi_entry_oversold`、`rsi_entry_overbought` | RSI ≤ 40 做多；RSI ≥ 60 做空，全部組合依其指定指標使用。 |
| 布林通道 | `bb_period`、`bb_std`、`bb_entry_buffer_bps` | 目前 18 期／1.0 倍；多單收盤≤下軌，空單收盤≥上軌；正 buffer 要求向外突破距離。 |
| PSAR | `psar_step`、`psar_maximum`、`psar_entry_gap_bps` | 多單收盤高於 SAR，空單低於 SAR，依設定距離判定；不再用於出場。 |
| 共用 CCI | `entry_cci_filter_enabled`、`cci_period`、`cci_long_max`、`cci_short_min` | 預設啟用，20期；全部45組多單CCI≤-50、空單CCI≥50，不列入組合，也不決定出場。 |
| 成交量 | `volume_period`、`entry_volume_multiple` | C／D 進場要符合成交量／均量倍數。 |
| D 市場狀態 | `mfi_period`、`mfi_bull`、`mfi_bear`、`regime_volume_multiple`、`regime_up_return_bps`、`regime_down_return_bps`、`flat_return_threshold_bps` | 用前根市況；牛市／熊市／盤整允許依完整多空條件新增，risk 擋 D 雙向新進場；A／B／C 的 risk 空單另須通過新量價濾網。 |
| 共用 EMA | `entry_trend_ema_period` | 預設 0 停用；設 200 後，多單收盤高於 EMA200、空單低於 EMA200。 |
| 舊共用 SAR 方向 | `entry_sar_confirmation` | 預設 `False`；SAR仍供單獨及指定組合進場。明確設True才對所有策略加上SAR方向濾網，供歷史實驗。 |
| 共用方向確認 | `entry_rebound_confirmation` | 預設 `False`；啟用時多單收盤高於前收、空單低於前收。與逆勢專用確認分開。 |
| 逆勢成交量 | `countertrend_volume_multiple` | 預設 2 倍均量，全部 45 組熊市多單／牛市空單額外適用，不能取代原條件。 |
| 逆勢方向確認 | `countertrend_direction_confirmation` | 預設 `True`；熊市多單收盤高於前收、牛市空單低於前收。 |
| risk 空單開關 | `risk_short_filter_enabled` | 預設 `True`；只加嚴 risk 空單。停用只移除此條件，不自動還原其他舊版設定。 |
| risk 空單成交量 | `risk_short_volume_multiple` | 預設 2 倍均量且收盤低於前收；與牛市空單／熊市多單的逆勢濾網分開。 |
| 空單開關 | `shorts_enabled` | 預設 `True`；`False` 只做多，仍保留熊市多單的逆勢確認。 |

`bps` 是基點：10 bps = 0.10%，100 bps = 1%。MACD 的 gap 會先除以價格，因此不同 BTC 價格區間仍能用相同 bps 解讀。

## 唯一出場：各筆固定上下 5%

每筆以自己的**實際成交進場價**為基準：多單下方 5% 停損、上方 5% 停利；空單上方 5% 停損、下方 5% 停利。進場價 100 時，多單停損 95／停利 105，空單停損 105／停利 95。觸發只平掉該筆的 100%，不是平掉整個策略的所有倉位。

| 可調欄位 | 目前預設 | 用途 |
|---|---|---|
| `max_stop_loss_pct` | `0.05` | 各筆固定停損距離，0.05 = 5%。 |
| `take_profit_pct` | `0.05` | 停利距離，0.05 = 5%。 |

已移除 SAR、持倉時間、市場狀態、每小時帳戶虧損、ATR、RSI／布林部分減倉等其他出場，也沒有冷卻期。**回測期末不強制平倉**，未碰到上下 5% 的倉位會保留為未平倉並按最後收盤價估值。`atr_period` 只保留供指標計算，不決定出場或部位大小。

±5% 指的是價位門檻，不是扣除手續費與滑價後的淨報酬；開盤跳空時會按可成交的開盤價處理。同一根 K 棒開盤位於兩個門檻之間、且高低價同時觸及停損與停利時，採保守的停損優先。

目前沒有以切換參數方式恢復舊的其他出場；已刪除的舊命令列選項會被拒絕，而不是暗中生效。

## 期末現金、權益與報酬率

可用現金因為多單或空單保留本金而下降，不等於虧損。報酬率用的是整個帳戶權益：

```text
多單結算價值 = 數量 × 最後收盤價
空單結算價值 = 保留本金 + 數量 × (進場成交價 - 最後收盤價)
期末權益 = 可用現金 + 所有未平多單與空單的結算價值
         = 初始資金 + 已實現損益 + 未實現損益
總報酬率 = (期末權益 / 初始資金 - 1) × 100%
```

已實現損益計入進出場費用與滑價；未平倉估值已反映該方向的進場滑價與已付進場費，但**不預扣尚未發生的出場費或出場滑價**，因此不是即時清算後的淨現金。空單保留本金不是額外收益，也不屬可用現金。未實現損益會影響期末權益及總報酬，但不放入已平倉勝率／Profit Factor。`open_positions_策略.csv` 及 `_oos.csv` 可查方向、個別價位、數量、停損停利、進場市況、逆勢標記與未實現損益。

## 不改原始碼的一次性實驗

命令列選項只會覆寫當次執行，不會改掉 `Config` 中的預設值。例如以每筆 100 美金、做多 RSI 門檻 25、布林 2.5 倍標準差重跑：

```powershell
python btc_exhaustive_backtest.py --csv BTC_USDT_OKX_1h_6y_2026-10-01.csv --trade-notional 100 --rsi-entry-oversold 25 --bb-std 2.5 --output-dir btc_custom_run
```

查詢完整選項：

```powershell
python btc_exhaustive_backtest.py --help
```

空單及逆勢確認也有當次選項：`--shorts`／`--no-shorts`、`--countertrend-volume-multiple 3`、`--countertrend-direction-confirmation`／`--no-countertrend-direction-confirmation`。例如先只比較關閉空單的結果：

```powershell
.\run_backtest.cmd --no-shorts --output-dir outputs\long_only_countertrend_comparison
```

## 驗證調參結果

每次回測輸出的 `run_metadata.json` 保存完整 `config`、引擎版本、歷史與交易邊界、樣本定義、方向、D允許市況、前根市況延遲、逆勢確認、risk空單濾網、共用CCI、基準資料、下單金額及空單本金模型。v6的 `engine_version` 是 `multi_position_long_short_v6_cci_filter`；`position_sizing` 仍記錄模式、可用現金基數、比例及手續費另扣。舊v5比例模式、v4/v3多空、v2只做多結果仍依當時metadata解讀，舊版缺少CCI開關不代表當時有啟用CCI。先核對版本及設定，再比較Full／OOS，不能把不同濾網或下單方式混為同一實驗。

程式也會先檢查常見錯誤，例如 MACD 快線必須小於慢線、RSI／MFI 下界必須低於上界、PSAR 的 step 不可高於 maximum。

## 自動 Excel 報表

每次回測成功完成後，程式會在 `--output-dir` 指定的資料夾自動產生：

```text
backtest_report_YYYYMMDD_HHMMSS_ffffff.xlsx
```

檔名採台北時間並包含微秒，重跑同一個資料夾時會保留之前的 Excel。報表內有「回測總覽」、「結果明細」、「策略定義」、「設定與假設」，包含當次選取策略的 Full／OOS 結果及完整 Config 門檻；Full 現在是後三年，不是六年交易。逐筆已平倉交易、逐小時權益與期末未平倉仍保存在 CSV。

明細同時列出期末現金、已實現／未實現損益、未平數、開倉筆數、最高同時倉位、資金不足跳過，並追加未平多／空數、多／空開倉筆數及空單保留本金。多空分別滿足「新開倉＝已平倉＋未平倉」，勝率只計已平倉，不把未平倉先算成勝負。

總報酬率與年化報酬率使用明確的負號顯示虧損，正值底色為綠色、負值底色為紅色，零值維持中性。顏色依儲存格的實際數值決定，不代表資料是否為公式引用。

預設每次匯出後，也會自動複製一份相同的 `.xlsx` 到 Windows 的 Downloads（下載）資料夾；這是本地副本，不需要手動從瀏覽器下載。副本檔名也會避免覆寫既有檔案。當次匯出路徑、副本路徑與狀態記錄在結果資料夾的 `excel_export.json`，執行結束時也會印出完整路徑。CSV／JSON 預設保留當次最新結果，因此要同時保存各次逐筆 CSV，請每次指定不同的 `--output-dir`。

完整的 45 組自動匯出指令如下，不需要額外執行 Excel 程式：

```powershell
python -u btc_exhaustive_backtest.py --csv BTC_USDT_OKX_1h_6y_2026-10-01.csv --strategy all --output-dir outputs\automatic_backtest
```

只想更換副本目的地時，加上 `--excel-copy-dir`：

```powershell
.\run_backtest.cmd --excel-copy-dir "D:\BacktestReports"
```

若要保留結果資料夾中的 Excel、但不建立下載副本，加上 `--no-excel-copy`。若當次只要 CSV／JSON、完全不匯出 Excel，才加上 `--no-excel`；此時也不會建立副本。這兩個選項都不是預設值。

Excel 匯出會呼叫同一專案中的 `spreadsheet_build/build_backtest_workbook.mjs`，請與主程式一起保留。此電腦會自動使用 Codex 內建的 Node.js 與 `@oai/artifact-tool`，不需要額外安裝。移至其他電腦時，需提供 Node.js 與這個套件；可用 `BACKTEST_NODE` 指定 Node 執行檔、`BACKTEST_NODE_MODULES` 指定套件目錄。程式會在回測前檢查匯出環境。

如果 Excel 匯出失敗，已完成的 CSV／JSON 仍會保留，程式會顯示錯誤，不能把僅有 CSV 的結果當成已完成 Excel 匯出。修復匯出環境後可用 `export_excel_report(output_dir)` 匯出既有結果，不需要重新計算回測；副本問題則依執行訊息及 `excel_export.json` 確認實際保存位置。
