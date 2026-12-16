"""Trade statistics and the detailed Excel export for the complete backtest."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from excel_report import CONFIG_LABELS, DIRECTION_LABELS, SUMMARY_LABELS

TAIPEI = "Asia/Taipei"


def local_periods(times: pd.Series, frequency: str) -> pd.Series:
    return times.dt.tz_convert(TAIPEI).dt.tz_localize(None).dt.to_period(frequency).astype(str)


def period_rows(trades: pd.DataFrame, equity: pd.DataFrame, initial_cash: float,
                frequency: str) -> list[dict[str, Any]]:
    """Group closes by local exit date and carry marked equity across periods."""
    marked = equity[["timestamp", "equity", "long_entries_count", "short_entries_count"]].copy()
    marked["period"] = local_periods(marked.timestamp, frequency)
    group = marked.groupby("period", sort=True)
    frame = group.equity.last().rename("ending_equity").to_frame()
    frame["initial_equity"] = frame.ending_equity.shift(fill_value=initial_cash)
    frame["net_return_pct"] = (frame.ending_equity / frame.initial_equity - 1) * 100
    frame["bars"] = group.size()
    for side in ("long", "short"):
        cumulative = group[f"{side}_entries_count"].last()
        frame[f"{side}_entries"] = cumulative.diff().fillna(cumulative).astype(int)

    closed = trades[["position_id", "net_pnl", "side", "entry_fee", "exit_fee"]].copy()
    closed["period"] = local_periods(pd.to_datetime(trades.exit_time, utc=True), frequency)
    closed["wins"] = closed.net_pnl.gt(0)
    closed["long_closed"] = closed.side.eq("long")
    closed["short_closed"] = closed.side.eq("short")
    closed["fees"] = closed.entry_fee + closed.exit_fee
    stats = closed.groupby("period").agg(
        closed=("position_id", "size"), wins=("wins", "sum"),
        long_closed=("long_closed", "sum"), short_closed=("short_closed", "sum"),
        closed_net_pnl=("net_pnl", "sum"), fees_on_closed_lots=("fees", "sum"),
    ).reindex(frame.index)
    for name in ("closed", "wins", "long_closed", "short_closed"):
        frame[name] = stats[name].fillna(0).astype(int)
    for name in ("closed_net_pnl", "fees_on_closed_lots"):
        frame[name] = stats[name].astype(float).fillna(0)
    frame["win_rate_pct"] = frame.wins.div(frame.closed.replace(0, np.nan)) * 100
    peak = group.equity.cummax()
    starting = marked.period.map(frame.initial_equity)
    marked["drawdown"] = (marked.equity / np.maximum(peak, starting) - 1) * 100
    frame["max_drawdown_pct"] = marked.groupby("period").drawdown.min()
    return frame.reset_index().to_dict("records")


def describe_trade_results(trades: pd.DataFrame, equity: pd.DataFrame, summary: dict[str, Any],
                           config: Any) -> dict[str, Any]:
    """Describe the lots produced by the engine without simulating them again."""
    sid = summary["strategy"]
    open_lots = equity.attrs["open_positions"]
    fees = float(trades.entry_fee.sum() + trades.exit_fee.sum() + open_lots.entry_fee.sum())
    slippage = 0.0
    for lots in (trades, open_lots):
        direction = np.where(lots.side.eq("long"), 1.0, -1.0)
        reference = lots.entry_price / (1 + direction * config.slippage_rate)
        slippage += float((lots.quantity * (reference - lots.entry_price).abs()).sum())
    direction = np.where(trades.side.eq("long"), 1.0, -1.0)
    reference = trades.exit_price / (1 - direction * config.slippage_rate)
    slippage += float((trades.quantity * (reference - trades.exit_price).abs()).sum())
    metrics = {
        **summary,
        "winning_trades": int(trades.net_pnl.gt(0).sum()),
        "losing_trades": int(trades.net_pnl.lt(0).sum()),
        "breakeven_trades": int(trades.net_pnl.eq(0).sum()),
        "liquidations": int(trades.exit_reason.eq("liquidation").sum()),
        "mean_entry_leverage": float(pd.concat([trades.leverage, open_lots.leverage]).mean()),
        "paid_fees": fees,
        "estimated_slippage": slippage,
        "total_costs": fees + slippage,
        "holding_hours_median": float(trades.holding_hours.median()) if len(trades) else None,
        "holding_hours_p90": float(trades.holding_hours.quantile(0.9)) if len(trades) else None,
        "both_directions_pct": float((equity.long_position_count.gt(0)
                                       & equity.short_position_count.gt(0)).mean() * 100),
        "best_closed_pnl": float(trades.net_pnl.max()) if len(trades) else None,
        "worst_closed_pnl": float(trades.net_pnl.min()) if len(trades) else None,
    }
    exits = []
    for (side, reason), group in trades.groupby(["side", "exit_reason"]):
        exits.append({
            "strategy": sid, "side": side, "reason": reason, "closed": len(group),
            "wins": int(group.net_pnl.gt(0).sum()), "win_rate_pct": float(group.net_pnl.gt(0).mean() * 100),
            "net_pnl": float(group.net_pnl.sum()), "gross_pnl": float(group.gross_pnl.sum()),
            "fees": float(group.entry_fee.sum() + group.exit_fee.sum()),
            "mean_holding_hours": float(group.holding_hours.mean()),
        })
    regimes = []
    for (side, regime), group in trades.groupby(["side", "entry_regime"]):
        regimes.append({
            "strategy": sid, "side": side, "regime": regime, "closed": len(group),
            "wins": int(group.net_pnl.gt(0).sum()), "net_pnl": float(group.net_pnl.sum()),
            "win_rate_pct": float(group.net_pnl.gt(0).mean() * 100),
        })
    periods = {key: [{"strategy": sid, **row} for row in period_rows(trades, equity, config.initial_cash, freq)]
               for key, freq in (("months", "M"), ("years", "Y"))}
    for bucket in (exits, regimes, *periods.values()):
        if sum(row["closed"] for row in bucket) != summary["round_trips"]:
            raise RuntimeError(f"{sid} 的詳細平倉筆數無法核對。")
    return {"full": metrics, **periods, "exits": exits, "regimes": regimes}


def _columns(keys, labels, *, currency=(), decimal=(), percentages=()):
    fields = []
    for key in keys.split():
        title = labels.get(key, key)
        if key in {"strategy", "layer", "components", "volume_filter", "regime_filter", "side",
                   "reason", "regime", "period", "description", "field", "value"}:
            kind = "text"
        elif key.endswith("_pct") or key in percentages:
            kind = "percent"
        elif key in currency:
            kind = "money"
        elif key in decimal:
            kind = "decimal"
        else:
            kind = "int"
        width = {"strategy": 37, "layer": 9, "components": 26, "description": 40,
                 "field": 40, "value": 20}.get(key, max(13, len(title) * 2 + 4))
        fields.append((key, title, kind, width))
    return fields


EXTRA_LABELS = {
    "winning_trades": "獲利平倉", "losing_trades": "虧損平倉", "breakeven_trades": "打平平倉",
    "liquidations": "模擬強平筆數", "mean_entry_leverage": "平均開倉槓桿倍數", "paid_fees": "手續費", "estimated_slippage": "估算滑價", "total_costs": "手續費與滑價",
    "holding_hours_median": "持倉中位數（小時）", "holding_hours_p90": "持倉第90百分位（小時）",
    "both_directions_pct": "多空同持比例", "best_closed_pnl": "單筆最高獲利", "worst_closed_pnl": "單筆最大虧損",
}
MAIN_KEYS = ("strategy layer total_return_pct win_rate_pct round_trips long_round_trips short_round_trips "
             "entries_count long_entries_count short_entries_count open_positions max_drawdown_pct "
             "final_equity profit_factor total_costs")
MAIN_LABELS = {**SUMMARY_LABELS, **EXTRA_LABELS, "round_trips": "交易次數（平倉）"}
MAIN_MONEY = {"final_equity", "total_costs", "initial_equity", "final_cash", "realized_pnl", "unrealized_pnl",
              "paid_fees", "estimated_slippage", "best_closed_pnl", "worst_closed_pnl", "short_collateral"}
MAIN_DECIMAL = {"profit_factor", "sharpe_bar_annualized", "holding_hours_median", "holding_hours_p90", "mean_entry_leverage"}
VALUE_LABELS = {"long": "做多", "short": "做空", "hard_stop": "固定停損", "fixed_take_profit": "固定停利",
                "bull": "牛市", "bear": "熊市", "choppy": "盤整", "risk": "風險背景", "liquidation": "模擬強平"}
PERIOD_LABELS = {"strategy": "策略", "net_return_pct": "區間淨報酬", "win_rate_pct": "平倉勝率",
                 "closed": "平倉筆數", "wins": "獲利平倉", "long_closed": "多單平倉", "short_closed": "空單平倉",
                 "long_entries": "新開多單", "short_entries": "新開空單", "initial_equity": "期初權益",
                 "ending_equity": "期末權益", "closed_net_pnl": "平倉淨損益",
                 "fees_on_closed_lots": "平倉單全程手續費", "max_drawdown_pct": "區間最大回撤", "bars": "K 線根數"}


def build_trade_workbook(output_path: Path, metadata: dict[str, Any],
                         descriptions: list[dict[str, Any]], directions: list[dict[str, Any]]) -> None:
    """Export the complete-period 8-sheet trade workbook with the bundled writer."""
    import xlsxwriter
    from xlsxwriter.utility import xl_col_to_name

    ordered = sorted(descriptions, key=lambda item: (-item["full"]["win_rate_pct"],
                                                       -item["full"]["total_return_pct"],
                                                       item["full"]["strategy"]))
    full = [item["full"] for item in ordered]
    if {item["strategy"] for item in full} != {row["strategy"] for row in directions}:
        raise RuntimeError("回測策略與多空明細不一致。")

    start = pd.Timestamp(metadata["trading_start"]).tz_convert(TAIPEI).strftime("%Y/%m/%d %H:%M")
    end = pd.Timestamp(metadata["trading_end_exclusive"]).tz_convert(TAIPEI).strftime("%Y/%m/%d %H:%M")
    base = {"font_name": "Microsoft JhengHei", "font_size": 10, "valign": "vcenter"}
    with xlsxwriter.Workbook(str(output_path), {"strings_to_formulas": False, "strings_to_urls": False}) as book:
        fmt = {
            "text": book.add_format(base),
            "int": book.add_format({**base, "num_format": "#,##0"}),
            "percent": book.add_format({**base, "num_format": "0.00%;[Red]-0.00%;0.00%"}),
            "money": book.add_format({**base, "num_format": "#,##0.00;[Red]-#,##0.00;0.00"}),
            "decimal": book.add_format({**base, "num_format": "0.00"}),
            "title": book.add_format({**base, "font_size": 15, "bold": True, "font_color": "#086D67"}),
            "header": book.add_format({**base, "bg_color": "#E4EEF3", "bold": True}),
            "note": book.add_format({**base, "text_wrap": True}),
        }

        def make_sheet(name: str, title: str):
            sheet = book.add_worksheet(name)
            sheet.hide_gridlines(2)
            sheet.set_column(0, 0, 2)
            sheet.set_default_row(18)
            sheet.set_row(1, 27)
            sheet.write_string(1, 1, title, fmt["title"])
            sheet.set_landscape()
            sheet.fit_to_pages(1, 0)
            return sheet

        def write_value(sheet, row, col, key, value, kind):
            if value is None or (isinstance(value, (float, np.floating)) and not np.isfinite(value)):
                sheet.write_blank(row, col, None, fmt[kind])
            elif isinstance(value, (bool, np.bool_)):
                sheet.write_string(row, col, "啟用" if value else "停用", fmt[kind])
            elif isinstance(value, str):
                sheet.write_string(row, col, VALUE_LABELS.get(value, value), fmt[kind])
            else:
                sheet.write_number(row, col, value / 100 if kind == "percent" and key.endswith("_pct") else value, fmt[kind])

        def table(sheet, fields, rows, header=4, links=False):
            if rows:
                sheet.add_table(header, 1, header + len(rows), len(fields), {
                    "style": "Table Style Light 9",
                    "columns": [{"header": field[1], "header_format": fmt["header"]} for field in fields],
                })
            else:
                sheet.write_row(header, 1, [field[1] for field in fields], fmt["header"])
            sheet.freeze_panes(header + 1, 1)
            sheet.repeat_rows(header)
            for column, (key, _, kind, width) in enumerate(fields, 1):
                sheet.set_column(column, column, width, fmt[kind])
                for index, record in enumerate(rows):
                    value = record.get(key)
                    if links and kind != "text" and value is not None and np.isfinite(value):
                        ref = xl_col_to_name(column)
                        cached = value / 100 if kind == "percent" else value
                        sheet.write_formula(header + 1 + index, column, f"='策略明細'!{ref}{index + 6}",
                                            fmt[kind], cached)
                    else:
                        write_value(sheet, header + 1 + index, column, key, value, kind)

        overview = make_sheet("回測總覽", f"{metadata['symbol']} 15 分鐘｜{len(full)} 組回測總覽")
        overview.merge_range("B4:P4", f"台灣時間 {start} 至 {end} 最後收盤。各策略共用參數、各自使用獨立本金。", fmt["note"])
        overview.merge_range("B8:P8", "依全期勝率排序。分列開倉和平倉，金額為 USDT。", fmt["note"])
        main_fields = _columns(MAIN_KEYS, MAIN_LABELS, currency=MAIN_MONEY, decimal=MAIN_DECIMAL)
        table(overview, main_fields, full, header=9, links=True)
        last = len(full) + 5
        for col, label, expression, cached, kind in [
            (1, "平均勝率", f"=AVERAGE('策略明細'!E6:E{last})", np.mean([r["win_rate_pct"] for r in full]) / 100, "percent"),
            (3, "平均淨報酬", f"=AVERAGE('策略明細'!D6:D{last})", np.mean([r["total_return_pct"] for r in full]) / 100, "percent"),
            (5, "正報酬策略", f'=COUNTIF(\'策略明細\'!D6:D{last},">0")', sum(r["total_return_pct"] > 0 for r in full), "int"),
            (7, "平倉筆數合計", f"=SUM('策略明細'!F6:F{last})", sum(r["round_trips"] for r in full), "int"),
            (9, "期末未平倉合計", f"=SUM('策略明細'!L6:L{last})", sum(r["open_positions"] for r in full), "int"),
        ]:
            overview.write_string(5, col, label, fmt["header"])
            overview.write_formula(5, col + 1, expression, fmt[kind], float(cached))

        detail_fields = _columns(MAIN_KEYS + (
            " components volume_filter regime_filter annualized_return_pct sharpe_bar_annualized initial_equity final_cash "
            "realized_pnl unrealized_pnl winning_trades losing_trades breakeven_trades liquidations mean_entry_leverage paid_fees estimated_slippage "
            "time_in_market_pct both_directions_pct max_concurrent_positions open_long_positions open_short_positions "
            "long_entry_attempts short_entry_attempts long_entries_rejected_cash short_entries_rejected_cash "
            "holding_hours_median holding_hours_p90 best_closed_pnl worst_closed_pnl short_collateral"
        ), MAIN_LABELS, currency=MAIN_MONEY, decimal=MAIN_DECIMAL)
        table(make_sheet("策略明細", "各組全期交易與資金明細"), detail_fields, full)

        direction_fields = _columns(
            "strategy side entries_count closed_trades open_positions win_rate_pct gross_pnl closed_entry_fees exit_fees "
            "open_entry_fees net_realized_pnl net_unrealized_pnl total_net_pnl entry_attempts entries_rejected_cash "
            "mean_positions mean_locked_principal active_bars both_sides_bars both_sides_time_pct",
            DIRECTION_LABELS,
            currency={"gross_pnl", "closed_entry_fees", "exit_fees", "open_entry_fees", "net_realized_pnl",
                      "net_unrealized_pnl", "total_net_pnl", "mean_locked_principal"},
            decimal={"mean_positions"},
        )
        table(make_sheet("多空交易", "各組做多與做空的損益、倉位及成本"), direction_fields, directions)

        for key, tab, label in (("years", "逐年交易", "年度"), ("months", "逐月交易", "月份")):
            slab = [row for item in ordered for row in item[key]]
            fields = _columns("strategy period net_return_pct win_rate_pct closed wins long_closed short_closed "
                              "long_entries short_entries initial_equity ending_equity closed_net_pnl fees_on_closed_lots "
                              "max_drawdown_pct bars", {**PERIOD_LABELS, "period": label},
                              currency={"initial_equity", "ending_equity", "closed_net_pnl", "fees_on_closed_lots"})
            table(make_sheet(tab, f"{label}權益、報酬與多空交易"), fields, slab)

        common_labels = {"strategy": "策略", "side": "方向", "closed": "平倉次數", "wins": "獲利平倉",
                         "win_rate_pct": "勝率", "net_pnl": "淨損益"}
        exit_fields = _columns("strategy side reason closed wins win_rate_pct gross_pnl net_pnl fees mean_holding_hours",
                               {**common_labels, "reason": "出場原因", "gross_pnl": "毛損益", "fees": "手續費",
                                "mean_holding_hours": "平均持倉（小時）"},
                               currency={"gross_pnl", "net_pnl", "fees"}, decimal={"mean_holding_hours"})
        table(make_sheet("出場原因", "各組別按方向統計停利與停損"), exit_fields,
              [row for item in ordered for row in item["exits"]])
        regime_fields = _columns("strategy side regime closed wins win_rate_pct net_pnl",
                                 {**common_labels, "regime": "進場市況"}, currency={"net_pnl"})
        table(make_sheet("入場市況", "各組別在不同進場市況的平倉成果"), regime_fields,
              [row for item in ordered for row in item["regimes"]])

        settings = make_sheet("設定與口徑", "共用參數、資料範圍與統計口徑")
        config = metadata["config"]
        parameter_rows = [{"description": CONFIG_LABELS[field][0], "field": field, "value": value}
                          for field, value in config.items()]
        fields = _columns("description field value", {"description": "設定項目", "field": "程式欄位", "value": "回測值"})
        table(settings, fields, parameter_rows)
        for row, record in enumerate(parameter_rows, start=5):
            if record["field"] in {"fee_rate", "slippage_rate", "trade_cash_fraction", "psar_step", "psar_maximum",
                                    "max_stop_loss_pct", "take_profit_pct"}:
                write_value(settings, row, 3, record["field"], record["value"], "percent")
        settings.set_column("E:E", 24)
        settings.set_column("F:F", 88)
        settings.write_row("E5", ["項目", "定義"], fmt["header"])
        for row, (name, content) in enumerate([
            ("行情檔", Path(metadata["data_file"]).name),
            ("行情 SHA-256", metadata["data_sha256"]),
            ("資料開始（台灣）", pd.Timestamp(metadata["data_start"]).tz_convert(TAIPEI).strftime("%Y/%m/%d %H:%M")),
            ("交易區間（台灣）", f"{start} 至 {end} 最後收盤"),
            ("交易 K 線根數", metadata["trade_bars"]),
            ("進場觸發", "收盤條件由未成立轉為成立，於下一根開盤判斷是否可進場。"),
            ("進場冷卻", f"每次成功開倉後，該策略多空共用 {metadata['entry_cooldown_bars']} 根 K 線的冷卻期。"),
            ("交易次數", "平倉筆數為已結束的獨立倉位，開倉筆數包含期末仍未平倉的部位。"),
            ("勝率", "已平倉交易扣進出場費後，淨損益大於零的筆數除以已平倉筆數。"),
            ("分期統計", "持倉與權益跨期接續計算。開倉按入場時間，平倉及該筆全程手續費按出場時間歸類。"),
            ("費用及滑價", "手續費含期末未平單已支付的進場費，滑價依成交價格與設定比率反推。"),
            ("期末未平倉", "以最後一根收盤價估值。勝率僅統計已平倉部位。"),
            ("最大回撤", "以區間起始權益及每根 K 線收盤權益計算。"),
            ("分級規則", "B 固定 1 倍，C 為 1.5、2、2.5 倍，D 為 2、2.5、3 倍。C、D 依 2、3、4 指標分級，D 逆勢或盤整減 0.5 倍。"
                         if config.get("adaptive_leverage") else "依設定表的固定槓桿倍數執行。"),
            ("多空模型", "各策略使用獨立本金。槓桿情境以現貨 K 線代理，採逐筆隔離保證金，未計資金費率及交易所風險分級。"),
            ("分組條件", "B 為多指標交集，C 增加量能，D 再增加市況條件。"),
        ], start=5):
            settings.write_string(row, 4, name, fmt["text"])
            settings.write(row, 5, content, fmt["note"])
