教師修訂補算證據包（2026-12-04）

內容：凍結39欄設定；原OHLCV；既有引擎來源快照；只做多45組Full與尾段、完整360候選重選8輪滾動；固定25%與各期事後曝險匹配BTC／現金參考；零成本45組Full與尾段；逐組成交、未平倉、權益；摘要曲線與SHA256。

優先閱讀 reference/experiments_evidence.json、reference/experiments_summary.csv、reference/zero_cost_evidence.json、reference/experiments_method_and_command.txt。

只做多只改 shorts_enabled=False。零成本另只改fee_rate=0與slippage_rate=0。沒有抓取行情、搜尋新參數或改動既有部署。原輸入與CSV輸出前後雜湊一致。

重跑：使用已有numpy與pandas的Python執行（此機實際用Codex附帶Python，精確路徑與版本見evidence）：
python reproduce_controls.py --output-dir replay_output --workers 2
重跑入口只讀本包資料並寫指定輸出，會核對輸入SHA256與各控制結果。Windows需以此腳本入口執行，避免互動環境的多程序限制。原始exact執行腳本記錄了當時的絕對路徑；reproduce_controls.py則以解壓資料夾為基準。

Full=2023-10-01 05:00 UTC至2026-10-01 05:00 UTC（終點不含）；尾段=2025-11-06 09:00 UTC起；rolling=2024-10-01 05:00 UTC起。台灣時間加8小時。
成本為USDT／10,000初始本金平均帳戶。主回測交易數為45帳戶總和，並另列平均；rolling只有一個帳戶。百分比欄直接以百分點表示。
曝險採position_notional=(long_qty+short_qty)*close，逐時合計絕對名目曝險／合計權益之時間平均。原報告以position_value產生的23.47%是部位帳面價值比，並非嚴格總名目曝險。固定初始BTC配置因價格漂移，實際平均曝險另列；calibrated_mean_exposure_btc_cash才是用曝險方程事後校準至同期相同平均名目曝險的診斷，沒有以報酬或風險選比例。25%在本次修訂補算前鎖定，仍非真正未見驗證。
新增被動基準不強平；rolling策略保留每季及最終平倉。原31.409606%B&H含最終平倉另列，未平倉全額rolling參考為31.567461%。
原39欄共用參數曾使用完整歷史選取，所有新增控制仍屬回溯敏感度／診斷。
