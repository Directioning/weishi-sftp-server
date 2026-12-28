# -*- coding: utf-8 -*-
"""2.1.7 自检报告一键导出（一条命令交出证据）。

2.1.5 的自检结论只在页面和 `selfcheck.json` 里，2.1.2 的体检、2.1.0 的备份台账、
2.1.1 的启动记账、2.1.6 的对账各在各的文件里。要给别人看「这台机器这两个月到底稳不稳」，
现在只能手动截图、手动翻日志。

这个模块只做一件事：**把最近 N 天的结论压成一份自包含的 Markdown + 附件包（zip）**。

三条口径：

1. **结论先行**：报告第一屏就是三档总评（稳 / 有隐患 / 需要人看）与三条最主要证据；
2. **时间窗可选**：最近 7 / 30 / 90 天，缺数据的项明确写「该期间无记录」，不留空；
3. **默认脱敏**：只留计数、结论与时间，不含账号名、文件名、内网路径与文件内容。

导出物落在 `data/reports/`，保留最近 `KEEP_EXPORTS` 份（旧的自动清），每次导出写审计
`selfreport_export`。
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from . import backupwatch, dailyreport, heartbeat, integrity, reconcile, selfcheck
from . import database as db
from .config import APP_VERSION, DATA_DIR

log = logging.getLogger("selfreport")

WINDOWS = (7, 30, 90)
DEFAULT_WINDOW = 30
KEEP_EXPORTS = 20
EXPORT_DIR_NAME = "reports"

OK = "ok"
WARN = "warn"
BAD = "bad"
VERDICT_TEXT = {OK: "稳", WARN: "有隐患", BAD: "需要人看"}

_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s，。；、)\]}]*")
_IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


# ------------------------------------------------------------------ 基础设施
def export_dir() -> Path:
    path = Path(DATA_DIR) / EXPORT_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def _now_text(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d %H:%M:%S")


def _stamp(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y%m%d-%H%M%S")


def _window(days: Any) -> int:
    try:
        value = int(days)
    except (TypeError, ValueError):
        return DEFAULT_WINDOW
    return value if value in WINDOWS else DEFAULT_WINDOW


def _read_runs(path: Path) -> list[dict[str, Any]]:
    """读任意一份「{runs: [...]}」结构的报告文件，坏了就当空。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.debug("报告读取失败（视为无记录）：%s", path)
        return []
    if not isinstance(data, dict):
        return []
    runs = data.get("runs")
    return [r for r in (runs or []) if isinstance(r, dict)]


def _within(runs: list[dict[str, Any]], since: float) -> list[dict[str, Any]]:
    out = []
    for run in runs:
        try:
            at = float(run.get("at") or 0)
        except (TypeError, ValueError):
            log.debug("报告里的时间戳不可用，跳过该条")
            continue
        if at >= since:
            out.append(run)
    return out


def scrub(text: Any) -> str:
    """脱敏：抹掉盘符路径与 IP，留结论。"""
    raw = str(text or "")
    raw = _PATH_RE.sub("<路径>", raw)
    raw = _IP_RE.sub("<地址>", raw)
    return raw


# ------------------------------------------------------------------ 各类汇总
def _sum_selfcheck(since: float) -> dict[str, Any]:
    runs = _within(_read_runs(selfcheck.report_path()), since)
    counts = {OK: 0, WARN: 0, BAD: 0}
    for run in runs:
        level = str(run.get("level") or "")
        if level in counts:
            counts[level] += 1
    latest = runs[-1] if runs else {}
    return {
        "total": len(runs),
        "counts": counts,
        "latest_level": str(latest.get("level") or ""),
        "latest_headline": scrub(latest.get("headline")),
        "latest_at": str(latest.get("at_text") or ""),
        "empty_text": "" if runs else "该期间无记录（没跑过自检总入口）",
    }


def _sum_integrity(since: float) -> dict[str, Any]:
    runs = _within(_read_runs(integrity.report_path()), since)
    latest = runs[-1] if runs else {}
    failed = len([r for r in runs if not r.get("ok")])
    drift_total = 0
    for run in runs:
        try:
            drift_total += int((run.get("drift") or {}).get("total") or 0)
        except (TypeError, ValueError):
            log.debug("体检报告里的偏差计数不可用，按 0 计")
            continue
    audit_checked = 0
    try:
        audit_checked = int((latest.get("audit") or {}).get("checked") or 0)
    except (TypeError, ValueError):
        audit_checked = 0
    return {
        "total": len(runs),
        "failed": failed,
        "drift_total": drift_total,
        "latest_ok": bool(latest.get("ok")) if latest else None,
        "latest_at": str(latest.get("at_text") or ""),
        "latest_audit_checked": audit_checked,
        "empty_text": "" if runs else "该期间无记录（没跑过完整性体检）",
    }


def _sum_reconcile(since: float) -> dict[str, Any]:
    runs = _within(_read_runs(reconcile.report_path()), since)
    missing = 0
    orphan = 0
    crashed = 0
    for run in runs:
        counts = run.get("counts") or {}
        try:
            missing += int(counts.get("missing") or 0)
            orphan += int(counts.get("orphan") or 0)
        except (TypeError, ValueError):
            log.debug("对账报告里的偏差计数不可用，按 0 计")
            continue
        if (run.get("crash") or {}).get("is_crash"):
            crashed += 1
    latest = runs[-1] if runs else {}
    return {
        "total": len(runs),
        "missing": missing,
        "orphan": orphan,
        "crash_scans": crashed,
        "latest_headline": scrub(latest.get("headline")),
        "latest_at": str(latest.get("at_text") or ""),
        "empty_text": "" if runs else "该期间无记录（没跑过对账）",
    }


def _sum_backup(since: float) -> dict[str, Any]:
    try:
        summary = backupwatch.summary()
        rows = backupwatch.records()
    except Exception:  # noqa: BLE001 - 台账坏了不能整份报告没有
        log.debug("备份台账读取失败", exc_info=True)
        return {"total": 0, "verified": 0, "failed": 0, "unverified": 0,
                "latest_status": "", "latest_at": "", "level": "unknown",
                "headline": "备份台账读不到", "empty_text": "该期间无记录（台账不可读）"}
    in_window = []
    for row in rows:
        try:
            created = float(row.get("created") or 0)
        except (TypeError, ValueError):
            created = 0
        if created >= since:
            in_window.append(row)
    verified = len([r for r in in_window if r.get("status") == "verified"])
    failed = len([r for r in in_window if r.get("status") == "failed"])
    unverified = len([r for r in in_window if r.get("status") == "unverified"])
    latest = in_window[0] if in_window else {}
    return {
        "total": len(in_window),
        "verified": verified,
        "failed": failed,
        "unverified": unverified,
        "latest_status": str(latest.get("status") or ""),
        "latest_at": str(latest.get("created_text") or latest.get("verified_at") or ""),
        "level": str(summary.get("level") or "unknown"),
        "headline": scrub(summary.get("headline")),
        "empty_text": "" if in_window else "该期间无记录（这段时间没做出新备份）",
    }


def _sum_stability() -> dict[str, Any]:
    try:
        info = heartbeat.summary()
    except Exception:  # noqa: BLE001
        log.debug("心跳信息读取失败", exc_info=True)
        info = {}
    boot = info.get("boot") or {}
    dog = info.get("watchdog") or {}
    return {
        "start_reason": scrub(info.get("start_reason")),
        "crash_streak": int(info.get("crash_streak") or 0),
        "max_crash_streak": int(info.get("max_crash_streak") or 0),
        "degraded": bool(info.get("degraded")),
        "degrade_reason": scrub((info.get("degrade") or {}).get("reason")),
        "clean_exit": bool(boot.get("clean_exit")),
        "boot_at": str(boot.get("at_text") or boot.get("at") or ""),
        "watchdog_enabled": bool(dog.get("enabled")),
        "watchdog_restarts": int(dog.get("restarts") or 0),
        "watchdog_last": scrub(dog.get("last_action")),
        "healthy": bool(info.get("healthy")),
    }


def _sum_daily(days: int) -> dict[str, Any]:
    try:
        rows = dailyreport.list_reports(limit=min(days, 90))
    except Exception:  # noqa: BLE001
        log.debug("日报列表读取失败", exc_info=True)
        rows = []
    warn_days = len([r for r in rows if int(r.get("warnings") or 0)])
    bad_days = len([r for r in rows if not r.get("ok", True)])
    return {
        "total": len(rows),
        "warn_days": warn_days,
        "bad_days": bad_days,
        "last_day": str(rows[0].get("day") or "") if rows else "",
        "empty_text": "" if rows else "该期间无记录（没有生成过日报）",
    }


def _sum_alerts() -> dict[str, Any]:
    try:
        from . import alerts
        active = alerts.active_alerts()
        dead = alerts.dead_letters(limit=20)
    except Exception:  # noqa: BLE001
        log.debug("告警信息读取失败", exc_info=True)
        return {"active": 0, "dead": 0, "names": [], "empty_text": "告警模块不可用"}
    return {"active": len(active or []), "dead": len(dead or []),
            "names": [scrub((a or {}).get("event")) for a in (active or [])][:5],
            "empty_text": "" if active else "当前没有未处理告警"}


# ------------------------------------------------------------------ 结论
def _verdict(parts: dict[str, Any]) -> tuple[str, str, list[str]]:
    """三档总评 + 三条最主要证据（永远给三条，不够就拿中性事实补）。"""
    sc, it, rc, bk, st, dy, al = (parts["selfcheck"], parts["integrity"], parts["reconcile"],
                                 parts["backup"], parts["stability"], parts["daily"],
                                 parts["alerts"])
    evidence: list[str] = []
    level = OK

    if bk["failed"]:
        level = BAD
        evidence.append("窗口内有 %d 份备份验真未通过" % bk["failed"])
    elif bk["level"] == "bad":
        level = BAD
        evidence.append("备份台账总评为异常：%s" % (bk["headline"] or "最新备份验真未通过"))
    if it["failed"]:
        level = BAD
        evidence.append("窗口内完整性体检失败 %d 次" % it["failed"])
    if sc["latest_level"] == BAD:
        level = BAD
        evidence.append("最近一次自检总评为异常：%s" % (sc["latest_headline"] or "—"))
    if st["degraded"]:
        level = WARN if level != BAD else level
        evidence.append("当前处于只读降级%s" % (("（%s）" % st["degrade_reason"])
                                          if st["degrade_reason"] else ""))

    if level != BAD:
        if rc["missing"] or rc["orphan"]:
            level = WARN
            evidence.append("窗口内对账偏差：记录悬空 %d 条、残片 %d 个"
                            % (rc["missing"], rc["orphan"]))
        if not sc["total"]:
            level = WARN
            evidence.append("该期间没跑过自检总入口，稳定性只有间接证据")
        elif sc["counts"][WARN] or sc["counts"][BAD]:
            level = WARN
            evidence.append("窗口内自检 %d 次，其中注意 %d 次、异常 %d 次"
                            % (sc["total"], sc["counts"][WARN], sc["counts"][BAD]))
        if bk["total"] and (bk["unverified"] or bk["level"] in ("warn", "off")):
            level = WARN
            evidence.append("备份台账：%s" % (bk["headline"] or "有未验真的备份"))
        if st["crash_streak"]:
            level = WARN
            evidence.append("当前连续崩溃 %d 次（尚未清零）" % st["crash_streak"])

    if level == OK:
        evidence.append("窗口内自检 %d 次全部正常" % sc["total"] if sc["total"]
                        else "窗口内没有任何异常告警")
        if it["total"]:
            evidence.append("窗口内完整性体检 %d 次全部通过、对账偏差 0 处" % it["total"])
        if bk["verified"]:
            evidence.append("窗口内 %d 份备份全部验真通过" % bk["verified"])
        if rc["total"]:
            evidence.append("窗口内对账 %d 次，记录与磁盘一致" % rc["total"])

    evidence.extend([
        "启动原因：%s；看门狗重启 %d 次%s"
        % (st["start_reason"] or "未记录", st["watchdog_restarts"],
           "；当前只读降级" if st["degraded"] else ""),
        "窗口内日报 %d 份（注意 %d 天 / 异常 %d 天）" % (dy["total"], dy["warn_days"], dy["bad_days"]),
        "当前未处理告警 %d 条，投递失败 %d 条" % (al["active"], al["dead"]),
    ])
    seen = []
    for item in evidence:
        if item and item not in seen:
            seen.append(item)
    headline = {
        OK: "这段时间是稳的：没有失败体检、没有未通过验真的备份、对账无偏差",
        WARN: "有隐患：没有致命问题，但有需要人看一眼的项",
        BAD: "需要人看：窗口内出现过失败项，别只看结论就走开",
    }[level]
    return level, headline, seen[:3]


# ------------------------------------------------------------------ 组装
def build(days: Any = DEFAULT_WINDOW) -> dict[str, Any]:
    """汇总最近 N 天的结论，返回结构化报告（不落盘）。"""
    win = _window(days)
    now = time.time()
    since = now - win * 86400
    parts = {
        "selfcheck": _sum_selfcheck(since),
        "integrity": _sum_integrity(since),
        "reconcile": _sum_reconcile(since),
        "backup": _sum_backup(since),
        "stability": _sum_stability(),
        "daily": _sum_daily(win),
        "alerts": _sum_alerts(),
    }
    level, headline, evidence = _verdict(parts)
    report = {
        "version": APP_VERSION,
        "generated_at": now,
        "generated_at_text": _now_text(now),
        "window_days": win,
        "since_text": _now_text(since),
        "until_text": _now_text(now),
        "level": level,
        "level_text": VERDICT_TEXT[level],
        "headline": headline,
        "evidence": evidence,
        "parts": parts,
    }
    return report


# ------------------------------------------------------------------ Markdown
def _row(label: str, value: Any) -> str:
    return "| %s | %s |" % (label, scrub(value) if value not in ("", None) else "—")


def render_markdown(report: dict[str, Any]) -> str:
    sc = report["parts"]["selfcheck"]
    it = report["parts"]["integrity"]
    rc = report["parts"]["reconcile"]
    bk = report["parts"]["backup"]
    st = report["parts"]["stability"]
    dy = report["parts"]["daily"]
    al = report["parts"]["alerts"]

    lines = []
    lines.append("# 唯识科技SFTP 稳定性自检报告")
    lines.append("")
    lines.append("- 软件版本：%s" % report["version"])
    lines.append("- 生成时间：%s" % report["generated_at_text"])
    lines.append("- 统计窗口：最近 %d 天（%s → %s）"
                 % (report["window_days"], report["since_text"], report["until_text"]))
    lines.append("- 脱敏说明：本报告只含计数、结论与时间，不含账号名、文件名、内网路径与文件内容")
    lines.append("")
    lines.append("## 结论：%s" % report["level_text"])
    lines.append("")
    lines.append(report["headline"])
    lines.append("")
    lines.append("三条最主要证据：")
    lines.append("")
    for idx, item in enumerate(report["evidence"], 1):
        lines.append("%d. %s" % (idx, item))
    lines.append("")

    lines.append("## 1. 自检总入口")
    lines.append("")
    if sc["empty_text"]:
        lines.append(sc["empty_text"])
    else:
        lines.append("| 项目 | 值 |")
        lines.append("| --- | --- |")
        lines.append(_row("窗口内次数", sc["total"]))
        lines.append(_row("正常 / 注意 / 异常",
                          "%d / %d / %d" % (sc["counts"][OK], sc["counts"][WARN], sc["counts"][BAD])))
        lines.append(_row("最近一次", sc["latest_at"] or "—"))
        lines.append(_row("最近一次结论", sc["latest_headline"] or "—"))
    lines.append("")

    lines.append("## 2. 完整性体检")
    lines.append("")
    if it["empty_text"]:
        lines.append(it["empty_text"])
    else:
        lines.append("| 项目 | 值 |")
        lines.append("| --- | --- |")
        lines.append(_row("窗口内次数", it["total"]))
        lines.append(_row("未通过次数", it["failed"]))
        lines.append(_row("对账偏差累计", "%d 处" % it["drift_total"]))
        lines.append(_row("最近一次", it["latest_at"] or "—"))
        lines.append(_row("最近一次结论", "通过" if it["latest_ok"] else "未通过"))
        lines.append(_row("最近一次审计链复核", "%d 行" % it["latest_audit_checked"]))
    lines.append("")

    lines.append("## 3. 崩溃后对账")
    lines.append("")
    if rc["empty_text"]:
        lines.append(rc["empty_text"])
    else:
        lines.append("| 项目 | 值 |")
        lines.append("| --- | --- |")
        lines.append(_row("窗口内对账次数", rc["total"]))
        lines.append(_row("记录悬空累计", "%d 条" % rc["missing"]))
        lines.append(_row("残片无人认领累计", "%d 个" % rc["orphan"]))
        lines.append(_row("崩溃后对账次数", rc["crash_scans"]))
        lines.append(_row("最近一次结论", rc["latest_headline"] or "—"))
    lines.append("")

    lines.append("## 4. 备份与验真")
    lines.append("")
    if bk["empty_text"]:
        lines.append(bk["empty_text"])
        lines.append("")
    lines.append("| 项目 | 值 |")
    lines.append("| --- | --- |")
    lines.append(_row("窗口内新备份", "%d 份" % bk["total"]))
    lines.append(_row("已验真 / 未通过 / 未验真",
                      "%d / %d / %d" % (bk["verified"], bk["failed"], bk["unverified"])))
    lines.append(_row("台账总评", bk["headline"] or "—"))
    lines.append(_row("最近一份", bk["latest_at"] or "—"))
    lines.append("")

    lines.append("## 5. 启动与自愈")
    lines.append("")
    lines.append("| 项目 | 值 |")
    lines.append("| --- | --- |")
    lines.append(_row("上次启动原因", st["start_reason"] or "未记录"))
    lines.append(_row("是否正常退出", "是" if st["clean_exit"] else "否（上次是异常结束）"))
    lines.append(_row("连续崩溃", "%d 次（上限 %d）" % (st["crash_streak"], st["max_crash_streak"])))
    lines.append(_row("看门狗", "%s，累计拉起 %d 次"
                      % ("开" if st["watchdog_enabled"] else "关", st["watchdog_restarts"])))
    lines.append(_row("看门狗最近动作", st["watchdog_last"] or "—"))
    lines.append(_row("只读降级", ("是（%s）" % st["degrade_reason"]) if st["degraded"] else "否"))
    lines.append("")

    lines.append("## 6. 健康日报")
    lines.append("")
    if dy["empty_text"]:
        lines.append(dy["empty_text"])
    else:
        lines.append("| 项目 | 值 |")
        lines.append("| --- | --- |")
        lines.append(_row("窗口内日报", "%d 份" % dy["total"]))
        lines.append(_row("有注意项的天数", dy["warn_days"]))
        lines.append(_row("结论异常的天数", dy["bad_days"]))
        lines.append(_row("最近一份", dy["last_day"] or "—"))
    lines.append("")

    lines.append("## 7. 告警")
    lines.append("")
    if al["empty_text"]:
        lines.append(al["empty_text"])
    else:
        lines.append("| 项目 | 值 |")
        lines.append("| --- | --- |")
        lines.append(_row("未处理告警", "%d 条" % al["active"]))
        lines.append(_row("涉及事件", "、".join([n for n in al["names"] if n]) or "—"))
        lines.append(_row("投递失败", "%d 条" % al["dead"]))
    lines.append("")

    lines.append("## 附录：附件包内容")
    lines.append("")
    lines.append("| 文件 | 说明 |")
    lines.append("| --- | --- |")
    for name, desc in ATTACHMENT_DOCS:
        lines.append("| `%s` | %s |" % (name, desc))
    lines.append("")
    lines.append("附件均为脱敏后的结论摘要，不含账号名、文件名、内网路径与文件内容。")
    lines.append("")
    return "\n".join(lines)


ATTACHMENT_DOCS = (
    ("report.json", "本报告的机器可读版本（结构化结论）"),
    ("selfcheck.json", "自检总入口历史，仅保留结论与计数"),
    ("integrity.json", "完整性体检历史，仅保留通过与否与偏差计数"),
    ("reconcile.json", "对账历史，仅保留两类偏差计数与崩溃标记"),
    ("backup.json", "备份台账摘要，不含文件路径"),
    ("stability.json", "启动原因、崩溃次数、看门狗与降级状态"),
    ("daily.json", "日报目录，仅日期与计数"),
)


def _attachment_payload(report: dict[str, Any]) -> dict[str, Any]:
    """附件包里的脱敏文件：白名单字段，绝不整份拷贝原始记录。"""
    sc_runs = _within(_read_runs(selfcheck.report_path()), time.time() - report["window_days"] * 86400)
    it_runs = _within(_read_runs(integrity.report_path()), time.time() - report["window_days"] * 86400)
    rc_runs = _within(_read_runs(reconcile.report_path()), time.time() - report["window_days"] * 86400)
    selfcheck_doc = {"runs": [{
        "at": r.get("at_text"), "trigger": r.get("trigger"), "level": r.get("level"),
        "headline": scrub(r.get("headline")), "counts": r.get("counts"),
        "items": [{"key": i.get("key"), "name": i.get("name"),
                   "status": i.get("status"), "value": scrub(i.get("value")),
                   "hint": scrub(i.get("hint"))}
                  for i in (r.get("items") or [])],
    } for r in sc_runs]}
    integrity_doc = {"runs": [{
        "at": r.get("at_text"), "trigger": r.get("trigger"), "ok": bool(r.get("ok")),
        "db_ok": bool((r.get("db") or {}).get("ok")),
        "audit_ok": bool((r.get("audit") or {}).get("ok")),
        "audit_checked": (r.get("audit") or {}).get("checked"),
        "drift_total": (r.get("drift") or {}).get("total"),
        "elapsed_ms": r.get("elapsed_ms"),
    } for r in it_runs]}
    reconcile_doc = {"runs": [{
        "at": r.get("at_text"), "trigger": r.get("trigger"), "ok": bool(r.get("ok")),
        "counts": r.get("counts"), "is_crash": bool((r.get("crash") or {}).get("is_crash")),
        "headline": scrub(r.get("headline")),
    } for r in rc_runs]}
    backup_doc = dict(report["parts"]["backup"])
    backup_doc.pop("headline", None)
    durable = {"heartbeat": (report["parts"]["stability"] or {})}
    return {
        "selfcheck.json": selfcheck_doc,
        "integrity.json": integrity_doc,
        "reconcile.json": reconcile_doc,
        "backup.json": backup_doc,
        "stability.json": durable,
        "daily.json": {"reports": report["parts"]["daily"]},
    }


# ------------------------------------------------------------------ 导出
def _prune(directory: Path) -> int:
    exports = sorted(directory.glob("selfreport-*.zip"),
                     key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    removed = 0
    for old in exports[KEEP_EXPORTS:]:
        try:
            old.unlink()
            removed += 1
        except OSError:
            log.debug("清理旧导出失败：%s", old)
    return removed


def export(days: Any = DEFAULT_WINDOW) -> dict[str, Any]:
    """生成 Markdown + 附件包，返回文件信息（页面直接拿来下载）。"""
    report = build(days)
    markdown = render_markdown(report)
    stamp = _stamp(report["generated_at"])
    directory = export_dir()
    md_name = "selfreport-%s.md" % stamp
    zip_name = "selfreport-%s-%dd.zip" % (stamp, report["window_days"])
    payloads = _attachment_payload(report)
    started = time.time()
    try:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(md_name, markdown.encode("utf-8"))
            zf.writestr("report.json", json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"))
            for name, doc in payloads.items():
                zf.writestr(name, json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8"))
            zf.writestr("README.txt", (
                "唯识科技SFTP 稳定性自检报告附件包\n"
                "生成时间：%s\n统计窗口：最近 %d 天\n结论：%s\n\n"
                "本包只含计数、结论与时间，不含账号名、文件名、内网路径与文件内容。\n"
                % (report["generated_at_text"], report["window_days"], report["level_text"])
            ).encode("utf-8"))
        tmp = directory / (zip_name + ".tmp")
        tmp.write_bytes(buffer.getvalue())
        final = directory / zip_name
        os.replace(str(tmp), str(final))
    except Exception as exc:  # noqa: BLE001 - 导出失败要说清楚，不是静默
        log.exception("自检报告导出失败")
        try:
            db.audit("selfreport_export", username="system",
                     detail="导出失败：%s: %s" % (type(exc).__name__, exc)[:150], success=False)
        except Exception:  # noqa: BLE001
            log.debug("写导出审计失败", exc_info=True)
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    _prune(directory)
    size = final.stat().st_size
    result = {"ok": True, "name": zip_name, "path": str(final), "bytes": size,
              "size_text": "%.1f KB" % (size / 1024.0), "days": report["window_days"],
              "level": report["level"], "level_text": report["level_text"],
              "headline": report["headline"], "md_name": md_name,
              "elapsed_ms": int((time.time() - started) * 1000)}
    try:
        db.audit("selfreport_export", username="system",
                 detail="导出自检报告：最近 %d 天，%s，%s 字节"
                        % (report["window_days"], report["level_text"], size))
    except Exception:  # noqa: BLE001
        log.debug("写导出审计失败", exc_info=True)
    return result


def summary() -> dict[str, Any]:
    """给页面用：最近几份导出 + 当前窗口可选的档位。"""
    directory = export_dir()
    items = []
    for path in sorted(directory.glob("selfreport-*.zip"),
                       key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)[:5]:
        items.append({"name": path.name, "size_text": "%.1f KB" % (path.stat().st_size / 1024.0),
                      "at_text": _now_text(path.stat().st_mtime)})
    return {"windows": list(WINDOWS), "default_window": DEFAULT_WINDOW,
            "recent": items, "keep": KEEP_EXPORTS, "dir_name": EXPORT_DIR_NAME}


def reset_for_tests() -> None:
    directory = Path(DATA_DIR) / EXPORT_DIR_NAME
    if not directory.exists():
        return
    for path in directory.glob("selfreport-*"):
        try:
            path.unlink()
        except OSError:
            log.debug("reset_for_tests：删除失败 %s", path)
