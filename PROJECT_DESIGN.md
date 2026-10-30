# 畢業專題整合設計

> 此文件是保留的舊版 walk-forward 研究設計，不是目前的 45 組回測設定。新版全部只做多、預設進場價上下 5% 停損停利與每次自動 Excel／下載副本，請參考 [`BACKTEST_TUNING.md`](BACKTEST_TUNING.md)，使用 `run_backtest.cmd` 或 `btc_exhaustive_backtest.py`。`btc_research_backtest.py`、`walk_forward_btc_backtest.py` 仍保留作舊研究用途，以下原研究內容不變。

## 研究目的

以 BTC/USDT 一小時 K 線，依序比較單一指標、多指標過濾、價量突破與市場狀態切換，檢驗加入條件後是否改善風險調整後績效。

## 時間與公平性設計

- 使用截至目前最後一根完整小時 K 線的六年資料。
- 前三年只用於評估候選策略；第三年起才用 10,000 美元、每筆 50 美元交易。
- 每根交易 K 線只可使用此前三年已平倉交易的結果，選出候選池中得分最高的策略。
- 當根收盤產生訊號，下一根開盤才成交；逐小時標記市值並於資料末端強制平倉。

## 候選策略池

| 類別 | 策略 | 目的 |
|---|---|---|
| Strategy A | `macd_baseline` | MACD 金叉/死叉的基準對照組 |
| Strategy B | `trend_filter` | MACD 金叉、RSI 50-70、布林中軌過濾，PSAR 出場 |
| Strategy B | `macd_sar`、`macd_bb`、`macd_rsi`、`bb_sar` | 比較不同技術指標組合 |
| Strategy D | `bb_rsi`、`sar_rsi` | 趨勢盤順勢、震盪盤均值回歸 |
| Strategy C | `volume_breakout` | 布林上軌突破、相對成交量與 MFI 過濾真突破 |

## Regime Switching

- `choppy`：布林帶寬低於帶寬 50 期移動平均。
- `bull`：帶寬擴張且 MFI >= 50。
- `bear`：帶寬擴張且 MFI < 50。

目前為 BTC/USDT 現貨研究，Bear 狀態作為不開新多單的過濾；若要實作做空，應改用永續合約資料，並加入 funding、槓桿、保證金與清算。

## 績效與輸出

- 成本：每邊 0.1% 手續費與 2 bps 滑價。
- 績效：最終本金、報酬率、交易數、勝率、最大回撤、盈虧比、Profit Factor。
- 產出：交易紀錄、資金曲線與 JSON 績效摘要。
