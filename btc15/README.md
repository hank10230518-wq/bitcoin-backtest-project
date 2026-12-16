# BTC/USDT 15 分鐘回測與自動模擬

使用 Python 3.12，在 btc15 目錄執行下列指令。行情下載器使用 OKX 公開現貨資料。桌面啟動器套用分級槓桿，每個策略以 1,000 USDT 獨立記帳。

```sh
python -m pip install -r requirements.txt
python download_okx_15m.py
python launch_backtest.py --output-dir results/full
```

台灣時間 2020–2021 年用於指標暖機，2022/01/01 到 2026/12/12 共 173,472 根交易 K 線。原始 CSV 的 SHA-256 記錄在 selection.json。重新下載後可核對資料版本。完整回測會匯出 Excel，並把副本放進 Downloads。

## 搜尋與核對

```sh
python search_shared.py --out results/search
node --max-old-space-size=4096 verify_web.mjs data/BTC_USDT_OKX_15m_2020-01-01_2026-12-12.csv selection.json
```

以 seed.json 作為起點，亂數種子 151216。10,240 組包含原始基準。每組候選的指標、濾網與停損停利套用到全部 33 個策略。要求各策略多空平倉各至少 50 筆，合計至少 5,000 筆，平均勝率至少達原始基準 63.8899395%。在通過的 1,585 組中以平均淨報酬排序。selection.json 保存入選設定，summary.csv 是桌面引擎逐筆重跑的結果。歷史搜尋與評估使用同一期間。

## 模擬網站

```sh
python -m http.server 8176 --bind 127.0.0.1 --directory web
```

瀏覽器開啟 http://127.0.0.1:8176/ 後按「啟動自動模擬」。33 組同步使用獨立帳本。網頁讀取 OKX 公開即時報價與 15 分鐘 K 線，history.json 供載入時顯示歷史走勢。即時指標以近期 1,500 根以上暖機。頁面開啟時自動執行，關閉後於下次開啟補算。帳本保存在瀏覽器的本機儲存空間，可匯出 CSV。僅模擬交易。

進場訊號用前根市況與已收盤的指標，首次符合才按下一根開盤價模擬成交。進場後跳過四根 K 線。每筆使用可用現金的 3% 作保證金，單邊費率 0.10%，滑價 0.02%。每筆以成交價停利 5%、停損 7.5%，跳空先結算，盤中高低點在收盤後判定，同根兩者皆觸及時以停損優先。現貨行情用於模擬槓桿部位，未計資金費率及最小下單量。
