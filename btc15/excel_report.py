"""Portable Excel reporting for the teacher handoff edition.

Only CSV/JSON results produced by the unchanged trading engine are read here.
The redistributable XlsxWriter dependency writes the report; no Node.js,
Codex installation, network service or Office automation is needed.
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from itertools import combinations
import json
import math
from pathlib import Path
from typing import Any


SHEET_NAMES = ("回測總覽", "結果明細", "策略定義", "設定與假設", "多空與資金", "各策略參數")
REMOVED_FIELDS = frozenset({"atr_period", "entry_trend_ema_period", "entry_sar_confirmation", "entry_rebound_confirmation", "fixed_trade_notional"})
SUMMARY_LABELS = {
    "strategy": "策略", "layer": "層級", "components": "指標組合",
    "volume_filter": "量能濾網", "regime_filter": "市況濾網", "sample": "樣本",
    "initial_equity": "初始資金", "final_equity": "期末權益", "total_return_pct": "總報酬",
    "annualized_return_pct": "年化報酬", "closed_legs": "平倉紀錄數", "round_trips": "已平倉筆數",
    "long_round_trips": "已平多單", "short_round_trips": "已平空單", "win_rate_pct": "勝率",
    "profit_factor": "Profit Factor", "max_drawdown_pct": "最大回撤",
    "sharpe_bar_annualized": "年化 Sharpe", "time_in_market_pct": "在場時間",
    "final_cash": "期末可用現金", "realized_pnl": "已實現淨損益", "unrealized_pnl": "未實現淨損益",
    "open_positions": "期末未平倉數", "entries_count": "新開倉筆數", "max_concurrent_positions": "最高同時持倉數",
    "entries_rejected_cash": "資金不足跳過", "open_long_positions": "期末未平多單", "open_short_positions": "期末未平空單",
    "long_entries_count": "新開多單筆數", "short_entries_count": "新開空單筆數",
    "long_entry_attempts": "多單下單嘗試", "short_entry_attempts": "空單下單嘗試",
    "long_entries_rejected_cash": "多單資金不足跳過", "short_entries_rejected_cash": "空單資金不足跳過",
    "short_collateral": "未平空單保留本金",
}
SUMMARY_FIELDS = tuple(SUMMARY_LABELS)
SUMMARY_TEXT = frozenset({"strategy", "layer", "components", "sample"})
SUMMARY_BOOL = frozenset({"volume_filter", "regime_filter"})
SUMMARY_MONEY = frozenset({"initial_equity", "final_equity", "final_cash", "realized_pnl", "unrealized_pnl", "short_collateral"})
SUMMARY_DECIMAL = frozenset({"profit_factor", "sharpe_bar_annualized"})
SUMMARY_OPTIONAL = SUMMARY_DECIMAL
SUMMARY_PCT = frozenset({field for field in SUMMARY_FIELDS if field.endswith("_pct")})
SUMMARY_INT = frozenset(set(SUMMARY_FIELDS) - SUMMARY_TEXT - SUMMARY_BOOL - SUMMARY_MONEY - SUMMARY_DECIMAL - SUMMARY_PCT)

DIRECTION_LABELS = {
    "strategy": "策略", "sample": "樣本", "side": "方向", "closed_trades": "已平倉筆數",
    "win_rate_pct": "勝率", "gross_pnl": "平倉毛損益", "closed_entry_fees": "平倉進場費",
    "exit_fees": "平倉出場費", "closed_fees": "平倉總費用", "net_realized_pnl": "已實現淨損益",
    "open_positions": "期末未平倉數", "unrealized_gross_pnl": "未平毛損益", "open_entry_fees": "未平進場費",
    "net_unrealized_pnl": "未實現淨損益", "total_net_pnl": "總淨損益", "entries_count": "新開倉筆數",
    "entry_attempts": "下單嘗試", "entries_rejected_cash": "資金不足跳過", "mean_positions": "平均持倉筆數",
    "mean_locked_principal": "平均保留本金", "active_bars": "有倉快照根數", "both_sides_bars": "多空同持快照根數",
    "both_sides_time_pct": "多空同持比例", "locked_principal_sum": "本金快照總和", "snapshot_bars": "快照根數",
}
DIRECTION_FIELDS = tuple(DIRECTION_LABELS)
DIRECTION_TEXT = frozenset({"strategy", "sample", "side"})
DIRECTION_PCT = frozenset({"win_rate_pct", "both_sides_time_pct"})
DIRECTION_INT = frozenset({"closed_trades", "open_positions", "entries_count", "entry_attempts", "entries_rejected_cash", "active_bars", "both_sides_bars", "snapshot_bars"})
DIRECTION_DECIMAL = frozenset({"mean_positions"})
DIRECTION_MONEY = frozenset(set(DIRECTION_FIELDS) - DIRECTION_TEXT - DIRECTION_PCT - DIRECTION_INT - DIRECTION_DECIMAL)

CONFIG_LABELS = {
    "adaptive_leverage": ("分級槓桿", "依策略層級、指標數與市況決定"),
    "leverage": ("槓桿倍數", "逐筆隔離保證金模擬；1 倍為基準"),
    "initial_cash": ("初始資金", "USDT；各策略及樣本各自獨立"),
    "fee_rate": ("單邊手續費", "比例；進出場均計入"),
    "slippage_rate": ("單邊滑價", "比例；進出場均計入"),
    "trade_cash_fraction": ("每筆可用現金比例", "每次開倉前可用現金比例；進場費另扣"),
    "indicator_history_years": ("指標歷史期間", "年；僅計算指標"),
    "trading_years": ("主要交易期間", "年；0 代表暖機後至最後一根已收盤 K 線"),
    "shorts_enabled": ("空單進場開關", "TRUE 為啟用"),
    "macd_fast": ("MACD 快線", "15 分鐘 K 線根數"),
    "macd_slow": ("MACD 慢線", "15 分鐘 K 線根數"),
    "macd_signal": ("MACD 訊號線", "15 分鐘 K 線根數"),
    "macd_signal_gap_bps": ("MACD 最小訊號差距", "bps；以收盤價為分母"),
    "rsi_period": ("RSI 週期", "15 分鐘 K 線根數"),
    "rsi_entry_oversold": ("RSI 多單進場上限", "RSI ≤ 此值"),
    "rsi_entry_overbought": ("RSI 空單進場下限", "RSI ≥ 此值"),
    "bb_period": ("布林通道週期", "15 分鐘 K 線根數"),
    "bb_std": ("布林標準差", "倍數；使用母體標準差"),
    "bb_entry_buffer_bps": ("布林通道外緩衝", "bps；1 bps = 0.01%"),
    "psar_step": ("SAR 加速步長", "原始比例；本頁顯示為百分比"),
    "psar_maximum": ("SAR 加速上限", "原始比例；本頁顯示為百分比"),
    "psar_entry_gap_bps": ("SAR 進場距離", "bps；1 bps = 0.01%"),
    "cci_period": ("CCI 週期", "15 分鐘 K 線根數；使用HLC3"),
    "cci_long_max": ("CCI 多單進場上限", "CCI ≤ 此值"),
    "cci_short_min": ("CCI 空單進場下限", "CCI ≥ 此值"),
    "volume_period": ("成交量均線週期", "15 分鐘 K 線根數；均量包含訊號當根"),
    "entry_volume_multiple": ("C/D 一般量能門檻", "成交量／均量倍數；小於1仍可低於均量"),
    "countertrend_volume_multiple": ("逆勢成交量門檻", "成交量／均量倍數；熊市多單與牛市空單"),
    "countertrend_direction_confirmation": ("逆勢收盤方向確認", "TRUE：多單上升收盤、空單下降收盤"),
    "risk_short_filter_enabled": ("risk 空單額外確認", "TRUE：量能達標且收盤下降；D原本就禁止risk進場"),
    "risk_short_volume_multiple": ("risk 空單量能門檻", "成交量／均量倍數"),
    "mfi_period": ("MFI 週期", "15 分鐘 K 線根數"),
    "mfi_bull": ("牛市 MFI 門檻", "MFI > 此值，另須符合量價分類條件"),
    "mfi_bear": ("熊市 MFI 門檻", "MFI < 此值，另須符合量價分類條件"),
    "regime_volume_multiple": ("市況分類量能門檻", "成交量／均量倍數"),
    "regime_up_return_bps": ("牛市上漲門檻", "單根 15 分鐘漲幅 > 此值，單位bps"),
    "regime_down_return_bps": ("熊市下跌幅度門檻", "單根 15 分鐘跌幅 > 此值，單位bps"),
    "flat_return_threshold_bps": ("牛市分類小波動範圍", "±bps／15 分鐘；不是盤整的獨立價格條件"),
    "max_stop_loss_pct": ("每筆固定停損", "進場價比例；觸發全平，跳空及費用可能增加實際虧損"),
    "take_profit_pct": ("每筆固定停利", "進場價比例；觸發全平，門檻為扣費前"),
    "entry_cci_filter_enabled": ("共用 CCI 濾網", "TRUE 為啟用；不是第五個策略組合指標"),
}
CONFIG_FIELDS = tuple(CONFIG_LABELS)
CONFIG_PERCENT = frozenset({"fee_rate", "slippage_rate", "trade_cash_fraction", "max_stop_loss_pct", "take_profit_pct"})
CONFIG_SAR_PERCENT = frozenset({"psar_step", "psar_maximum"})
CONFIG_INT = frozenset({"indicator_history_years", "trading_years", "macd_fast", "macd_slow", "macd_signal", "rsi_period", "bb_period", "cci_period", "volume_period", "mfi_period"})
CONFIG_BOOL = frozenset({"adaptive_leverage", "shorts_enabled", "countertrend_direction_confirmation", "risk_short_filter_enabled", "entry_cci_filter_enabled"})

# Overview columns link to the authoritative Result Detail cells. Formula
# cached values are written as well, so the report can be read without Excel.
OVERVIEW_COLUMNS = (
    ("strategy", None, "strategy"), ("layer", None, "layer"), ("components", None, "components"),
    ("量能濾網", None, "volume_filter"), ("市況濾網", None, "regime_filter"),
    ("完整期末權益", "full", "final_equity"), ("完整期報酬", "full", "total_return_pct"),
    ("完整期勝率", "full", "win_rate_pct"), ("完整期最大回撤", "full", "max_drawdown_pct"),
    ("完整期已平倉", "full", "round_trips"), ("完整期已平多單", "full", "long_round_trips"),
    ("完整期已平空單", "full", "short_round_trips"), ("尾段報酬", "oos", "total_return_pct"),
    ("尾段勝率", "oos", "win_rate_pct"), ("尾段最大回撤", "oos", "max_drawdown_pct"),
    ("尾段已平倉", "oos", "round_trips"), ("完整期Profit Factor", "full", "profit_factor"),
    ("完整期年化Sharpe", "full", "sharpe_bar_annualized"), ("期末未平倉", "full", "open_positions"),
    ("最高同時持倉", "full", "max_concurrent_positions"), ("期末可用現金", "full", "final_cash"),
    ("已實現淨損益", "full", "realized_pnl"), ("未實現淨損益", "full", "unrealized_pnl"),
)


def validate_xlsx_runtime() -> None:
    try:
        import xlsxwriter  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("Excel 匯出缺少 XlsxWriter；請保留交付版 runtime 資料夾。") from exc


def _read_csv(path: Path, fields: tuple[str, ...]) -> list[dict[str, str]]:
    if not path.is_file():
        raise RuntimeError(f"Excel 匯出缺少必要檔案：{path.name}")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        headers = reader.fieldnames or []
        if len(set(headers)) != len(headers) or any(field not in headers for field in fields):
            raise RuntimeError(f"{path.name} 的欄位不完整或重複。")
        result = list(reader)
    if not result or any(None in row for row in result):
        raise RuntimeError(f"{path.name} 沒有有效資料或包含額外欄位。")
    return result


def _boolean(value: Any, context: str) -> bool:
    if value is True or value == "True" or value == "true":
        return True
    if value is False or value == "False" or value == "false":
        return False
    raise RuntimeError(f"{context} 必須為 True 或 False。")


def _number(value: Any, context: str, *, optional: bool = False, integer: bool = False) -> int | float | None:
    if value is None or str(value).strip().lower() in ("", "nan", "none", "null"):
        if optional:
            return None
        raise RuntimeError(f"{context} 缺少數值。")
    if isinstance(value, bool):
        raise RuntimeError(f"{context} 不接受布林值。")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"{context} 不是有效數值。") from exc
    if not math.isfinite(result):
        if optional:
            return None
        raise RuntimeError(f"{context} 必須為有限數值。")
    if integer:
        if result < 0 or not result.is_integer():
            raise RuntimeError(f"{context} 必須為非負整數。")
        return int(result)
    return result


def _typed_summary(row: dict[str, str]) -> dict[str, Any]:
    typed: dict[str, Any] = {}
    for field in SUMMARY_FIELDS:
        context = f"summary/{row.get('strategy')}/{row.get('sample')}/{field}"
        if field in SUMMARY_TEXT:
            typed[field] = row[field]
        elif field in SUMMARY_BOOL:
            typed[field] = _boolean(row[field], context)
        else:
            number = _number(row[field], context, optional=field in SUMMARY_OPTIONAL, integer=field in SUMMARY_INT)
            typed[field] = float(number) / 100.0 if field in SUMMARY_PCT else number
    return typed


def _typed_direction(row: dict[str, str]) -> dict[str, Any]:
    typed: dict[str, Any] = {}
    for field in DIRECTION_FIELDS:
        if field in DIRECTION_TEXT:
            typed[field] = row[field]
        else:
            number = _number(row[field], f"direction/{row.get('strategy')}/{row.get('sample')}/{row.get('side')}/{field}", integer=field in DIRECTION_INT)
            typed[field] = float(number) / 100.0 if field in DIRECTION_PCT else number
    return typed


def _expected_strategy_specs(version: str | None) -> dict[str, tuple[str, str, bool, bool]]:
    if version is not None:
        from btc_exhaustive_backtest import STRATEGY_CATALOG_VERSION, build_strategy_specs
        if version != STRATEGY_CATALOG_VERSION:
            raise RuntimeError("不支援此策略目錄版本。")
        return {spec.strategy_id: (spec.layer, "+".join(spec.components), spec.volume_filter, spec.regime_filter)
                for spec in build_strategy_specs()}

    # Legacy catalog decoding keeps previously generated CSV reports readable.
    indicators = ("MACD", "RSI", "BB", "SAR")
    output: dict[str, tuple[str, str, bool, bool]] = {}
    components = [combo for count in range(1, 5) for combo in combinations(indicators, count)]
    for combo in components:
        layer = "A" if len(combo) == 1 else "B"
        output[f"{layer}_{'_'.join(combo)}"] = (layer, "+".join(combo), False, False)
        output[f"C_{'_'.join(combo)}_VOL"] = ("C", "+".join(combo), True, False)
        output[f"D_{'_'.join(combo)}_VOL_REGIME"] = ("D", "+".join(combo), True, True)
    return output


def _validated_inputs(source_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    path = source_dir / "run_metadata.json"
    try:
        metadata = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("Excel 匯出缺少有效 run_metadata.json。") from exc
    config = metadata.get("config")
    if metadata.get("config_schema") != "active_shared_config_v1" or not isinstance(config, dict) or set(config) not in (set(CONFIG_FIELDS), set(CONFIG_FIELDS) - {"adaptive_leverage"}, set(CONFIG_FIELDS) - {"leverage", "adaptive_leverage"}):
        raise RuntimeError("交付版 Excel 僅接受目前 39 欄共用參數格式。")
    if REMOVED_FIELDS.intersection(config):
        raise RuntimeError("參數仍包含已移除項目。")
    for field, raw in config.items():
        if field in CONFIG_BOOL:
            if not isinstance(raw, bool):
                raise RuntimeError(f"Config.{field} 必須為布林值。")
        else:
            _number(raw, f"Config.{field}", integer=field in CONFIG_INT)
    if metadata.get("engine_version") != "multi_position_long_short_v6_cci_filter" or metadata.get("exit_policy") != "fixed_brackets_only" or metadata.get("position_model") != "independent_lots":
        raise RuntimeError("回測模型與交付版 Excel 所支援的模型不一致。")
    sizing = metadata.get("position_sizing", {})
    if sizing.get("mode") != "available_cash_fraction" or sizing.get("fraction") != config["trade_cash_fraction"] or sizing.get("basis") != "available_cash_before_each_order" or sizing.get("entry_fee_additional") is not True:
        raise RuntimeError("現金比例下單設定與報表資料不一致。")
    cci = metadata.get("entry_filter_policy", {}).get("cci", {})
    if any(cci.get(key) != config[field] for key, field in (("enabled", "entry_cci_filter_enabled"), ("period", "cci_period"), ("long_max", "cci_long_max"), ("short_min", "cci_short_min"))):
        raise RuntimeError("CCI 濾網資料與共用設定不一致。")
    if metadata.get("entry_filter_policy", {}).get("sar", {}).get("shared_confirmation_enabled") is not False:
        raise RuntimeError("SAR 角色資料與目前進場模型不一致。")

    catalog_raw = _read_csv(source_dir / "strategy_catalog.csv", ("strategy", "layer", "components", "volume_filter", "regime_filter"))
    known = _expected_strategy_specs(metadata.get("strategy_catalog_version"))
    catalog: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in catalog_raw:
        sid = row["strategy"]
        if sid not in known or sid in seen:
            raise RuntimeError("策略定義包含未知或重複策略。")
        typed = {**row, "volume_filter": _boolean(row["volume_filter"], sid), "regime_filter": _boolean(row["regime_filter"], sid)}
        actual = (typed["layer"], typed["components"], typed["volume_filter"], typed["regime_filter"])
        if actual != known[sid]:
            raise RuntimeError(f"{sid} 的策略定義與策略目錄不一致。")
        catalog.append(typed)
        seen.add(sid)
    policy = metadata.get("strategy_config_policy", {})
    if not 1 <= len(catalog) <= len(known) or policy.get("selected_strategy_count") != len(catalog) or policy.get("uniform_parameters") is not True or policy.get("unique_config_count") != 1 or policy.get("enabled") is not False or policy.get("selected_preset_count") != 0:
        raise RuntimeError("策略共用參數政策不完整。")
    configs = metadata.get("strategy_configs", {})
    if set(configs) != seen or any(actual != config for actual in configs.values()):
        raise RuntimeError("所有選定策略必須使用完全相同的 39 欄設定。")
    if metadata.get("strategy_config_presets") or any(metadata.get("strategy_config_overrides", {}).values()):
        raise RuntimeError("報表不接受個別策略參數覆寫。")
    parameters = _read_csv(source_dir / "strategy_configs.csv", ("strategy", "config_source", "preset_fields", "explicit_cli_fields") + tuple(field for field in CONFIG_FIELDS if field in config))
    if len(parameters) != len(catalog) or {r["strategy"] for r in parameters} != seen:
        raise RuntimeError("各策略參數 CSV 的筆數或策略名稱不一致。")
    for row in parameters:
        if row["config_source"] != "shared_fallback" or row["preset_fields"] or REMOVED_FIELDS.intersection(row):
            raise RuntimeError("各策略參數 CSV 包含非共用設定。")
        for field in (name for name in CONFIG_FIELDS if name in config):
            actual = _boolean(row[field], field) if field in CONFIG_BOOL else _number(row[field], field, integer=field in CONFIG_INT)
            if actual != config[field]:
                raise RuntimeError(f"各策略參數 CSV 不一致：{row['strategy']}/{field}")

    results = [_typed_summary(row) for row in _read_csv(source_dir / "summary.csv", SUMMARY_FIELDS)]
    by_result = {(r["strategy"], r["sample"]): r for r in results}
    samples = ("full", "oos") if metadata.get("oos_ratio") is not None else ("full",)
    expected_keys = {(sid, sample) for sid in seen for sample in samples}
    if len(results) != len(expected_keys) or set(by_result) != expected_keys:
        raise RuntimeError("每個選定策略及啟用樣本須各有一筆結果。")
    by_catalog = {r["strategy"]: r for r in catalog}
    for row in results:
        for field in ("layer", "components", "volume_filter", "regime_filter"):
            if row[field] != by_catalog[row["strategy"]][field]:
                raise RuntimeError(f"結果與策略定義不一致：{row['strategy']}/{field}")
        if row["initial_equity"] != config["initial_cash"] or row["round_trips"] != row["long_round_trips"] + row["short_round_trips"] or row["open_positions"] != row["open_long_positions"] + row["open_short_positions"]:
            raise RuntimeError(f"結果筆數或本金無法核對：{row['strategy']}/{row['sample']}")
        if row["entries_count"] != row["round_trips"] + row["open_positions"]:
            raise RuntimeError(f"開倉數無法核對：{row['strategy']}/{row['sample']}")
        if not math.isclose(row["final_equity"], config["initial_cash"] + row["realized_pnl"] + row["unrealized_pnl"], rel_tol=1e-10, abs_tol=1e-6):
            raise RuntimeError(f"期末權益無法核對：{row['strategy']}/{row['sample']}")

    directions = [_typed_direction(row) for row in _read_csv(source_dir / "direction_diagnostics.csv", DIRECTION_FIELDS)]
    direction_map = {(r["strategy"], r["sample"], r["side"]): r for r in directions}
    expected_directions = {(sid, sample, side) for sid, sample in expected_keys for side in ("long", "short")}
    if len(directions) != len(expected_directions) or set(direction_map) != expected_directions:
        raise RuntimeError("多空診斷須完整包含每個策略與樣本的多單、空單，不能重複或缺漏。")
    for key, row in by_result.items():
        long = direction_map[(*key, "long")]
        short = direction_map[(*key, "short")]
        if long["closed_trades"] != row["long_round_trips"] or short["closed_trades"] != row["short_round_trips"]:
            raise RuntimeError(f"多空平倉數無法核對：{key}")
        if not math.isclose(long["total_net_pnl"] + short["total_net_pnl"], row["final_equity"] - config["initial_cash"], rel_tol=1e-10, abs_tol=1e-6):
            raise RuntimeError(f"多空損益無法核對：{key}")
    return metadata, catalog, results, directions, parameters


def _timestamp(value: Any, *, taipei: bool = True) -> str:
    if not value:
        return "未記錄"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        zone = timezone(timedelta(hours=8)) if taipei else timezone.utc
        return parsed.astimezone(zone).strftime("%Y/%m/%d %H:%M:%S") + (" 台灣時間" if taipei else " UTC")
    except ValueError as exc:
        raise RuntimeError(f"報表日期格式無效：{value}") from exc


def _validated_rolling_inputs(
    rolling_dir: Path | str, main_metadata: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Read actual rolling results without substituting reference targets."""
    root = Path(rolling_dir).resolve()
    try:
        metadata = json.loads((root / "walk_forward_metadata.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("滾動報表缺少有效 walk_forward_metadata.json。") from exc
    if metadata.get("engine_version") != "retrospective_walk_forward_selection_v1":
        raise RuntimeError("滾動報表使用了不支援的執行模型。")
    if metadata.get("config") != main_metadata.get("config"):
        raise RuntimeError("主回測與滾動測試的共用參數不同，不能併成同一份報表。")
    if metadata.get("data_sha256") != main_metadata.get("data_sha256"):
        raise RuntimeError("主回測與滾動測試的行情資料不同，不能併成同一份報表。")
    for field in ("train_months", "test_months", "min_closed_trades", "candidate_count", "fold_count", "test_bars"):
        metadata[field] = _number(metadata.get(field), f"rolling_metadata/{field}", integer=True)
        if metadata[field] < 1:
            raise RuntimeError(f"rolling_metadata/{field} 必須大於零。")
    catalog = _expected_strategy_specs(main_metadata.get("strategy_catalog_version"))
    if metadata["candidate_count"] != len(catalog):
        raise RuntimeError("滾動測試的候選數與策略目錄不一致。")

    fields = ("object", "initial_equity", "final_equity", "total_return_pct", "annualized_return_pct",
              "max_drawdown_pct", "sharpe_bar_annualized", "closed_trades", "fees", "net_pnl",
              "slippage_cost", "total_transaction_cost", "gross_before_costs", "time_in_market_pct")
    integer_fields = {"closed_trades", "boundary_liquidations", "open_positions"}
    optional_fields = {"win_rate_pct", "boundary_liquidations", "open_positions", "sharpe_bar_annualized"}
    summary: dict[str, dict[str, Any]] = {}
    for raw in _read_csv(root / "walk_forward_summary.csv", fields):
        kind = raw["object"]
        if kind not in {"walk_forward", "buy_and_hold"} or kind in summary:
            raise RuntimeError("滾動總覽須恰有一筆滾動組合與一筆同期買入持有。")
        row = {"object": kind}
        for field in set(fields[1:]) | optional_fields:
            row[field] = _number(raw.get(field), f"rolling_summary/{kind}/{field}",
                                 optional=field in optional_fields, integer=field in integer_fields)
        if not math.isclose(row["final_equity"] - row["initial_equity"], row["net_pnl"], abs_tol=1e-6):
            raise RuntimeError(f"{kind} 的期末權益與淨損益無法核對。")
        if not math.isclose(row["fees"] + row["slippage_cost"], row["total_transaction_cost"], abs_tol=1e-6):
            raise RuntimeError(f"{kind} 的費用與滑價成本無法核對。")
        summary[kind] = row
    if set(summary) != {"walk_forward", "buy_and_hold"}:
        raise RuntimeError("滾動總覽缺少滾動組合或同期買入持有。")

    fold_fields = ("fold", "train_start", "train_end_exclusive", "test_start", "test_end_exclusive",
                   "selected_strategy", "train_sharpe", "train_return_pct", "train_closed_trades",
                   "initial_equity", "final_equity", "test_return_pct", "test_closed_trades",
                   "test_boundary_liquidations", "test_fees", "eligible_candidates", "test_bars")
    text_fields = {"train_start", "train_end_exclusive", "test_start", "test_end_exclusive", "selected_strategy"}
    fold_ints = {"fold", "train_closed_trades", "test_closed_trades", "test_boundary_liquidations", "eligible_candidates", "test_bars"}
    folds: list[dict[str, Any]] = []
    prior_cash = summary["walk_forward"]["initial_equity"]
    prior_end = None
    known = set(catalog) | {"CASH"}
    for raw in _read_csv(root / "walk_forward_folds.csv", fold_fields):
        row = {field: raw[field] if field in text_fields else _number(
            raw[field], f"rolling_fold/{raw['fold']}/{field}",
            optional=field in {"train_sharpe", "train_return_pct"}, integer=field in fold_ints,
        ) for field in fold_fields}
        if row["fold"] != len(folds) + 1 or row["selected_strategy"] not in known:
            raise RuntimeError("滾動輪次或策略名稱無效。")
        if row["train_end_exclusive"] != row["test_start"] or (prior_end is not None and row["test_start"] != prior_end):
            raise RuntimeError("滾動訓練與測試期間不連續。")
        if not math.isclose(row["initial_equity"], prior_cash, abs_tol=1e-6):
            raise RuntimeError("滾動資金未連續承接。")
        if not math.isclose((row["final_equity"] / row["initial_equity"] - 1) * 100,
                            row["test_return_pct"], abs_tol=1e-8):
            raise RuntimeError("滾動每輪報酬與權益無法核對。")
        prior_cash, prior_end = row["final_equity"], row["test_end_exclusive"]
        folds.append(row)
    actual = summary["walk_forward"]
    if len(folds) != metadata["fold_count"] or sum(row["test_bars"] for row in folds) != metadata["test_bars"]:
        raise RuntimeError("滾動輪次或測試K線根數與執行紀錄不同。")
    if sum(row["test_closed_trades"] for row in folds) != actual["closed_trades"]:
        raise RuntimeError("各輪平倉數與滾動總覽不同。")
    if not math.isclose(sum(row["test_fees"] for row in folds), actual["fees"], abs_tol=1e-6):
        raise RuntimeError("各輪手續費與滾動總覽不同。")
    if not math.isclose(prior_cash, actual["final_equity"], abs_tol=1e-6):
        raise RuntimeError("末輪權益與滾動總覽不同。")
    return metadata, summary, folds


def _taipei_datetime(value: str) -> datetime:
    """Excel stores an actual local datetime; the heading names its timezone."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise RuntimeError("滾動日期必須包含時區。")
    return parsed.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)


def build_excel_report(
    source_dir: Path | str, output_path: Path | str, *,
    rolling_dir: Path | str | None = None, report_metrics: dict[str, Any] | None = None,
) -> None:
    """Build the six-sheet portable report from saved, reconciled results.

    CSV ``*_pct`` fields are divided by100 for Excel percentage cells; this
    unit conversion preserves all source precision. Config ratio values are
    stored unchanged. All other numeric cells retain the original value.
    """
    validate_xlsx_runtime()
    import xlsxwriter
    from xlsxwriter.utility import xl_rowcol_to_cell

    source_dir, output_path = Path(source_dir).resolve(), Path(output_path).resolve()
    metadata, catalog, results, directions, parameter_rows = _validated_inputs(source_dir)
    has_tail = metadata.get("oos_ratio") is not None
    overview_columns = tuple(col for col in OVERVIEW_COLUMNS if has_tail or col[1] != "oos")
    rolling_inputs = _validated_rolling_inputs(rolling_dir, metadata) if rolling_dir is not None else None
    if report_metrics is not None and not isinstance(report_metrics.get("overview_rows"), list):
        raise RuntimeError("報告摘要缺少 overview_rows。")
    config = metadata["config"]
    config_fields = tuple(field for field in CONFIG_FIELDS if field in config)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = xlsxwriter.Workbook(str(output_path), {"strings_to_formulas": False, "strings_to_urls": False})
    wb.set_properties({"title": "BTC/USDT 共用參數回測", "subject": "可攜式研究回測結果", "author": "BTC回測研究", "comments": "結果由本機CSV及JSON產生。Excel匯出工具不改變交易計算。"})
    wb.set_calc_mode("auto")
    font = "Microsoft JhengHei"
    base = {"font_name": font, "font_size": 10, "font_color": "#172B3A", "valign": "vcenter"}
    formats = {
        "text": wb.add_format(base),
        "wrap": wb.add_format({**base, "text_wrap": True}),
        "int": wb.add_format({**base, "num_format": "#,##0"}),
        "decimal": wb.add_format({**base, "num_format": "0.0000"}),
        "money": wb.add_format({**base, "num_format": '"$"#,##0.0000;-"$"#,##0.0000;"$"0.0000'}),
        "percent": wb.add_format({**base, "num_format": "0.00000%;-0.00000%;0.00000%"}),
        "config_percent": wb.add_format({**base, "num_format": "0.00%"}),
        "sar_percent": wb.add_format({**base, "num_format": "0.0%"}),
        "bool": wb.add_format({**base, "align": "center"}),
        "header": wb.add_format({**base, "bold": True, "font_color": "#FFFFFF", "bg_color": "#1F4E78", "text_wrap": True, "align": "center", "border": 1, "border_color": "#FFFFFF"}),
        "title": wb.add_format({**base, "font_size": 17, "bold": True, "font_color": "#193F60", "bottom": 1, "bottom_color": "#9CB1C5"}),
        "subtitle": wb.add_format({**base, "font_size": 10, "font_color": "#526474", "text_wrap": True}),
        "note": wb.add_format({**base, "text_wrap": True, "bg_color": "#EDF3F8"}),
        "positive": wb.add_format({"bg_color": "#C6EFCE", "font_color": "#006100"}),
        "negative": wb.add_format({"bg_color": "#FFC7CE", "font_color": "#9C0006"}),
        "report_money": wb.add_format({**base, "align": "right", "num_format": '"$"#,##0.00;-"$"#,##0.00;"$"0.00'}),
        "report_percent": wb.add_format({**base, "align": "right", "num_format": "0.00%;-0.00%;0.00%"}),
        "report_date": wb.add_format({**base, "num_format": "yyyy/mm/dd hh:mm"}),
        "report_missing": wb.add_format({**base, "align": "right", "font_color": "#526474"}),
        "report_unit": wb.add_format({**base, "indent": 1}),
    }
    sheets = {name: wb.add_worksheet(name) for name in SHEET_NAMES}
    if rolling_inputs is not None:
        sheets.update({name: wb.add_worksheet(name) for name in ("滾動測試總覽", "滾動分輪")})
    if report_metrics is not None:
        sheets["報告摘要"] = wb.add_worksheet("報告摘要")
    for ws in sheets.values():
        ws.hide_gridlines(2)
        ws.set_default_row(23)
        ws.set_zoom(100)
        ws.set_landscape()
        ws.fit_to_pages(1, 0)
        ws.set_paper(9)
        ws.set_margins(0.25, 0.25, 0.35, 0.35)
        ws.set_header("&CBTC/USDT 共用參數回測")
        ws.set_footer("&L本機研究回測&R第 &P 頁，共 &N 頁")
    header_row, data_row = 6, 7

    def title(ws: Any, text: str, subtitle: str, last_column: int) -> None:
        ws.merge_range(1, 0, 1, last_column, text, formats["title"])
        ws.set_row(1, 30)
        ws.merge_range(2, 0, 3, last_column, subtitle, formats["subtitle"])
        ws.set_row(2, 23)
        ws.set_row(3, 23)

    def write_value(ws: Any, row: int, col: int, value: Any, fmt: Any) -> None:
        if value is None:
            ws.write_blank(row, col, None, fmt)
        elif isinstance(value, bool):
            ws.write_boolean(row, col, value, fmt)
        elif isinstance(value, (int, float)):
            ws.write_number(row, col, value, fmt)
        else:
            ws.write_string(row, col, str(value), fmt)

    def numeric_format(field: str, *, direction: bool = False) -> Any:
        if field in (DIRECTION_PCT if direction else SUMMARY_PCT):
            return formats["percent"]
        if field in (DIRECTION_INT if direction else SUMMARY_INT):
            return formats["int"]
        if field in (DIRECTION_MONEY if direction else SUMMARY_MONEY):
            return formats["money"]
        if field in (DIRECTION_DECIMAL if direction else SUMMARY_DECIMAL):
            return formats["decimal"]
        if not direction and field in SUMMARY_BOOL:
            return formats["bool"]
        return formats["text"]

    def parameter_format(field: str) -> Any:
        if field in CONFIG_BOOL:
            return formats["bool"]
        if field == "initial_cash":
            return formats["money"]
        if field in CONFIG_PERCENT:
            return formats["config_percent"]
        if field in CONFIG_SAR_PERCENT:
            return formats["sar_percent"]
        if field in CONFIG_INT:
            return formats["int"]
        return formats["decimal"]

    def add_table(ws: Any, name: str, headers: list[str], count: int, *, height: float = 62) -> None:
        if not count:
            raise RuntimeError("報表不能建立空資料表。")
        ws.set_row(header_row, height)
        ws.add_table(header_row, 0, header_row + count, len(headers) - 1, {
            "name": name, "style": "Table Style Medium 2", "autofilter": True,
            "columns": [{"header": text, "header_format": formats["header"]} for text in headers],
        })
        ws.freeze_panes(data_row, 1)
        ws.repeat_rows(header_row)
        ws.print_area(1, 0, header_row + count, len(headers) - 1)

    def signed(ws: Any, first: int, last: int, column: int) -> None:
        ws.conditional_format(first, column, last, column, {"type": "cell", "criteria": ">", "value": 0, "format": formats["positive"]})
        ws.conditional_format(first, column, last, column, {"type": "cell", "criteria": "<", "value": 0, "format": formats["negative"]})

    try:
        # Authoritative result table: every field from every Full/OOS row.
        ws = sheets["結果明細"]
        detail_note = "完整交易區間，各策略使用相同參數、獨立本金。"
        if has_tail:
            detail_note += f"尾段為主要交易期最後 {float(metadata['oos_ratio']):.1%} 的獨立資金重跑。"
        title(ws, "回測結果明細", detail_note, len(SUMMARY_FIELDS) - 1)
        detail_rows: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}
        for offset, row in enumerate(results):
            r = data_row + offset
            detail_rows[(row["strategy"], row["sample"])] = (r, row)
            for col, field in enumerate(SUMMARY_FIELDS):
                write_value(ws, r, col, row[field], numeric_format(field))
        add_table(ws, "AllResultDetails", [f"{SUMMARY_LABELS[field]}\n{field}" for field in SUMMARY_FIELDS], len(results), height=78)
        for col, field in enumerate(SUMMARY_FIELDS):
            ws.set_column(col, col, 34 if field == "strategy" else 27 if len(field) > 25 else 24 if field in SUMMARY_TEXT else 22, numeric_format(field))
            if field in ("total_return_pct", "annualized_return_pct", "realized_pnl", "unrealized_pnl"):
                signed(ws, data_row, data_row + len(results) - 1, col)

        # Overview: all numeric values link to detail and include cached values.
        ws = sheets["回測總覽"]
        title(ws, f"{metadata.get('symbol', 'BTC/USDT')} 15 分鐘回測總覽", f"{len(catalog)}組使用完全相同的共用設定；每組本金${config['initial_cash']:,.0f}，每筆可用現金{config['trade_cash_fraction']:.1%}，進場費另扣。參數變更須重新執行程式。", len(overview_columns) - 1)
        for offset, item in enumerate(catalog):
            r = data_row + offset
            for col, (label, sample, field) in enumerate(overview_columns):
                if sample is None:
                    write_value(ws, r, col, item[field], formats["bool"] if field in SUMMARY_BOOL else formats["text"])
                else:
                    detail_row, raw = detail_rows[(item["strategy"], sample)]
                    ref = xl_rowcol_to_cell(detail_row, SUMMARY_FIELDS.index(field), True, True)
                    if raw[field] is None:
                        ws.write_blank(r, col, None, numeric_format(field))
                    else:
                        ws.write_formula(r, col, f"='結果明細'!{ref}", numeric_format(field), raw[field])
        overview_headers = [SUMMARY_LABELS.get(field, label) if sample is None else label for label, sample, field in overview_columns]
        add_table(ws, "StrategyOverview", overview_headers, len(catalog), height=56)
        for col, (_, sample, field) in enumerate(overview_columns):
            ws.set_column(col, col, 35 if col == 0 else 16 if col in (1, 3) else 10 if col == 4 else 24 if col == 2 else 19, numeric_format(field) if sample else formats["text"])
            if field in ("total_return_pct", "realized_pnl", "unrealized_pnl"):
                signed(ws, data_row, data_row + len(catalog) - 1, col)
        first_excel, last_excel = data_row + 1, data_row + len(catalog)
        full = [detail_rows[(item["strategy"], "full")][1] for item in catalog]
        for col, label in ((0, "等權平均勝率"), (2, "等權平均報酬"), (4, "正報酬組數"), (6, "策略數")):
            ws.write_string(4, col, label, formats["text"])
        ws.write_formula(4, 1, f"=AVERAGE(H{first_excel}:H{last_excel})", formats["percent"], sum(row["win_rate_pct"] for row in full) / len(full))
        ws.write_formula(4, 3, f"=AVERAGE(G{first_excel}:G{last_excel})", formats["percent"], sum(row["total_return_pct"] for row in full) / len(full))
        ws.write_formula(4, 5, f'=COUNTIF(G{first_excel}:G{last_excel},">0")', formats["int"], sum(row["total_return_pct"] > 0 for row in full))
        ws.write_number(4, 7, len(catalog), formats["int"])

        ws = sheets["策略定義"]
        description = "B 為兩至四個指標的全部交集，C 加上量能確認，D 再加上市況確認。CCI 為共用進場濾網。"
        if metadata.get("strategy_catalog_version") is None:
            description = "歷史版包含 A 單指標、B 多指標、C 加量能與 D 加市況。"
        title(ws, f"{len(catalog)}組策略定義", description, 4)
        catalog_fields = ("strategy", "layer", "components", "volume_filter", "regime_filter")
        for offset, row in enumerate(catalog):
            for col, field in enumerate(catalog_fields):
                write_value(ws, data_row + offset, col, row[field], formats["bool"] if field in SUMMARY_BOOL else formats["text"])
        add_table(ws, "StrategyDefinitions", [SUMMARY_LABELS[field] for field in catalog_fields], len(catalog), height=38)
        ws.set_column(0, 0, 38)
        ws.set_column(1, 1, 10)
        ws.set_column(2, 2, 32)
        ws.set_column(3, 4, 18)

        ws = sheets["設定與假設"]
        title(ws, "本次實際共用設定與假設", "以下為這次已執行回測的設定快照。39個有效設定均一致套用所有選定策略；移除的未使用項目不會出現在設定表。", 3)
        ws.set_column(0, 0, 30)
        ws.set_column(1, 1, 39)
        ws.set_column(2, 2, 30)
        ws.set_column(3, 3, 65)
        for col, label in enumerate(("項目", "程式欄位／背景", "共用值", "說明／單位")):
            ws.write_string(header_row, col, label, formats["header"])
        ws.set_row(header_row, 34)
        contexts = [
            ("交易商品", "symbol", metadata.get("symbol", "BTC/USDT"), "15 分鐘 K 線；各策略各自獨立本金"),
            ("資料開始", "data_start", _timestamp(metadata.get("data_start")), "包含指標暖機歷史"),
            ("資料最後一根", "data_end", _timestamp(metadata.get("data_end")), "原資料時間戳"),
            ("交易開始", "trading_start", _timestamp(metadata.get("trading_start")), "包含此時間點"),
            ("交易結束（不含）", "trading_end_exclusive", _timestamp(metadata.get("trading_end_exclusive")), "排他上界；期末未平倉按最後收盤估值"),
            *([("尾段比較開始", "out_of_sample_start", _timestamp(metadata.get("out_of_sample_start")), "與完整期重疊，已曾用於研究；不稱未見資料驗證")] if has_tail else []),
            ("執行時間", "run_timestamp_utc", _timestamp(metadata.get("run_timestamp_utc")), "台灣時間"),
            ("資料K線根數", "bars", metadata.get("bars"), "包含指標歷史與交易期"),
            ("交易K線根數", "trade_bars", metadata.get("trade_bars"), "只計主要交易期"),
            ("全部策略參數一致", "unique_config_count", True, f"{len(catalog)}組共用同一份共用設定，沒有策略專屬覆寫"),
            ("參數優先順序", "precedence", "啟動參數優先", "共用Config經明確啟動參數覆寫後，一致套用全部策略"),
            ("原始資料檔", "data_file", Path(str(metadata.get("data_file", ""))).name, "資料檔與交付程式一併保存"),
            ("原始資料SHA256", "data_sha256", metadata.get("data_sha256", "未記錄"), "資料完整性識別；不會因Excel匯出而修改資料"),
        ]
        for offset, row in enumerate(contexts):
            r = data_row + offset
            ws.set_row(r, 42 if offset in (4, 5, 9, 10, 11, 12) else 28)
            for col, item in enumerate(row):
                write_value(ws, r, col, item, formats["wrap"] if isinstance(item, str) else formats["bool"] if isinstance(item, bool) else formats["int"])
        config_start = data_row + len(contexts) + 2
        ws.merge_range(config_start - 1, 0, config_start - 1, 3, "39個實際有效共用參數", formats["header"])
        for offset, field in enumerate(config_fields):
            r = config_start + offset
            label, unit = CONFIG_LABELS[field]
            ws.write_string(r, 0, label, formats["wrap"])
            ws.write_string(r, 1, field, formats["wrap"])
            write_value(ws, r, 2, config[field], parameter_format(field))
            ws.write_string(r, 3, unit, formats["wrap"])
            ws.set_row(r, 34)
        notes_start = config_start + len(config_fields) + 2
        notes = [
            (f"條件由未成立首次轉為成立時，可在下一根開盤進場。每次成交後，該策略多空共用 "
             f"{metadata['entry_cooldown_bars']} 根 K 線的冷卻期。"
             if metadata.get("entry_trigger") == "condition_rising_edge"
             else "歷史版採每根已完成 K 線符合條件，即可在下一根開盤新增獨立倉位。"),
            f"每次開倉使用當下可用現金的{config['trade_cash_fraction']:.1%}，進場費另扣。已鎖定本金與浮盈不算可用現金；同開盤先結算舊倉，再依序處理多單及空單。",
            f"每筆停損{config['max_stop_loss_pct']:.1%}、停利{config['take_profit_pct']:.1%}，以實際進場價計算並全數平倉；門檻為扣除出場費及滑價之前。跳空可能超過名義停損。",
            "前一根判定市況，本根收盤確認指標、量能與方向，下一根開盤成交。D禁止risk背景的新多空倉，但市況改變不會平掉既有倉位。",
            "risk是未歸入牛／熊／盤整的剩餘背景，不等同熊市或真實風險分數。盤整以MFI位於熊牛門檻之間判斷；小波動範圍用於牛市分類。",
            "CCI使用HLC3與同一視窗的平均絕對偏差；多空門檻按狀態判斷。SAR 是所選組合的進場指標之一。",
            "完整回測從初始資金及零持倉開始。",
            *(["尾段與完整回測各自從初始資金及零持倉開始，日期彼此重疊。"] if has_tail else []),
            "勝率只計已平倉的淨損益；期末未平倉不強制平倉，按最後收盤估值。未平損益已扣已付進場費，不預扣假設未來的出場費。",
            "各組為獨立帳戶的比較，不能把各策略報酬率直接相加。空單使用現貨OHLCV的全額本金保留模型，未包含資金費率、借貸、清算及交易所實際保證金規則。",
            "多空與資金表的平均持倉及本金依每根 15 分鐘收盤快照計算。多空可能同時持有；重複訊號和相似策略使交易筆數不等於獨立樣本數。",
            "資料來源：本次summary.csv、strategy_catalog.csv、run_metadata.json、strategy_configs.csv及direction_diagnostics.csv。逐筆交易、未平倉與逐根 15 分鐘權益保存在輸出資料夾的CSV。",
            "本交付版僅替換Excel輸出工具；交易、指標、資金及出場計算與已驗證桌面版一致。Excel內修改數值不會重新執行回測。",
        ]
        for offset, note in enumerate(notes):
            r = notes_start + offset
            ws.merge_range(r, 0, r, 3, note, formats["note"])
            ws.set_row(r, 44 if len(note) > 70 else 34)
        ws.freeze_panes(data_row, 2)
        ws.repeat_rows(header_row)
        ws.print_area(1, 0, notes_start + len(notes) - 1, 3)

        ws = sheets["多空與資金"]
        title(ws, "多空損益與資金使用明細", "每個策略、每個樣本分別列出long與short。平均本金依實際每根 15 分鐘快照計算；本金快照總和不是期末本金。多空總淨損益已核對至期末權益減初始資金。", len(DIRECTION_FIELDS) - 1)
        for offset, row in enumerate(directions):
            for col, field in enumerate(DIRECTION_FIELDS):
                write_value(ws, data_row + offset, col, row[field], numeric_format(field, direction=True))
        add_table(ws, "DirectionAndCapital", [f"{DIRECTION_LABELS[field]}\n{field}" for field in DIRECTION_FIELDS], len(directions), height=78)
        for col, field in enumerate(DIRECTION_FIELDS):
            ws.set_column(col, col, 36 if field == "strategy" else 13 if field in DIRECTION_TEXT else 26 if len(field) > 22 else 23, numeric_format(field, direction=True))
            if field in ("net_realized_pnl", "net_unrealized_pnl", "total_net_pnl"):
                signed(ws, data_row, data_row + len(directions) - 1, col)

        ws = sheets["各策略參數"]
        title(ws, "各策略實際共用參數核對表", f"每列是相同共用Config的實際值。{len(catalog)}組均使用一致的共用設定；所有值已與run_metadata.json及strategy_configs.csv逐一核對。TRUE為啟用，FALSE為停用。", len(config_fields) + 1)
        by_parameter = {r["strategy"]: r for r in parameter_rows}
        for offset, item in enumerate(catalog):
            r = data_row + offset
            ws.write_string(r, 0, item["strategy"], formats["text"])
            ws.write_string(r, 1, "共用設定", formats["text"])
            for index, field in enumerate(config_fields, start=2):
                raw = by_parameter[item["strategy"]][field]
                typed = _boolean(raw, field) if field in CONFIG_BOOL else _number(raw, field, integer=field in CONFIG_INT)
                write_value(ws, r, index, typed, parameter_format(field))
        parameter_headers = ["策略", "參數來源"] + [f"{CONFIG_LABELS[field][0]}\n{field}" for field in config_fields]
        add_table(ws, "ActualSharedParameters", parameter_headers, len(catalog), height=80)
        ws.freeze_panes(data_row, 2)
        ws.set_column(0, 0, 36)
        ws.set_column(1, 1, 16)
        for index, field in enumerate(config_fields, start=2):
            ws.set_column(index, index, 35 if len(field) > 27 else 29 if len(field) > 20 else 24, parameter_format(field))

        if rolling_inputs is not None:
            rolling_metadata, rolling_summary, folds = rolling_inputs
            ws = sheets["滾動測試總覽"]
            title(ws, "回溯滾動選策略與同期買入持有", "金額單位為USDT。以下數字由本次實際滾動交易結果產生。主回測與滾動的期間及期末平倉規則不同。", 3)
            ws.set_column(0, 0, 30)
            ws.set_column(1, 2, 25)
            ws.set_column(3, 3, 27)
            metric_specs = [
                ("初始資金", "initial_equity", "money", "USDT"),
                ("期末權益", "final_equity", "money", "USDT"),
                ("淨損益", "net_pnl", "money", "USDT，已扣交易成本"),
                ("總報酬", "total_return_pct", "percent", "%"),
                ("年化報酬", "annualized_return_pct", "percent", "%"),
                ("最大回撤", "max_drawdown_pct", "percent", "%"),
                ("年化Sharpe", "sharpe_bar_annualized", "decimal", "15 分鐘報酬年化"),
                ("已平倉筆數", "closed_trades", "int", "筆"),
                ("手續費", "fees", "money", "USDT，進場及出場"),
                ("滑價成本", "slippage_cost", "money", "USDT"),
                ("交易成本合計", "total_transaction_cost", "money", "USDT，手續費加滑價"),
                ("成本前損益", "gross_before_costs", "money", "USDT"),
                ("已平倉勝率", "win_rate_pct", "percent", "%"),
                ("在場時間", "time_in_market_pct", "percent", "%"),
                ("測試期末強制平倉數", "boundary_liquidations", "int", "筆"),
                ("測試期末未平倉數", "open_positions", "int", "筆"),
            ]
            for offset, (label, field, kind, unit) in enumerate(metric_specs):
                r = data_row + offset
                ws.write_string(r, 0, label, formats["text"])
                for col, key in ((1, "walk_forward"), (2, "buy_and_hold")):
                    value = rolling_summary[key].get(field)
                    if value is None:
                        ws.write_string(r, col, "n.a.", formats["report_missing"])
                    else:
                        fmt = formats["report_money"] if kind == "money" else formats["report_percent"] if kind == "percent" else formats[kind]
                        write_value(ws, r, col, value / 100 if kind == "percent" else value, fmt)
                ws.write_string(r, 3, unit, formats["report_unit"])
            add_table(ws, "WalkForwardSummary", ["指標", "回溯滾動選策略", "同期買入持有", "單位與範圍"], len(metric_specs), height=30)
            r = data_row + len(metric_specs) + 2
            ws.merge_range(r, 0, r, 3, "滾動方式與測試期間", formats["header"])
            method_rows = [
                ("訓練月數", rolling_metadata["train_months"], "int"),
                ("測試月數", rolling_metadata["test_months"], "int"),
                ("最低訓練平倉筆數", rolling_metadata["min_closed_trades"], "int"),
                ("候選策略數", rolling_metadata["candidate_count"], "int"),
                ("測試輪數", rolling_metadata["fold_count"], "int"),
                ("測試K線根數", rolling_metadata["test_bars"], "int"),
                ("測試開始（台灣時間）", rolling_metadata["test_start"], "date"),
                ("測試結束（台灣時間，不含）", rolling_metadata["test_end_exclusive"], "date"),
            ]
            for label, value, kind in method_rows:
                r += 1
                ws.write_string(r, 0, label, formats["wrap"])
                if kind == "date":
                    ws.write_datetime(r, 1, _taipei_datetime(value), formats["report_date"])
                else:
                    write_value(ws, r, 1, value, formats[kind])
                ws.set_row(r, 30)
            notes = [
                "每輪僅依前段訓練結果選一組策略：先比較扣成本後的年化Sharpe，再比較訓練報酬，最後以策略名稱排序。無合格策略時持有現金。",
                "39個共用設定固定，只有選中的策略改變。訓練各自重設初始資金，測試資金連續承接。每輪訓練及測試結束均按末根收盤強制平倉，照實收取手續費與滑價。",
                "這是回溯滾動選策略。共用參數及研究方式曾參考這批歷史資料，不能解讀為完全未見資料的驗證。",
                "同期買入持有使用相同測試起訖、初始資金、進出場費用及滑價，並在測試終點平倉。",
                "成本以完整精度加總，各金額分別顯示至小數點後2位，因此畫面上分項相加可能與合計相差0.01 USDT。",
            ]
            for note in notes:
                r += 1
                ws.merge_range(r, 0, r, 3, note, formats["note"])
                ws.set_row(r, 48)
            ws.print_area(1, 0, r, 3)

            ws = sheets["滾動分輪"]
            title(ws, f"{len(folds)}輪滾動訓練與測試明細", "日期均為台灣時間，結束時間不含。各輪測試資金承接上輪期末權益，策略名稱完整保留。", 7)
            columns = [
                ("輪次", "fold", "int"),
                ("選中策略", "selected_strategy", "text"),
                ("訓練開始", "train_start", "date"),
                ("訓練結束（不含）", "train_end_exclusive", "date"),
                ("測試開始", "test_start", "date"),
                ("測試結束（不含）", "test_end_exclusive", "date"),
                ("訓練Sharpe", "train_sharpe", "decimal"),
                ("訓練報酬", "train_return_pct", "percent"),
                ("訓練已平倉筆數", "train_closed_trades", "int"),
                ("合格候選數", "eligible_candidates", "int"),
                ("測試期初資金", "initial_equity", "money"),
                ("測試期末權益", "final_equity", "money"),
                ("測試報酬", "test_return_pct", "percent"),
                ("測試已平倉筆數", "test_closed_trades", "int"),
                ("期末強制平倉數", "test_boundary_liquidations", "int"),
                ("測試手續費", "test_fees", "money"),
            ]
            for offset, fold in enumerate(folds):
                for col, (_, field, kind) in enumerate(columns):
                    value = fold[field]
                    if kind == "date":
                        ws.write_datetime(data_row + offset, col, _taipei_datetime(value), formats["report_date"])
                    else:
                        fmt = formats["report_money"] if kind == "money" else formats["report_percent"] if kind == "percent" else formats[kind]
                        write_value(ws, data_row + offset, col, value / 100 if kind == "percent" and value is not None else value, fmt)
            add_table(ws, "WalkForwardFolds", [col[0] for col in columns], len(folds), height=42)
            ws.set_column(0, 0, 8)
            ws.set_column(1, 1, 46)
            ws.set_column(2, 5, 23)
            ws.set_column(6, 9, 18)
            ws.set_column(10, 11, 21)
            ws.set_column(12, 15, 21)
            ws.freeze_panes(data_row, 2)
            signed(ws, data_row, data_row + len(folds) - 1, 12)

        if report_metrics is not None:
            ws = sheets["報告摘要"]
            title(ws, "報告數據摘要", "依本次實際執行結果彙整。完整期、尾段比較與回溯滾動的期間及統計範圍不同，應分別解讀。", 3)
            ws.set_column(0, 0, 29)
            ws.set_column(1, 1, 42)
            ws.set_column(2, 2, 25)
            ws.set_column(3, 3, 18)
            overview_rows = report_metrics["overview_rows"]
            if not overview_rows:
                raise RuntimeError("報告摘要沒有可匯出的資料。")
            for offset, item in enumerate(overview_rows):
                r = data_row + offset
                ws.write_string(r, 0, str(item.get("period", "")), formats["wrap"])
                ws.write_string(r, 1, str(item.get("metric", "")), formats["wrap"])
                value, unit = item.get("value"), str(item.get("unit", ""))
                if value is None:
                    ws.write_string(r, 2, "n.a.", formats["report_missing"])
                elif unit == "%":
                    write_value(ws, r, 2, _number(value, "report_overview/value") / 100, formats["report_percent"])
                elif unit.upper().startswith(("USDT",)) or unit == "$":
                    write_value(ws, r, 2, _number(value, "report_overview/value"), formats["report_money"])
                else:
                    fmt = formats["int"] if unit in {"筆", "組", "根", "輪", "月", "count"} else formats["decimal"] if isinstance(value, (int, float)) else formats["text"]
                    write_value(ws, r, 2, value, fmt)
                if unit:
                    ws.write_string(r, 3, unit, formats["report_unit"])
                else:
                    ws.write_blank(r, 3, None, formats["report_unit"])
                ws.set_row(r, 30)
            add_table(ws, "ReportMetricSummary", ["統計範圍", "指標", "本次結果", "單位"], len(overview_rows), height=30)
        wb.close()
    except Exception:
        # close may itself fail, e.g. an open/locked destination. Preserve the
        # original exception and let the launcher report its source directory.
        try:
            wb.close()
        except Exception:
            pass
        raise


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="從回測CSV/JSON匯出可攜版Excel報表")
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--output-path", type=Path, required=True)
    args = parser.parse_args()
    build_excel_report(args.source_dir, args.output_path)
    print(f"Excel report written to: {args.output_path}")
