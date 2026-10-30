# 比特幣 45 組交易策略回測

本專題比較 MACD、RSI、布林通道及 SAR 的 45 組進場策略。A 層測試四個單一指標，B 層測試二至四個指標的 AND 組合，C 層加入成交量濾網，D 層再加入市場狀態判斷。CCI 是所有策略共用的進場濾網，不是第五個組合指標。

## 執行方式

1. 確認專案資料夾內有 `BTC_USDT_OKX_1h_6y_2026-10-01.csv`。
2. 在檔案總管雙擊 `run_backtest.cmd`。
3. 保留命令視窗，直到出現 `SUCCESS`。
4. CSV、JSON 與 Excel 會寫入 `outputs/automatic_backtest`，Excel 另存一份到 `C:\Users\USER\Downloads`。

也可以在 PowerShell 執行：

```powershell
.\run_backtest.cmd
```

只輸出 CSV 與 JSON：

```powershell
.\run_backtest.cmd --no-excel
```

## 目前主程式設定

- 初始資金：每個策略及樣本各自 USD 10,000。
- 下單金額：每次以進場前可用現金的 3% 計算，進場手續費另扣。
- 多空：皆啟用；熊市多單與牛市空單要求 2 倍量及價格方向確認。
- 指標：MACD 12 24 8、RSI 13 且多單不高於 40 空單不低於 55、布林通道 20 期 1.2 倍標準差、SAR 0.02 及 0.20、CCI 20 期且多單不高於 -60 空單不低於 60。
- C 與 D 成交量門檻：20 期均量的 1.5 倍。
- 出場：每一筆獨立使用固定 -5% 停損及 +5% 停利；沒有指標、時間或市況出場。
- 成本：單邊手續費 0.1%，單邊滑價 0.02%。
- 資料：六年 BTC/USDT 一小時 OHLCV。前三年只計算指標，後三年交易。

## 主要輸出

- `summary.csv`：45 組 Full 與 OOS 的績效摘要。
- `trades_*.csv`：逐筆已平倉交易。
- `open_positions_*.csv`：期末未平倉部位。
- `equity_*.csv`：逐小時資金曲線與曝險。
- `direction_diagnostics.csv`：多空方向的損益及占用資金診斷。
- `run_metadata.json`：資料雜湊、完整設定及執行假設。
- `backtest_report_*.xlsx`：自動彙整的 Excel 報告。

## 其他版本

- `btc_research_backtest.py`：早期四類長多研究版，包含 ATR 風險部位、部分停利及成交量加碼。
- `walk_forward_btc_backtest.py`：以過去三年結果逐時選擇策略的長多滾動驗證版。

三份程式的規則與資料切分不同，績效不可直接視為同條件比較。正式 45 組結果應以 `btc_exhaustive_backtest.py` 及其 `run_metadata.json` 為準。
