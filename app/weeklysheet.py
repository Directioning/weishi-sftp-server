# -*- coding: utf-8 -*-
"""2.1.11 一周一张纸：稳定性趋势，不做看板。

日报是一天、体检是一次，但「这两个月到底稳不稳」一直没有便宜答案。

按自然周（周一到周日）聚合五样东西，压成一行结论 + 一张表：
- 日报 ok / 带注意的天数；
- 崩溃与重启次数（审计里的 crash / service_down / watchdog_restart）；
- 备份验真失败次数（备份台账的 status）；
- 对账偏差处数（`data/reconcile.json` 的 runs）；
- 磁盘最低余量（`storage_samples` 里最小的 free）。

只做文字与表格：不引入图表库、不做 Web 看板，避免为了好看增加维护面。
缺数据的周写「该期间无记录」，不参与结论，也不假装正常。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from . import backupwatch, dailyreport
from .config import DATA_DIR

log = logging.getLogger("weeklysheet")

OK = "ok"
WARN = "warn"
BAD = "bad"
LEVEL_TEXT = {OK: "稳", WARN: "有隐患", BAD: "需要人看"}
DEFAULT_WEEKS = 8
CRASH_EVENTS = ("crash", "service_down", "watchdog_restart", "watchdog")
MAX_WEEKS = 52


def _monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _parse_day(text: str) -> date | None:
    try:
        return datetime.strptime(str(text)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _reconcile_runs() -> list[dict[str, Any]]:
    path = Path(DATA_DIR) / "reconcile.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.debug("对账台账读不到，按空处理")
        return []
    runs = data.get("runs") if isinstance(data, dict) else []
    return [r for r in (runs or []) if isinstance(r, dict)]


def _crash_rows(start: int, end: int) -> list[dict[str, Any]]:
    """审计里的崩溃/重启事件（按 ts 过滤，时间戳是本地时间字符串）。"""
    begin = datetime.fromtimestamp(start).strftime("%Y-%m-%d %H:%M:%S")
    close = datetime.fromtimestamp(end).strftime("%Y-%m-%d %H:%M:%S")
    marks = ",".join("?" for _ in CRASH_EVENTS)
    try:
        from . import database as db
        with db.connect() as con:
            rows = con.execute(
                "SELECT ts, event, detail FROM audit_logs WHERE ts >= ? AND ts < ? "
                "AND event IN (%s) ORDER BY ts ASC" % marks,
                (begin, close) + tuple(CRASH_EVENTS)).fetchall()
        return [{"ts": r["ts"], "event": r["event"], "detail": r["detail"]} for r in rows]
    except Exception:  # noqa: BLE001 - 审计读不到不能让整张纸出不来
        log.debug("读取崩溃审计失败", exc_info=True)
        return []


def _disk_low(start: int, end: int) -> int:
    """该周磁盘最低余量（字节）；没有采样返回 -1。"""
    try:
        from . import database as db
        with db.connect() as con:
            row = con.execute(
                "SELECT MIN(free) AS low FROM storage_samples WHERE sampled_at >= ? "
                "AND sampled_at < ?", (int(start), int(end))).fetchone()
        value = -1 if row is None or row["low"] is None else int(row["low"])
    except Exception:  # noqa: BLE001
        log.debug("读取磁盘采样失败", exc_info=True)
        value = -1
    return value


def _fmt_bytes(value: int) -> str:
    if value < 0:
        return "—"
    if value >= 1024 ** 3:
        return "%.1f GB" % (value / 1024.0 ** 3)
    return "%.0f MB" % (value / 1024.0 / 1024.0)


def week_rows(weeks: int = DEFAULT_WEEKS, now: float | None = None) -> list[dict[str, Any]]:
    """最近 ``weeks`` 周（新→旧），每周一行聚合。"""
    weeks = max(1, min(MAX_WEEKS, int(weeks or DEFAULT_WEEKS)))
    today = date.today() if now is None else datetime.fromtimestamp(now).date()
    this_monday = _monday_of(today)
    try:
        reports = dailyreport.list_reports(limit=weeks * 7 + 7)
    except Exception:  # noqa: BLE001
        log.debug("读取日报目录失败", exc_info=True)
        reports = []
    try:
        backups = backupwatch.records()
    except Exception:  # noqa: BLE001
        log.debug("读取备份台账失败", exc_info=True)
        backups = []
    recon = _reconcile_runs()

    rows: list[dict[str, Any]] = []
    for index in range(weeks):
        monday = this_monday - timedelta(days=7 * index)
        sunday = monday + timedelta(days=6)
        start = int(time.mktime(datetime(monday.year, monday.month, monday.day).timetuple()))
        end = start + 7 * 86400
        # ---- 日报
        days = []
        for rep in reports:
            day = _parse_day(rep.get("day") or "")
            if day and monday <= day <= sunday:
                days.append(rep)
        ok_days = len([d for d in days if d.get("ok", True) and not int(d.get("warnings") or 0)])
        warn_days = len([d for d in days if int(d.get("warnings") or 0)])
        bad_days = len([d for d in days if not d.get("ok", True)])
        # ---- 崩溃 / 重启
        crashes = _crash_rows(start, end)
        # ---- 备份验真失败
        failed_backups = 0
        for rec in backups:
            day = _parse_day(rec.get("verified_at") or rec.get("created") or "")
            if not day or not (monday <= day <= sunday):
                continue
            if str(rec.get("status") or "") not in ("verified", ""):
                failed_backups += 1
        # ---- 对账偏差
        drift = 0
        for run in recon:
            day = _parse_day(run.get("at") or "")
            if not day or not (monday <= day <= sunday):
                continue
            counts = run.get("counts") or {}
            drift += int(counts.get("missing") or 0) + int(counts.get("orphan") or 0)
        low = _disk_low(start, end)
        recorded = bool(days) or bool(crashes) or bool(failed_backups) or bool(drift) or low >= 0
        rows.append({
            "week": "%s ~ %s" % (monday.isoformat(), sunday.isoformat()),
            "label": "%d/%d" % (monday.month, monday.day),
            "recorded": recorded, "days": len(days),
            "ok_days": ok_days, "warn_days": warn_days, "bad_days": bad_days,
            "empty_text": "" if days else "该期间无记录（没有生成日报）",
            "crashes": len(crashes), "crash_events": [c.get("event") for c in crashes][:6],
            "failed_backups": failed_backups, "drift": drift,
            "disk_low_text": _fmt_bytes(low), "disk_low": low,
        })
    return rows


def verdict(rows: list[dict[str, Any]]) -> tuple[str, str, list[str]]:
    """三档总结论 + 一句结论 + 三条证据（永远三条）。"""
    real = [r for r in rows if r.get("recorded")]
    if not real:
        return WARN, "最近这些周都没有记录，结论只能给「有隐患」——先让它跑起来攒数据", [
            "连续 %d 周没有日报、崩溃或备份记录" % len(rows),
            "没有数据就不下「稳」的结论",
            "先看「运行体检」，确认维护线程与日报开关都在",
        ]
    crashes = sum(int(r["crashes"]) for r in real)
    bad_days = sum(int(r["bad_days"]) for r in real)
    failed = sum(int(r["failed_backups"]) for r in real)
    drift = sum(int(r["drift"]) for r in real)
    lows = [int(r["disk_low"]) for r in real if int(r["disk_low"]) >= 0]
    line = ("%d 周里有 %d 周有记录：日报异常 %d 天、崩溃/重启 %d 次、备份验真失败 %d 次、"
            "对账偏差 %d 处" % (len(rows), len(real), bad_days, crashes, failed, drift))
    if failed:
        return BAD, line, ["备份验真失败 %d 次（最近一次见备份台账）" % failed,
                           "日报异常 %d 天" % bad_days,
                           "崩溃/重启 %d 次" % crashes]
    if crashes >= 2 or bad_days >= 3:
        return WARN, line, ["崩溃/重启 %d 次" % crashes,
                            "日报异常 %d 天" % bad_days,
                            "对账偏差 %d 处" % drift]
    if drift or bad_days or (lows and min(lows) < 1024 ** 3):
        return WARN, line, ["对账偏差 %d 处（多为断电或强杀留下）" % drift,
                            "日报异常 %d 天" % bad_days,
                            "磁盘最低余量 %s" % _fmt_bytes(min(lows) if lows else -1)]
    if crashes == 1:
        return WARN, line, ["崩溃/重启 1 次", "日报异常 %d 天" % bad_days,
                            "磁盘最低余量 %s" % _fmt_bytes(min(lows) if lows else -1)]
    return OK, line, ["崩溃/重启 0 次", "日报异常 0 天",
                      "备份验真 %d 次全过" % sum(1 for r in real if not r["failed_backups"])]


def build(weeks: int = DEFAULT_WEEKS) -> dict[str, Any]:
    rows = week_rows(weeks)
    level, headline, evidence = verdict(rows)
    return {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "weeks": rows,
            "level": level, "level_text": LEVEL_TEXT[level], "headline": headline,
            "evidence": evidence}


def render_markdown(report: dict[str, Any]) -> str:
    lines = ["# 唯识科技SFTP 稳定性周报", "",
             "**结论：%s** —— %s" % (report["level_text"], report["headline"]), "",
             "生成于 %s · 按自然周聚合 · 只含计数与时间，不含账号名、文件名与内网路径"
             % report["generated_at"], "", "## 证据", ""]
    lines += ["- %s" % item for item in report["evidence"]]
    lines += ["", "## 逐周", "",
              "| 周 | 日报 | 崩溃/重启 | 备份验真失败 | 对账偏差 | 磁盘最低 |",
              "| --- | --- | --- | --- | --- | --- |"]
    for row in report["weeks"]:
        daily = "%d 天（注意 %d / 异常 %d）" % (row["days"], row["warn_days"], row["bad_days"]) \
            if row["days"] else "无记录"
        lines.append("| %s | %s | %d | %d | %d | %s |"
                     % (row["week"], daily, row["crashes"], row["failed_backups"],
                        row["drift"], row["disk_low_text"]))
    lines.append("")
    return "\n".join(lines)


def summary() -> dict[str, Any]:
    try:
        report = build(DEFAULT_WEEKS)
        return {"level": report["level"], "level_text": report["level_text"],
                "headline": report["headline"], "evidence": report["evidence"],
                "weeks": len(report["weeks"])}
    except Exception:  # noqa: BLE001 - 周报算不出来不该拖垮页面
        log.exception("计算稳定性周报失败")
        return {"level": "warn", "level_text": "有隐患", "headline": "周报计算失败，看运行体检",
                "evidence": [], "weeks": 0}
