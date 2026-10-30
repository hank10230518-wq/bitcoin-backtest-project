from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

from docx import Document


ROOT = Path(__file__).resolve().parents[1]
MAPPING_SOURCE = Path(r"C:\Users\USER\OneDrive\文件\比特幣交易策略程式與資料對照表.docx")
DIAGNOSTIC_SOURCE = Path(r"C:\Users\USER\OneDrive\文件\比特幣交易策略報酬率接近零的診斷與改善指引.docx")
MAPPING = ROOT / "deliverables" / "比特幣交易策略程式與資料對照表_程式核對版_2026-10-27.docx"
DIAGNOSTIC = ROOT / "deliverables" / "比特幣交易策略診斷與改善指引_程式核對版_2026-10-27.docx"
MAIN_PROGRAM = ROOT / "btc_exhaustive_backtest.py"


def cell_text(cell) -> str:
    return "\n".join(p.text for p in cell.paragraphs).strip()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def verify_mapping() -> None:
    doc = Document(MAPPING)
    require(len(doc.tables) == 5, f"mapping table count {len(doc.tables)}")
    for r in range(1, 6):
        require(cell_text(doc.tables[0].rows[r].cells[1]), f"blank basic row {r}")
    for ti in (1, 2, 3):
        table = doc.tables[ti]
        require(len(table.rows) == 15, f"program table {ti} rows {len(table.rows)}")
        for r in range(1, 15):
            require(cell_text(table.rows[r].cells[2]), f"blank program answer {ti}/{r}")
            require(cell_text(table.rows[r].cells[3]), f"blank program evidence {ti}/{r}")
    comparison = doc.tables[4]
    for r in range(1, 19):
        for c in range(1, 4):
            require(cell_text(comparison.rows[r].cells[c]), f"blank comparison {r}/{c}")
    all_text = "\n".join(p.text for p in doc.paragraphs)
    require("完成 requirements.txt 與 README.md" in all_text, "README checklist not completed")
    require("每次下單使用進場當下可用現金的 3%" in all_text, "current 3% sizing wording missing")
    require("未提供 請學生補填" in "\n".join(cell_text(c) for row in doc.tables[0].rows for c in row.cells),
            "unknown identity fields not explicit")


def verify_diagnostic() -> None:
    doc = Document(DIAGNOSTIC)
    require(len(doc.tables) == 7, f"diagnostic table count {len(doc.tables)}")
    require(len(doc.tables[0].columns) == 4, "first diagnostic result column missing")
    require(len(doc.tables[1].columns) == 5, "second diagnostic result column missing")
    require(len(doc.tables[4].columns) == 4, "completion column missing")
    for r in range(1, 7):
        require(cell_text(doc.tables[0].rows[r].cells[3]), f"blank diagnostic table0 row {r}")
    for r in range(1, 5):
        require(cell_text(doc.tables[1].rows[r].cells[4]), f"blank diagnostic table1 row {r}")
        require(cell_text(doc.tables[4].rows[r].cells[3]), f"blank deliverable status row {r}")
    for ti in (2, 3):
        for r, row in enumerate(doc.tables[ti].rows[1:], 1):
            for c, cell in enumerate(row.cells[1:], 1):
                require(cell_text(cell), f"blank diagnostic comparison {ti}/{r}/{c}")
    require(len(doc.tables[5].rows) == 46, f"entry appendix rows {len(doc.tables[5].rows)}")
    require(len(doc.tables[6].rows) == 46, f"pnl appendix rows {len(doc.tables[6].rows)}")
    strategies_a = {cell_text(row.cells[0]) for row in doc.tables[5].rows[1:]}
    strategies_b = {cell_text(row.cells[0]) for row in doc.tables[6].rows[1:]}
    require(len(strategies_a) == 45 and strategies_a == strategies_b, "45 strategy appendix mismatch")
    all_text = "\n".join(p.text for p in doc.paragraphs)
    for expected in ("七 45組策略診斷明細", "本次診斷結論", "同期 Buy and Hold"):
        require(expected in all_text, f"missing text {expected}")
    for expected in ("當下可用現金的 3%", "CCI 20 期", "固定正負 5%", "ATR 14 仍在資料中計算"):
        require(expected in all_text, f"current-program explanation missing: {expected}")
    for obsolete in ("每次只下單 100 美元或 50 美元", "主規格可測試 1.5 至 2 倍 ATR 停損"):
        require(obsolete not in all_text, f"obsolete teacher wording remains: {obsolete}")


def verify_sources_unchanged() -> None:
    expected = {
        MAPPING_SOURCE: "D269BEE1897253E4E1A524BEA3ED4A40B535FAE77615F5E21F385C68CCDC462A",
        DIAGNOSTIC_SOURCE: "249DBCACF3F06E1D1139E5AEF39761016D9EDF383D8350372BA9364288762AE8",
    }
    for path, digest in expected.items():
        require(hashlib.sha256(path.read_bytes()).hexdigest().upper() == digest, f"source changed {path}")


def verify_against_current_program() -> None:
    sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location("current_backtest", MAIN_PROGRAM)
    require(spec is not None and spec.loader is not None, "cannot load current backtest module")
    module = importlib.util.module_from_spec(spec)
    sys.modules["current_backtest"] = module
    spec.loader.exec_module(module)
    config = module.Config()
    require(config.initial_cash == 10_000.0, "unexpected initial cash")
    require(config.fixed_trade_notional is None and config.trade_cash_fraction == 0.03,
            "current program is not in 3% available-cash sizing mode")
    require(config.shorts_enabled is True, "current program shorts setting mismatch")
    require(config.max_stop_loss_pct == 0.05 and config.take_profit_pct == 0.05,
            "current program fixed exit mismatch")
    require((config.macd_fast, config.macd_slow, config.macd_signal) == (12, 24, 8),
            "current MACD settings mismatch")
    require((config.rsi_period, config.rsi_entry_oversold, config.rsi_entry_overbought) == (13, 40.0, 55.0),
            "current RSI settings mismatch")
    require((config.bb_period, config.bb_std) == (20, 1.2), "current Bollinger settings mismatch")
    require((config.cci_period, config.cci_long_max, config.cci_short_min) == (20, -60.0, 60.0),
            "current CCI settings mismatch")
    require((config.entry_volume_multiple, config.countertrend_volume_multiple,
             config.risk_short_volume_multiple) == (1.5, 2.0, 2.0),
            "current volume settings mismatch")

    mapping = Document(MAPPING)
    current_table_text = "\n".join(
        cell_text(cell) for row in mapping.tables[2].rows for cell in row.cells
    )
    for expected in (
        "MACD 12/24/8", "RSI 13", "布林20期1.2倍", "CCI20",
        "可用現金的3%", "固定 -5% 停損與 +5% 停利", "允許多單及空單",
    ):
        require(expected in current_table_text, f"mapping document is not synchronized: {expected}")


if __name__ == "__main__":
    verify_sources_unchanged()
    verify_against_current_program()
    verify_mapping()
    verify_diagnostic()
    print("PASS teacher documents structural verification")
