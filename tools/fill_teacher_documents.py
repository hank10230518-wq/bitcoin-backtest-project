from __future__ import annotations

import json
import shutil
from copy import deepcopy
from pathlib import Path

import pandas as pd
from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


ROOT = Path(__file__).resolve().parents[1]
TASK = ROOT / "docx_task_2026-10-27"
OUTPUT = ROOT / "deliverables"
MAPPING_SOURCE = Path(r"C:\Users\USER\OneDrive\文件\比特幣交易策略程式與資料對照表.docx")
DIAGNOSTIC_SOURCE = Path(r"C:\Users\USER\OneDrive\文件\比特幣交易策略報酬率接近零的診斷與改善指引.docx")
MAPPING_OUTPUT = OUTPUT / "比特幣交易策略程式與資料對照表_程式核對版_2026-10-27.docx"
DIAGNOSTIC_OUTPUT = OUTPUT / "比特幣交易策略診斷與改善指引_程式核對版_2026-10-27.docx"

NAVY = "1F4168"
PALE = "F1F5F8"
BORDER = "D9D9D9"
BODY_FONT = "DFKai-SB"
LATIN_FONT = "Times New Roman"


def set_run_font(run, size: float = 9.0, *, bold: bool = False, color: str = "000000") -> None:
    run.font.name = LATIN_FONT
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), BODY_FONT)
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = RGBColor.from_string(color)


def clear_paragraph(paragraph) -> None:
    for child in list(paragraph._p):
        if child.tag != qn("w:pPr"):
            paragraph._p.remove(child)


def set_paragraph_text(paragraph, text: str, *, size: float = 10.0, bold: bool = False) -> None:
    """Replace a template paragraph while preserving its paragraph-level style and layout."""
    clear_paragraph(paragraph)
    run = paragraph.add_run(text)
    set_run_font(run, size, bold=bold)


def set_cell_text(cell, text: str, *, size: float = 8.5, bold: bool = False,
                  color: str = "000000", align=WD_ALIGN_PARAGRAPH.LEFT) -> None:
    paragraphs = cell.paragraphs
    first = paragraphs[0]
    clear_paragraph(first)
    for extra in paragraphs[1:]:
        extra._element.getparent().remove(extra._element)
    first.alignment = align
    first.paragraph_format.space_before = Pt(0)
    first.paragraph_format.space_after = Pt(0)
    first.paragraph_format.line_spacing = 1.05
    run = first.add_run(str(text))
    set_run_font(run, size, bold=bold, color=color)
    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER


def set_cell_fill(cell, color: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), color)


def set_cell_margins(cell, top=70, start=85, bottom=70, end=85) -> None:
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for name, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{name}"))
        if node is None:
            node = OxmlElement(f"w:{name}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def set_cell_borders(cell, color=BORDER, size="6") -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    borders = tc_pr.first_child_found_in("w:tcBorders")
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        node = borders.find(qn(f"w:{edge}"))
        if node is None:
            node = OxmlElement(f"w:{edge}")
            borders.append(node)
        node.set(qn("w:val"), "single")
        node.set(qn("w:sz"), size)
        node.set(qn("w:color"), color)


def set_repeat_header(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    existing = tr_pr.find(qn("w:tblHeader"))
    if existing is None:
        node = OxmlElement("w:tblHeader")
        node.set(qn("w:val"), "true")
        tr_pr.append(node)


def remove_fixed_heights(table) -> None:
    for row in table.rows:
        tr_pr = row._tr.get_or_add_trPr()
        for height in list(tr_pr.findall(qn("w:trHeight"))):
            tr_pr.remove(height)


def style_existing_table(table, body_size: float = 8.5) -> None:
    remove_fixed_heights(table)
    set_repeat_header(table.rows[0])
    for r, row in enumerate(table.rows):
        for cell in row.cells:
            set_cell_margins(cell)
            set_cell_borders(cell)
            if r == 0:
                set_cell_fill(cell, NAVY)
                for p in cell.paragraphs:
                    for run in p.runs:
                        set_run_font(run, max(body_size, 9.0), bold=True, color="FFFFFF")
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            else:
                set_cell_fill(cell, PALE if r % 2 == 0 else "FFFFFF")
                for p in cell.paragraphs:
                    p.paragraph_format.space_after = Pt(0)
                    p.paragraph_format.line_spacing = 1.05
                    for run in p.runs:
                        set_run_font(run, body_size)


def set_table_widths(table, widths: list[float]) -> None:
    table.autofit = False
    for row in table.rows:
        for cell, width in zip(row.cells, widths):
            cell.width = Inches(width)
            tc_pr = cell._tc.get_or_add_tcPr()
            tc_w = tc_pr.find(qn("w:tcW"))
            if tc_w is None:
                tc_w = OxmlElement("w:tcW")
                tc_pr.append(tc_w)
            tc_w.set(qn("w:w"), str(int(width * 1440)))
            tc_w.set(qn("w:type"), "dxa")


def add_styled_table(doc, headers: list[str], rows: list[list[str]], widths: list[float], font_size=8.0):
    table = doc.add_table(rows=1, cols=len(headers))
    table.autofit = False
    for i, header in enumerate(headers):
        set_cell_text(table.rows[0].cells[i], header, size=max(font_size, 8.5), bold=True,
                      color="FFFFFF", align=WD_ALIGN_PARAGRAPH.CENTER)
        set_cell_fill(table.rows[0].cells[i], NAVY)
    set_repeat_header(table.rows[0])
    for r, values in enumerate(rows, 1):
        row = table.add_row()
        for c, value in enumerate(values):
            align = WD_ALIGN_PARAGRAPH.LEFT if c == 0 else WD_ALIGN_PARAGRAPH.RIGHT
            set_cell_text(row.cells[c], value, size=font_size, align=align)
            set_cell_fill(row.cells[c], PALE if r % 2 == 0 else "FFFFFF")
    set_table_widths(table, widths)
    for row in table.rows:
        for cell in row.cells:
            set_cell_margins(cell, 55, 65, 55, 65)
            set_cell_borders(cell)
    remove_fixed_heights(table)
    return table


def set_heading_page_rules(doc) -> None:
    for p in doc.paragraphs:
        if p.style and p.style.name in {"Title", "Heading 1", "Heading 2"}:
            p.paragraph_format.keep_with_next = True
            for run in p.runs:
                run.font.color.rgb = RGBColor(0, 0, 0)


def fill_program_table(table, content: list[tuple[str, str]]) -> None:
    for row_index, (answer, evidence) in enumerate(content, 1):
        set_cell_text(table.rows[row_index].cells[2], answer, size=8.0)
        set_cell_text(table.rows[row_index].cells[3], evidence, size=7.6)
    style_existing_table(table, 8.0)


def mapping_document() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    shutil.copy2(MAPPING_SOURCE, MAPPING_OUTPUT)
    doc = Document(MAPPING_OUTPUT)
    doc.core_properties.title = "比特幣交易策略程式與資料對照表"

    # Replace generic teacher wording with the state of the current project. The
    # research and walk-forward programs remain documented as historical
    # comparison programs; only btc_exhaustive_backtest.py is the current main
    # backtest and its 3% sizing rule must not be confused with old fixed amounts.
    mapping_text_updates = {
        2: ("本表已依三份程式、資料與輸出逐項核對。專題目前的主回測程式為 "
            "btc_exhaustive_backtest.py；btc_research_backtest.py 與 "
            "walk_forward_btc_backtest.py 僅作歷史方法及穩健性比較，不代表目前主程式設定。"),
        3: ("核對原則：所有數值均以實際程式預設值、run_metadata.json、CSV 與回測輸出為準。"
            "目前主程式每次下單使用進場當下可用現金的 3%，並於每次開倉前重新計算。"),
        7: ("三份程式均保留獨立對照表；報告主結果以 btc_exhaustive_backtest.py 的 45 組策略為準，"
            "其餘兩份不得與主結果直接合併。"),
        10: ("三份程式的指標參數、方向、部位與出場規則並不相同；第五部分已逐項列出，"
             "避免把舊版固定金額或只做多設定誤認為目前主程式設定。"),
    }
    for index, text in mapping_text_updates.items():
        set_paragraph_text(doc.paragraphs[index], text, size=10.0, bold=(index == 3))

    basic = doc.tables[0]
    basics = {
        1: "未提供 請學生補填",
        2: "未提供 請學生補填",
        3: "2026年10月27日",
        4: "btc_exhaustive_backtest.py 45策略版",
        5: str(ROOT),
    }
    for row, value in basics.items():
        set_cell_text(basic.rows[row].cells[1], value, size=9.0)
    style_existing_table(basic, 9.0)

    research = [
        ("早期研究版。比較 A 至 D 四類長多策略，含風險部位、部分停利及成交量加碼；不作為目前主結果。", "STRATEGIES 第51行；signal_for_bar 第366行；run_backtest 第565行"),
        ("BTC_USDT_OKX_1h_6y_2026-10-01.csv。可用 ccxt 從 OKX 下載 BTC/USDT。", "download_okx_ohlcv 第136行；run_metadata.json data_file"),
        ("BTC/USDT 現貨概念、1小時 K 線、UTC；只做多。", "main 第753行；run_metadata.json important_assumptions"),
        ("2020-10-01 05:00 至 2026-10-01 04:00 UTC，共 52,584 筆；清理後仍為 52,584。Full 實際自 2020-10-31 05:00 起，OOS 自 2024-12-12 21:00 起。", "btc_research_outputs_2026-10-01/run_metadata.json；equity_A_macd.csv"),
        ("timestamp 為 UTC 開盤時間；open、high、low、close 為 USDT/BTC；volume 為交易所回傳的 BTC 成交量。", "load_ohlcv 第203行；CSV 標題列"),
        ("欄名正規化、數值轉換、刪除缺值及重複時間、排序，並檢查正價格、非負量及 OHLC。實際檔案為 0 缺值、0 重複、0 缺口、0 錯誤 OHLC。", "load_ohlcv 第203至228行；本次 data audit"),
        ("MACD 12/26/9、RSI 14、布林 20期 2倍標準差、PSAR 0.02/0.20、MFI 14、ATR 14、成交量均線 20。", "BacktestConfig 第56至99行；add_indicators 第283行"),
        ("收盤產生訊號、次根開盤成交。A 為 MACD 黃金交叉；B 為 MACD 黃金交叉且四項多頭票數至少2；C 再要求突破布林上軌且量比至少1.5；D 牛市用 C，盤整用收盤不高於下軌且 RSI 不高於30。", "bullish_votes 第352行；entry_for_multifactor 第361行；signal_for_bar 第366至423行"),
        ("最長持有120小時；MACD、PSAR或市況可退出；D 遇 risk 退出。固定 +2% 與 RSI 80 且觸及上軌各平一半；2倍量停滯可收緊停損。", "signal_for_bar 第366至405行；run_backtest 第565行"),
        ("訊號於完成 K 線收盤確認，次根開盤加滑價成交。單邊手續費0.1%，單邊滑價0.02%。", "buy_fill/sell_fill 第426至431行；BacktestConfig 第60至61行"),
        ("每筆風險1%，以 ATR 停損距離決定部位；基本曝險上限1倍、總曝險上限3倍、最小25美元。C/D 可用成交量加碼至2倍，並依波動縮放。", "BacktestConfig 第82至105行；open_position 第493行；add_volume_bonus 第539行"),
        ("輸出 summary.csv、各策略 trades 與 equity CSV、run_metadata.json。已有風險部位版與固定10美元歷史輸出。", "main 第753至825行；btc_research_outputs_2026-10-01"),
        ("用於報告的舊版方法比較及說明為何固定小額會使帳戶報酬接近零；不與目前45組主結果直接合併。", "btc_research_outputs_fixed_10usd_2026-10-01/run_metadata.json"),
        ("和主程式不同：只做多、交易六年、可部分停利與加碼、使用 ATR/時間/指標退出。OOS 是同一歷史資料末30%，不是未見資料。", "run_metadata.json important_assumptions；本表第五部分"),
    ]
    exhaustive = [
        ("目前主回測。以相同資料、成本及資金規則比較45個 A/B/C/D 進場組合，Full 與 OOS 各自獨立。", "build_strategy_specs 第195行；main 第1336行"),
        ("BTC_USDT_OKX_1h_6y_2026-10-01.csv；原始來源 OKX，可由 ccxt 下載。", "run_metadata.json data_file/data_sha256；load_ohlcv"),
        ("BTC/USDT 1小時 OHLCV、UTC。回測模型允許多單及空單；空單為全額名義本金擔保的研究模型。", "Config 第84至160行；run_metadata.json position_direction"),
        ("原始及清理後皆 52,584 筆，2020-10-01 05:00 至 2026-10-01 04:00 UTC。前三年只計算指標；2023-10-01 05:00 至 2026-10-01 05:00 為26,304根交易 K 線。OOS 自2025-11-06 09:00。", "resolve_trade_window 第1073行；teacher_evidence.json"),
        ("timestamp 為 UTC 開盤時間；open、high、low、close 為 USDT/BTC；volume 為交易所回傳的 BTC 成交量。", "BTC_USDT_OKX_1h_6y_2026-10-01.csv"),
        ("欄位正規化、刪除缺值與重複時間、排序、檢查正價格與 OHLC；本次檔案 0 缺值、0 重複、0 一小時缺口、0 錯誤 OHLC、0 負量。", "load_ohlcv；teacher_evidence.json data_audit"),
        ("MACD 12/24/8、RSI 13（多≤40、空≥55）、布林20期1.2倍、PSAR 0.02/0.20、CCI20（多≤-60、空≥60）、MFI14、ATR14、量均20。ATR目前只計算，不參與交易。", "Config 第107至160行；prepare_data 第244行"),
        ("A 為4個單指標；B 為2至4指標 AND 組合；C 為A/B加1.5倍量；D 再排除 risk 狀態。CCI 是45組共用濾網。熊市多單與牛市空單另需2倍量及價格方向確認。每根符合條件的 K 線都可建立獨立新倉，次根開盤成交。", "build_strategy_specs 第195行；apply_entry_filters 第297行；build_entry_arrays 第602行"),
        ("每筆只有固定 -5% 停損與 +5% 停利；同根同時觸及時先算停損。期末未平倉採收盤價評價，不強制平倉。", "bracket_exit 第572行；run_backtest 第651行；run_metadata.json exit_policy"),
        ("完成 K 線收盤產生訊號，次根開盤加滑價成交。單邊手續費0.1%，單邊滑價0.02%。", "buy_fill/sell_fill 第453至458行；Config 第94至100行"),
        ("每個策略及樣本各自10,000美元；每次按進場前可用現金的3%下單，進場費另扣。可同時持有同組合多筆及相反方向部位，無槓桿放大。", "Config 第94至103行；open_position 第477行；run_backtest 第651行"),
        ("輸出45組 Full/OOS summary、交易明細、未平倉、逐時資金曲線、多空診斷、策略目錄、完整 metadata，並自動匯出 Excel 及 Downloads 副本。", "main 第1336行；run_backtest.cmd；outputs/automatic_backtest"),
        ("作為專題主結果：45組績效比較、進出場診斷、量門檻敏感度、Full/OOS與 Buy and Hold 對照。", "outputs/teacher_evidence_2026-10-27/current；已填診斷文件"),
        ("模型未含資金費率、借幣利息、爆倉、深度與部分成交；OOS 已被反覆檢視，不能稱為真正未見資料。正式交易前仍需撮合與風控驗證。", "run_metadata.json notes；BACKTEST_TUNING.md"),
    ]
    walk = [
        ("長多滾動驗證版。每根 K 線以過去三年已完成交易評分九個候選策略，選擇當下有訊號且分數最高者。", "STRATEGIES 第47行；choose_strategy 第313行；walk_forward 第320行"),
        ("BTC_USDT_OKX_1h_6y.csv；若快取不足會用 ccxt 從 OKX 下載。", "Config 第28至43行；load_ohlcv 第68行"),
        ("BTC/USDT 現貨概念、1小時、UTC、只做多。", "Config 第28行；檔首說明"),
        ("快取資料 52,584 筆，2020-08-17 05:00 至 2026-08-17 04:00 UTC；前3年訓練，後3年逐時交易。", "BTC_USDT_OKX_1h_6y.csv；walk_forward 第320至323行"),
        ("timestamp、open、high、low、close、volume；時間為 UTC，價格為 USDT/BTC，volume 為交易所回傳量。", "load_ohlcv 第68至125行"),
        ("下載時去重、排序並檢查筆數至少達預期98%。本次快取0缺值、0重複、0缺口；但程式讀快取時沒有完整 OHLC 合法性檢查。", "load_ohlcv 第68至125行；本次快取 audit"),
        ("MACD12/26/9、RSI14、布林20期2倍、PSAR0.02/0.20、MFI14、量均12、量突破1.5倍、高量2倍。未使用 ATR。", "Config 第28至43行；add_indicators 第172至208行"),
        ("九個候選策略各有明確條件。訊號於收盤產生、次根開盤執行；逐時只在有進場訊號且過去3年有效交易至少12筆的策略中，選 score 最高者。", "signal 第213至247行；choose_strategy 第313行；walk_forward 第320行"),
        ("持倉中使用各候選策略的 MACD、PSAR、布林、RSI 或高量耗竭退出；無固定百分比停損停利；期末以最後收盤強制結算。", "signal 第213至234行；walk_forward 第362至378行"),
        ("收盤訊號、次根開盤；損益公式對進出各扣0.1%手續費與0.02%滑價。", "pnl_long 第251行；Config 第35至36行"),
        ("每筆固定50美元，一次只持有一個長多部位；沒有槓桿、加碼或減碼。", "Config 第33至34行；simulate_strategy 第257行；walk_forward 第320行"),
        ("輸出 walk_forward_trades.csv 與 walk_forward_result.json。現有結果132筆、總報酬0.0058%；未輸出逐時 equity CSV 或完整設定快照。", "main 第400行；walk_forward_result.json；walk_forward_trades.csv"),
        ("用於報告的滾動選擇方法與穩健性附錄，不作為45組固定策略的同條件績效。", "walk_forward_result.json；本表第五部分"),
        ("使用另一份截止2026-08-17的資料，固定50美元、只做多、沒有固定停損停利，且輸出證據不完整；需先統一資料與執行規則才能公平比較。", "Config 第28至43行；BTC_USDT_OKX_1h_6y.csv"),
    ]
    fill_program_table(doc.tables[1], research)
    fill_program_table(doc.tables[2], exhaustive)
    fill_program_table(doc.tables[3], walk)

    compare = doc.tables[4]
    comparison_rows = [
        ("早期四類長多規則與風險部位研究", "主程式 比較45組固定進場策略", "逐時選擇九個候選策略的滾動驗證"),
        ("OKX BTC/USDT；2026-10-01資料檔", "OKX BTC/USDT；2026-10-01資料檔", "OKX BTC/USDT；2026-08-17快取檔"),
        ("1小時；六年多數期間均交易", "1小時；前三年算指標 後三年交易", "1小時；前三年訓練 後三年走勢驗證"),
        ("12 26 9", "12 24 8", "12 26 9"),
        ("14；多頭票數條件50到70；盤整反轉≤30", "13；多≤40 空≥55", "14；依策略用35、40、50到70、70"),
        ("20期 2.0倍", "20期 1.2倍", "20期 2.0倍"),
        ("step 0.02 maximum 0.20", "step 0.02 maximum 0.20", "step 0.02 maximum 0.20"),
        ("MFI14；>55牛 45到55盤整 其餘risk", "MFI14；>55牛 <45熊 45到55盤整 其餘risk", "MFI14；布林寬度低於50期均值為盤整 其餘按MFI50分牛熊"),
        ("量均20；突破1.5倍 衝擊2倍", "量均20；C/D 1.5倍 逆勢與risk空單2倍", "量均12；突破1.5倍 高量2倍"),
        ("A MACD交叉；B至少2票；C加量突破；D按牛市或盤整", "A單指標；B AND組合；C加量；D加市況；共用CCI；每根合格可開新倉", "九候選策略；過去3年分數最高且當根有訊號者"),
        ("指標 市況 時間與成交量管理退出", "只用每筆固定±5%", "各候選策略的指標退出；期末強制結算"),
        ("停損為2ATR與5%中較近者；+2%部分停利", "停損-5% 停利+5% 全部平倉", "無固定停損停利"),
        ("兩種部分停利；C/D可成交量加碼", "無部分停利；同組合可同時多筆", "無部分停利或加碼"),
        ("風險1%與ATR部位；1倍基本 最高3倍", "每次可用現金3%；每組獨立1萬；無槓桿放大", "固定50美元；一次一倉；無槓桿"),
        ("單邊0.1%與2bps", "單邊0.1%與2bps", "每一完整交易兩邊各0.1%與2bps"),
        ("否", "是 多空對稱另有逆勢加嚴", "否"),
        ("末30% OOS；同一歷史資料", "後三年末30% OOS；同一歷史資料", "是 每根用前3年已完成交易選策略"),
        ("summary 交易 資金曲線 metadata", "45組summary 交易 未平倉 資金曲線 診斷 metadata Excel", "walk_forward_result.json 與 trades.csv"),
    ]
    for r, values in enumerate(comparison_rows, 1):
        for c, value in enumerate(values, 1):
            set_cell_text(compare.rows[r].cells[c], value, size=7.7)
    style_existing_table(compare, 7.7)

    checklist = {
        29: "完成 三份程式對照表均已填寫。",
        30: "完成 策略設定比較表已填寫並標示不一致。",
        31: "完成 三份程式原檔均在專案資料夾。",
        32: "完成 原始 OHLCV CSV 與 OKX ccxt 下載方式均可提供。",
        33: "完成 主程式已有 summary 交易明細 資金曲線 設定檔與 Excel。",
        34: "完成 requirements.txt 與 README.md 均在專案資料夾。",
    }
    for index, text in checklist.items():
        p = doc.paragraphs[index]
        clear_paragraph(p)
        run = p.add_run(text)
        set_run_font(run, 10.0)
    for p in doc.paragraphs:
        if p.text.startswith("程式對照表") or p.text.startswith("五 三個版本") or p.text.startswith("六 檢查"):
            p.paragraph_format.page_break_before = True
    set_heading_page_rules(doc)
    doc.save(MAPPING_OUTPUT)


def diagnostic_document() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    shutil.copy2(DIAGNOSTIC_SOURCE, DIAGNOSTIC_OUTPUT)
    doc = Document(DIAGNOSTIC_OUTPUT)
    doc.core_properties.title = "比特幣交易策略報酬率接近零的診斷與改善指引"

    # Synchronize the teacher's original explanatory prose with the current
    # executable configuration. This removes obsolete references to fixed
    # USD 100 / USD 50 orders and makes clear that ATR is not an active exit.
    diagnostic_text_updates = {
        2: ("目前回測結果的總報酬率偏低，不代表完全沒有交易。本次診斷以目前主程式的 45 組策略為準："
            "每組獨立使用 10,000 美元、每次按進場當下可用現金的 3% 下單，並納入手續費、滑價、"
            "多空交易及期末未平倉評價。診斷應分開檢查曝險、成本前毛利、交易成本與市況差異。"),
        5: ("目前每個策略與 Full／OOS 樣本各自從 10,000 美元開始；每次新倉以當下可用現金的 3% "
            "計算名義金額，進場手續費另扣。"
            "既有倉位保留的本金、未實現損益及空單賣出所得都不算可用現金，因此連續開倉時後續訂單金額會隨剩餘現金重新計算。"
            "本次 Full 全部進場加權平均約 215.16 美元，而每策略平均下單金額的中位數約 290.22 美元。"),
        7: ("本次主結果固定使用「進場前可用現金 3%」的部位規則，全程不因回測結果改變。"
            "這是現金配置比例，不是每筆只承擔 3% 風險，也不是帳戶總權益的 3%；每筆名義本金與進場費會占用現金，"
            "平倉後才釋放。若未來比較其他部位方式，必須另開實驗並保留相同資料、成本與進出場規則。"),
        12: ("以下內容依目前程式核對。45 組策略共用相同資料、成本、3% 部位與固定正負 5% 出場；"
             "A 至 D 只改變進場組合與濾網。任何後續修改都應一次只改一個主要設定，並保留修改前後結果。"),
        13: "1 核對四類進場策略與共用濾網",
        14: ("目前四個核心進場指標為 MACD、RSI、布林通道及 SAR。A 類分別測試四個單指標；"
             "B 類測試四項指標取 2、取 3、取 4 的所有 AND 組合；因此單指標與多指標條件不會被混成同一個策略。"),
        15: ("C 類在 A／B 的原指標條件上，再要求成交量至少為 20 期均量的 1.5 倍。"
             "D 類沿用成交量條件並依前一根已完成 K 線的 MFI 市況分類，risk 狀態不允許 D 類新增部位。"),
        16: ("全部 45 組都使用 CCI 20 期作共用進場濾網：多單 CCI 不高於 -60，空單 CCI 不低於 60。"
             "SAR 只作為 A 類單指標及 B／C／D 組合成員，不是所有策略的共用濾網。"),
        17: ("熊市做多與牛市做空屬逆勢交易，除原策略條件外，還要成交量至少為均量 2 倍並確認價格方向；"
             "risk 背景空單另有 2 倍量與收盤走弱確認。每根符合條件的 K 線都可於下一根開盤建立獨立新倉。"),
        18: "2 核對成交量門檻與交易機會",
        19: ("目前 C／D 一般成交量門檻為均量 1.5 倍；逆勢交易及 risk 背景空單的加嚴門檻為 2 倍。"
             "下表另外比較 1.0、1.5 與 2.0 倍時的交易筆數、平均持有時間、成本前毛利、成本與淨利，"
             "用來判斷門檻敏感度，不把已觀察資料中表現較好的門檻直接視為最佳參數。"),
        21: "3 核對目前唯一出場規則",
        22: ("目前每一筆多單與空單都只使用固定正負 5% 出場。多單在進場價下方 5% 停損、上方 5% 停利；"
             "空單方向相反。任一門檻觸發即平掉該筆全部部位；同一根 K 線同時碰到停損與停利時採保守的停損優先。"),
        23: ("ATR 14 仍在資料中計算，但不參與停損、停利、部位或其他交易判斷；"
             "目前也沒有時間出場、指標出場、移動停損或部分停利。"),
        24: ("回測期末不強制平倉；未平倉依最後收盤價評價並納入期末權益。"
             "正負 5% 是價格門檻，不是扣除手續費與滑價後保證得到的淨報酬。"),
        25: ("若未來要比較 ATR 或其他出場，應另存為新實驗，並保持交易成本、3% 部位、資料切分與進場條件不變；"
             "本文件的 45 組主結果仍以固定正負 5% 出場為準。"),
    }
    for index, text in diagnostic_text_updates.items():
        set_paragraph_text(doc.paragraphs[index], text, size=10.0, bold=(index in {13, 18, 21}))
    # The template's inherited automatic list numbering can place a bullet at
    # the end of the preceding wrapped line after longer replacements. Use
    # deterministic manual bullets for these six explanatory items.
    for index in (15, 16, 17, 23, 24, 25):
        paragraph = doc.paragraphs[index]
        text = paragraph.text
        paragraph.style = doc.styles["Normal"]
        set_paragraph_text(paragraph, f"• {text}", size=10.0)
        paragraph.paragraph_format.left_indent = Inches(0.28)
        paragraph.paragraph_format.first_line_indent = Inches(-0.18)
        paragraph.paragraph_format.space_after = Pt(3)
    evidence = json.loads((TASK / "teacher_evidence.json").read_text(encoding="utf-8"))
    detail = pd.read_csv(TASK / "strategy_diagnostics.csv")
    full = detail[detail["sample"] == "full"].copy()
    oos = detail[detail["sample"] == "oos"].set_index("strategy")
    overview = evidence["current_overview"]

    total_gross = float(full["gross_pnl_before_fee_slippage"].sum())
    total_fees = float(full["fees"].sum())
    total_slip = float(full["slippage"].sum())
    total_net = float(full["net_pnl"].sum())
    total_closed = int((full["take_profit_exits"] + full["stop_loss_exits"] + full["other_exits"]).sum())
    avg_trade = float(full["realized_net_pnl"].sum() / total_closed)

    table0 = doc.tables[0]
    table0.add_column(Inches(2.0))
    set_cell_text(table0.rows[0].cells[3], "本次診斷結果", size=8.5, bold=True, color="FFFFFF", align=WD_ALIGN_PARAGRAPH.CENTER)
    answers0 = [
        "每個策略與樣本各自 USD 10,000。",
        f"全部 {int(overview['total_entries_all_independent_accounts']):,} 筆進場加權平均 USD {overview['all_entries_average_order_usd']:.2f}；每策略平均值中位數 USD {overview['median_average_order_usd']:.2f}。",
        f"每策略平均曝險中位數 {overview['median_average_exposure_pct']:.2f}%。",
        f"每策略 Time in Market 中位數 {overview['median_time_in_market_pct']:.2f}%。",
        f"Full 共 {total_closed:,} 筆已平倉，單筆平均淨損益 USD {avg_trade:.2f}，平均為進場名義額 -0.305%。",
        f"45個獨立帳戶合計：成本前毛利 USD {total_gross:,.2f}；手續費 {total_fees:,.2f}；滑價 {total_slip:,.2f}；期末淨損益 {total_net:,.2f}。這些合計不是單一投資組合。",
    ]
    for i, value in enumerate(answers0, 1):
        set_cell_text(table0.rows[i].cells[3], value, size=7.8)
    set_table_widths(table0, [1.05, 2.25, 1.75, 2.05])
    style_existing_table(table0, 7.8)

    table1 = doc.tables[1]
    table1.add_column(Inches(1.7))
    set_cell_text(table1.rows[0].cells[4], "本次判定", size=8.5, bold=True, color="FFFFFF", align=WD_ALIGN_PARAGRAPH.CENTER)
    answers1 = [
        "不是全面無交易。Full 每組進場最少8筆、中位88筆、最多4,458筆；OOS 最少3筆、中位28筆。高階組合仍有樣本太少問題。",
        f"是主要問題之一。45組成本前毛利中位數為 USD {overview['median_gross_before_costs']:.2f}，只有12組毛利為正，顯示進出場未形成普遍優勢。",
        "有6組成本前毛利為正，但扣除費用與滑價後不再為正，成本確實吃掉部分微弱優勢；然而零成本中位數仍為負，成本不是唯一原因。",
        f"差異明顯。Full 只有 {overview['profitable_strategies']} 組正報酬；OOS 45組全為負，中位報酬 {overview['median_oos_return_pct']:.2f}%。",
    ]
    for i, value in enumerate(answers1, 1):
        set_cell_text(table1.rows[i].cells[4], value, size=7.5)
    set_table_widths(table1, [1.15, 1.4, 1.35, 1.35, 1.8])
    style_existing_table(table1, 7.5)

    volume = evidence["volume_threshold_comparison"]
    table2 = doc.tables[2]
    for i, item in enumerate(volume, 1):
        values = [
            f"{item['threshold']:.1f} 倍",
            f"{item['total_entries']:,}\n中位 {item['median_entries_per_strategy']:.1f}/組",
            f"{item['weighted_average_holding_hours']:.2f} 小時",
            f"USD {item['sum_gross_before_costs']:,.2f}",
            f"USD {item['sum_total_cost']:,.2f}",
            f"USD {item['sum_net_pnl']:,.2f}",
            f"OOS中位 {item['median_oos_return_pct']:.2f}%",
        ]
        for c, value in enumerate(values):
            set_cell_text(table2.rows[i].cells[c], value, size=7.2,
                          align=WD_ALIGN_PARAGRAPH.LEFT if c == 0 else WD_ALIGN_PARAGRAPH.CENTER)
    set_table_widths(table2, [0.8, 0.95, 1.05, 1.0, 1.0, 1.0, 1.25])
    style_existing_table(table2, 7.2)
    for p in doc.paragraphs:
        if p.text.startswith("若要求成交量必須達均量兩倍"):
            p.add_run(" 本表交易筆數、毛利、成本及淨利為30個C與D策略的獨立帳戶合計；樣本外結果為30組報酬中位數。")
            for run in p.runs:
                set_run_font(run, 10.0)

    comp = evidence["comparison"]
    table3 = doc.tables[3]
    actual = comp["strategy_median_actual"]
    buy = comp["buy_and_hold"]
    zero = comp["strategy_median_zero_cost"]
    values_by_metric = [
        (actual["total_return_pct"], buy["total_return_pct"], zero["total_return_pct"], "%"),
        (actual["annualized_return_pct"], buy["annualized_return_pct"], zero["annualized_return_pct"], "%"),
        (actual["max_drawdown_pct"], buy["max_drawdown_pct"], zero["max_drawdown_pct"], "%"),
        (actual["sharpe"], buy["sharpe"], zero["sharpe"], ""),
        (actual["trading_cost"], buy["entry_fee"] + buy["entry_slippage"], zero["trading_cost"], "USD"),
        (actual["time_in_market_pct"], buy["time_in_market_pct"], zero["time_in_market_pct"], "%"),
    ]
    for r, (a, b, z, unit) in enumerate(values_by_metric, 1):
        for c, value in enumerate((a, b, z), 1):
            formatted = f"{value:.2f}%" if unit == "%" else f"USD {value:.2f}" if unit == "USD" else f"{value:.3f}"
            set_cell_text(table3.rows[r].cells[c], formatted, size=8.3, align=WD_ALIGN_PARAGRAPH.CENTER)
    set_cell_text(table3.rows[0].cells[1], "45策略中位數\n實際成本", size=8.5, bold=True, color="FFFFFF", align=WD_ALIGN_PARAGRAPH.CENTER)
    set_cell_text(table3.rows[0].cells[2], "Buy and Hold\n同期持有", size=8.5, bold=True, color="FFFFFF", align=WD_ALIGN_PARAGRAPH.CENTER)
    set_cell_text(table3.rows[0].cells[3], "45策略中位數\n零成本", size=8.5, bold=True, color="FFFFFF", align=WD_ALIGN_PARAGRAPH.CENTER)
    style_existing_table(table3, 8.3)

    table4 = doc.tables[4]
    table4.add_column(Inches(1.75))
    set_cell_text(table4.rows[0].cells[3], "完成狀態與證據", size=8.5, bold=True, color="FFFFFF", align=WD_ALIGN_PARAGRAPH.CENTER)
    statuses = [
        "完成。本文件第一部分及策略附錄；來源為 equity、open_positions 與 summary。",
        "完成。本文件第一部分、成交量表及附錄二；費用與滑價分開列示。",
        "完成。附錄一列45組訊號、成交、停損、停利及期末未平倉。",
        "完成。同期 2023-10-01 至 2026-10-01，以相同 USD 10,000 基礎比較。",
    ]
    for i, value in enumerate(statuses, 1):
        set_cell_text(table4.rows[i].cells[3], value, size=7.7)
    set_table_widths(table4, [1.25, 2.6, 1.45, 1.75])
    style_existing_table(table4, 7.7)

    checklist_updates = {
        34: "完成 我已判定報酬偏低同時來自低曝險 成本前毛利不足及交易成本；不是單一原因。",
        35: "完成 主結果仍使用原手續費 滑價 資料期間與3%部位；零成本只作敏感度比較。",
        36: "完成 本文件分開呈現成本前毛利 手續費 滑價與期末淨利。",
        37: "完成 已用相同期間與每組 USD 10,000 基礎比較 Buy and Hold。",
        38: "完成 已保留原輸出，並另存1.0 1.5 2.0倍量及零成本診斷證據。",
        39: (f"本次診斷結論 目前45組 Full 報酬中位數為 {actual['total_return_pct']:.2f}%，"
             f"平均曝險中位數只有 {overview['median_average_exposure_pct']:.2f}%，但零成本版本中位數仍為 "
             f"{zero['total_return_pct']:.2f}%，表示低曝險與交易成本會壓低帳戶報酬，進出場本身也缺少穩定毛利。"
             f"同期 Buy and Hold 報酬為 {buy['total_return_pct']:.2f}%，但最大回撤達 {buy['max_drawdown_pct']:.2f}%。"
             "下一步應先固定測試設計，再分開檢驗趨勢與反轉策略；不可用已觀察的OOS反覆挑參數。"),
    }
    for index, text in checklist_updates.items():
        p = doc.paragraphs[index]
        clear_paragraph(p)
        run = p.add_run(text)
        set_run_font(run, 9.8, bold=(index == 39))

    doc.add_page_break()
    heading = doc.add_paragraph("七 45組策略診斷明細", style="Heading 1")
    heading.paragraph_format.keep_with_next = True
    intro = doc.add_paragraph(
        "下表使用目前主程式、固定資料檔及2023年10月1日至2026年10月1日主要交易期間。"
        "每一列都是獨立的10,000美元帳戶；Full訊號等於進場嘗試，因本次沒有現金不足拒單。"
        "OOS為主要交易期間末30%的歷史對照，已被觀察，不能視為真正未見資料。"
    )
    for run in intro.runs:
        set_run_font(run, 9.5)
    doc.add_paragraph("1 進場與出場統計", style="Heading 2")
    rows_a = []
    for row in full.sort_values("strategy").itertuples(index=False):
        rows_a.append([
            row.strategy,
            f"{int(row.signals):,}",
            f"{int(row.entries):,}",
            f"{int(oos.loc[row.strategy, 'entries']):,}",
            f"{int(row.take_profit_exits):,}",
            f"{int(row.stop_loss_exits):,}",
            f"{int(row.open_positions):,}",
            f"{row.average_holding_hours:.1f}",
        ])
    add_styled_table(
        doc,
        ["策略", "Full\n訊號", "Full\n進場", "OOS\n進場", "停利", "停損", "期末\n未平", "平均持有\n小時"],
        rows_a,
        [1.9, 0.68, 0.68, 0.68, 0.62, 0.62, 0.68, 0.9],
        7.2,
    )

    doc.add_page_break()
    doc.add_paragraph("2 損益與成本拆解", style="Heading 2")
    note = doc.add_paragraph(
        "成本前毛利由期末淨損益加回手續費及依成交價重建的滑價。每組的期末淨損益包含未平倉部位按最後收盤價評價。"
    )
    for run in note.runs:
        set_run_font(run, 9.5)
    rows_b = []
    for row in full.sort_values("strategy").itertuples(index=False):
        rows_b.append([
            row.strategy,
            f"{row.gross_pnl_before_fee_slippage:,.2f}",
            f"{row.fees:,.2f}",
            f"{row.slippage:,.2f}",
            f"{row.net_pnl:,.2f}",
            f"{row.total_return_pct:.2f}%",
            f"{row.average_exposure_pct:.2f}%",
            f"{oos.loc[row.strategy, 'total_return_pct']:.2f}%",
        ])
    add_styled_table(
        doc,
        ["策略", "成本前\n毛利USD", "手續費\nUSD", "滑價\nUSD", "期末淨損益\nUSD", "Full\n報酬", "平均\n曝險", "OOS\n報酬"],
        rows_b,
        [1.9, 0.85, 0.75, 0.7, 0.9, 0.7, 0.65, 0.7],
        7.0,
    )

    doc.add_paragraph("3 結果解讀", style="Heading 2")
    conclusion = doc.add_paragraph(
        f"目前 Full 的45組中只有 {overview['profitable_strategies']} 組正報酬，OOS沒有正報酬策略。"
        f"45組 Full 共 {overview['total_entries_all_independent_accounts']:,} 筆進場，表示整體報酬偏低不是單純沒有交易。"
        f"實際成本版報酬中位數為 {actual['total_return_pct']:.2f}%，零成本中位數為 {zero['total_return_pct']:.2f}%；"
        "移除成本後仍為負，說明進場與固定5%出場沒有形成穩定優勢。"
        "成交量門檻由1.0提高到2.0會降低交易數與總虧損，但這是已觀察資料上的診斷，不應直接視為最佳參數。"
    )
    for run in conclusion.runs:
        set_run_font(run, 9.8)

    for p in doc.paragraphs:
        if p.text.startswith("三 調整策略") or p.text.startswith("四 一定要") or p.text.startswith("五 下次") or p.text.startswith("六 繳交"):
            p.paragraph_format.page_break_before = True
    set_heading_page_rules(doc)
    doc.save(DIAGNOSTIC_OUTPUT)


def verify_source_hashes() -> None:
    import hashlib

    expected = {
        MAPPING_SOURCE: "D269BEE1897253E4E1A524BEA3ED4A40B535FAE77615F5E21F385C68CCDC462A",
        DIAGNOSTIC_SOURCE: "249DBCACF3F06E1D1139E5AEF39761016D9EDF383D8350372BA9364288762AE8",
    }
    for path, wanted in expected.items():
        actual = hashlib.sha256(path.read_bytes()).hexdigest().upper()
        if actual != wanted:
            raise RuntimeError(f"Source template changed: {path} expected {wanted} got {actual}")


def main() -> None:
    verify_source_hashes()
    mapping_document()
    diagnostic_document()
    for path in (MAPPING_OUTPUT, DIAGNOSTIC_OUTPUT):
        print(f"{path} {path.stat().st_size}")


if __name__ == "__main__":
    main()
