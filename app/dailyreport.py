# -*- coding: utf-8 -*-
"""2.1.3 健康日报（一张纸看懂今天）。

四个「今天好不好」的问题以前要翻五六个页面：进程还在吗、昨天传了什么、
磁盘会不会满、有没有需要人看的异常、备份还是不是验真过的。
这里把它们压成一份按天存档的 JSON，首页一张卡片直接看，历史保留 90 天。

口径说明：
- 可用性取启动记账（本次启动时间 / 连续崩溃 / 看门狗累计拉起）；
- 传输取审计事件 upload / download / delete 的当天计数与失败数；
- 流量取 traffic_daily 的当天上行 / 下行字节；
- 容量取 storage_samples 各盘最近一次采样（只给趋势，不给预测）；
- 异常取当天失败审计里出现次数最多的 5 类事件；
- 备份与完整性分别取 2.1.0 台账与 2.1.2 体检的最近结论。

生成时机：维护线程每小时醒一次，到了设定小时且当天还没有文件才生成，
跨重启不会重复生成；已有的当天文件不会被覆盖（force=True 才重算）。
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import alerts
from . import database as db
from .config import DATA_DIR

log = logging.getLogger("dailyreport")

DIRNAME = "daily_reports"
KEEP_DAYS = 90
DEFAULT_HOUR = 7
MIN_HOUR = 0
MAX_HOUR = 23
ACTOR = "system"

TRANSFER_EVENTS = ("upload", "download", "delete")


def _dir() -> Path:
    return Path(DATA_DIR) / DIRNAME


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _now_text(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d %H:%M:%S")


def enabled() -> bool:
    try:
        return db.get_setting("daily_report_enabled", "1") == "1"
    except Exception:  # noqa: BLE001 - 设置读不到按默认开处理
        return True


def report_hour() -> int:
    try:
        hour = int(db.get_setting("daily_report_hour", str(DEFAULT_HOUR)))
    except (TypeError, ValueError):
        hour = DEFAULT_HOUR
    return max(MIN_HOUR, min(MAX_HOUR, hour))


def path_of(day: str) -> Path:
    return _dir() / ("%s.json" % day)


def _size_text(size: int) -> str:
    value = float(max(0, int(size)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return ("%.0f %s" % (value, unit)) if unit in ("B", "KB") else ("%.2f %s" % (value, unit))
        value /= 1024.0
    return "%.2f TB" % value


# ------------------------------------------------------------------ 采集
def _availability() -> dict[str, Any]:
    from . import heartbeat
    info = heartbeat.summary()
    boot = info.get("boot") or {}
    beat = info.get("heartbeat") or {}
    watchdog_info = info.get("watchdog") or {}
    return {
        "start_reason": boot.get("reason", ""),
        "started_at": boot.get("started_at", ""),
        "heartbeat_state": beat.get("state", ""),
        "heartbeat_age": beat.get("age_text", ""),
        "crash_streak": int(boot.get("crash_streak") or 0),
        "degraded": bool(info.get("degraded")),
        "watchdog_restarts": int(watchdog_info.get("restarts") or 0),
        "watchdog_last_action": watchdog_info.get("last_action", ""),
    }


def _transfers(day: str) -> dict[str, Any]:
    counts = {name: {"ok": 0, "fail": 0} for name in TRANSFER_EVENTS}
    try:
        with db.connect() as con:
            rows = con.execute(
                "SELECT event, success, COUNT(*) AS n FROM audit_logs WHERE ts LIKE ? "
                "GROUP BY event, success", (day + "%",)).fetchall()
    except Exception:  # noqa: BLE001 - 审计读不到不影响其余结论
        log.debug("统计当天审计失败", exc_info=True)
        rows = []
    for row in rows:
        event = str(row["event"])
        if event not in counts:
            continue
        key = "ok" if int(row["success"] or 0) == 1 else "fail"
        counts[event][key] += int(row["n"] or 0)
    return counts


def _traffic(day: str) -> dict[str, Any]:
    try:
        rows = db.traffic_rows(day, day)
    except Exception:  # noqa: BLE001
        log.debug("读取流量统计失败", exc_info=True)
        rows = []
    up = sum(int(r.get("up_bytes") or 0) for r in rows)
    down = sum(int(r.get("down_bytes") or 0) for r in rows)
    return {"users": len({r.get("username") for r in rows}), "up_bytes": up, "down_bytes": down,
            "up_text": _size_text(up), "down_text": _size_text(down)}


def _capacity() -> list[dict[str, Any]]:
    try:
        with db.connect() as con:
            rows = [dict(r) for r in con.execute(
                "SELECT drive, MAX(sampled_at) AS at FROM storage_samples GROUP BY drive")]
        out = []
        for row in rows:
            sample = db.latest_storage_sample(str(row["drive"])) or {}
            total = int(sample.get("total") or 0)
            free = int(sample.get("free") or 0)
            out.append({"drive": row["drive"], "total": total, "free": free,
                        "used_pct": (int(round(100.0 * (total - free) / total)) if total else 0)})
        return out
    except Exception:  # noqa: BLE001
        log.debug("读取容量采样失败", exc_info=True)
        return []


def _capacity_scan() -> dict[str, Any]:
    """2.1.42：容量扫描的缓存命中率与退化提示（只读，不触发扫描）。"""
    try:
        from . import storage
        info = storage.scan_stats()
    except Exception:  # noqa: BLE001 - 读不到就说读不到，不用 0 顶替
        log.debug("读取容量扫描记账失败", exc_info=True)
        return {"available": False, "hit_text": "容量扫描记账读不出来",
                "degraded": False, "hint": "", "note": ""}
    return {"available": True,
            "requests": int(info.get("requests") or 0),
            "hits": int(info.get("hits") or 0),
            "missing_scans": int(info.get("misses") or 0),
            "incomplete": int(info.get("incomplete") or 0),
            "errors": int(info.get("errors") or 0),
            "hit_rate": info.get("hit_rate", 0.0),
            "hit_text": info.get("hit_text", ""),
            "degraded": bool(info.get("degraded")),
            "hint": info.get("hint", ""),
            # 2.1.45：waiting 的独立弱提示（不判退化、不进 warnings，只解释一句）
            "note": info.get("note", "")}


def _reclaim(day: str) -> dict[str, Any]:
    """2.1.47：会话回收口径——今天回收了几条、每条是按哪个原因判的。

    为什么：2.1.38 起的回收器只写「连续两轮探针判已走」，现场一旦出现幽灵会话，
    分不清是「连接真断了但登记表没摘」还是「服务会话表里根本没有这条」——
    这两件事的修法完全不同。这里把口径拆开：本轮判断分布 + 各口径累计回收条数，
    再叠上当天审计里 `session_reclaim` 的条数（跨重启也不会丢）。
    """
    try:
        from . import sessionreclaim
        st = sessionreclaim.stats()
    except Exception:  # noqa: BLE001 - 读不到就说读不到，不用 0 顶替
        log.debug("读取会话回收记账失败", exc_info=True)
        return {"available": False}
    try:
        with db.connect() as con:
            row = con.execute("SELECT COUNT(*) AS n FROM audit_logs "
                              "WHERE ts LIKE ? AND event='session_reclaim'",
                              (day + "%",)).fetchone()
            reaped_today = int(row["n"] or 0)
    except Exception:  # noqa: BLE001
        log.debug("统计当天回收审计失败", exc_info=True)
        reaped_today = -1
    reasons = dict(st.get("reasons") or {})
    reaped_by_reason = {k: int(v or 0) for k, v in (st.get("reaped_by_reason") or {}).items()}
    # 只有「探针异常跳过 / 没注册探针」非零时才值得提示：那意味着当轮判断是瞎的
    blind = int(reasons.get("probe_error") or 0) + int(reasons.get("no_probe") or 0)
    note = ""
    if blind:
        note = ("本轮有 %d 次判断没做成（探针异常或该协议没注册探针），"
                "这些会话按「不动」处理，不会误回收" % blind)
    return {"available": True,
            "probes": list(st.get("probes") or []),
            "checks": int(st.get("checks") or 0),
            "reaped_total": int(st.get("reaped") or 0),
            "reaped_today": reaped_today,
            "pending_strikes": int(st.get("strikes") or 0),
            "reasons": {k: int(v or 0) for k, v in reasons.items()},
            "reaped_by_reason": reaped_by_reason,
            "reasons_text": sessionreclaim.reason_text(reasons),
            "reaped_text": "；".join(
                "%s %d 条" % (sessionreclaim.REASON_LABELS.get(k, k), n)
                for k, n in reaped_by_reason.items() if n) or "还没有回收过",
            "note": note}


def _anomalies(day: str, limit: int = 5) -> list[dict[str, Any]]:
    try:
        with db.connect() as con:
            rows = con.execute(
                "SELECT event, COUNT(*) AS n FROM audit_logs WHERE ts LIKE ? AND success=0 "
                "AND event NOT IN ('probe') GROUP BY event ORDER BY n DESC LIMIT ?",
                (day + "%", limit)).fetchall()
    except Exception:  # noqa: BLE001
        log.debug("统计异常事件失败", exc_info=True)
        return []
    return [{"event": str(r["event"]), "count": int(r["n"] or 0), "level": alerts.level_of(str(r["event"]))}
            for r in rows]


def _backup() -> dict[str, Any]:
    try:
        from . import backupwatch
        info = backupwatch.summary()
    except Exception:  # noqa: BLE001
        log.debug("读取备份台账失败", exc_info=True)
        return {}
    latest = info.get("latest") or {}
    return {"name": latest.get("name", ""), "created_at": latest.get("created_at", ""),
            "verified_ok": bool(info.get("latest_verified")),
            "age_hours": info.get("age_hours"), "stale": bool(info.get("stale"))}


def _backup_evidence() -> dict[str, Any]:
    """2.1.33：本周备份证据（最近成功 / 最旧可否还原 / 异地是否逾期，缺证据照实写）。"""
    try:
        from . import backupwatch
        info = backupwatch.weekly_evidence()
    except Exception:  # noqa: BLE001
        log.debug("读取本周备份证据失败", exc_info=True)
        return {"level": "missing", "headline": "本周备份证据读不出来（缺证据）",
                "lines": [], "missing": ["备份证据读取失败"]}
    return {"level": info.get("level", "missing"),
            "headline": info.get("headline", ""),
            "lines": list(info.get("lines") or []),
            "missing": list(info.get("missing") or []),
            "backups_total": int(info.get("backups_total") or 0),
            "backups_in_window": int(info.get("backups_in_window") or 0),
            "latest_success": info.get("latest_success") or {},
            "oldest": info.get("oldest") or {},
            "offsite": info.get("offsite") or {}}


def _drill() -> dict[str, Any]:
    """2.1.26：按周还原演练的最近结论（没跑过就 available=False）。"""
    try:
        from . import drill
        info = drill.summary()
    except Exception:  # noqa: BLE001
        log.debug("读取还原演练结论失败", exc_info=True)
        return {}
    if not info.get("available"):
        return {"available": False, "enabled": bool(info.get("enabled")),
                "overdue": bool(info.get("overdue")), "days": info.get("days")}
    return {"available": True, "at": info.get("at", ""), "ok": bool(info.get("ok")),
            "headline": info.get("headline", ""), "days": info.get("days"),
            "last": info.get("last", ""), "days_since": info.get("days_since"),
            "overdue": bool(info.get("overdue")), "tested": int(info.get("tested") or 0),
            "enabled": bool(info.get("enabled"))}


def _selflines() -> dict[str, Any]:
    """2.1.59：三项自检（设置项 / 会话对账 / 端口核对）的一行摘要。

    日报跑在维护线程里，没有请求上下文——端口核对所需的「实际监听」只能从
    ``boot.json`` 的 ``ports_effective`` 还原；管理台「客户端最近连的端口」这一栏
    没有请求就拿不到，按「信息不足」处理，**不拿实际监听冒充客户端端口**
    （那等于自证一致，等于把这一栏废掉）。

    偏差只进 ``notes``（弱提示一列），**不进 ``warnings``**：这三项本来就是
    「值得看一眼」而不是故障，不改变当天日报的 ok 结论。
    """
    try:
        from . import selflines
    except Exception:  # noqa: BLE001
        log.debug("三项自检模块加载失败", exc_info=True)
        return {"available": False, "lines": [], "notes": [], "warn": 0, "read": 0,
                "conclusion": "", "checked_at": "", "note": ""}
    boot = {}
    try:
        from . import heartbeat
        boot = heartbeat.read_boot()
    except Exception:  # noqa: BLE001 - 记账读不到就按「取不到」处理，不猜
        log.debug("读取启动记账失败", exc_info=True)
        boot = {}
    try:
        values = db.get_settings()
    except Exception:  # noqa: BLE001
        log.debug("读取设置失败（设置自检退回默认值核对）", exc_info=True)
        values = None
    portlink_data = selflines.portlink_result(values, selflines.listen_from_boot(boot), None, boot)
    info = selflines.summary(portlink_data=portlink_data, values=values)
    info["available"] = True
    info["notes"] = selflines.notes(info)
    return info


def _integrity() -> dict[str, Any]:
    try:
        from . import integrity as _integrity
        info = _integrity.summary()
    except Exception:  # noqa: BLE001
        log.debug("读取完整性结论失败", exc_info=True)
        return {}
    if not info.get("available"):
        return {"available": False}
    return {"available": True, "at": info.get("at", ""), "ok": bool(info.get("ok")),
            "db_ok": bool((info.get("db") or {}).get("ok")),
            "audit_ok": bool((info.get("audit") or {}).get("ok")),
            "drift": int((info.get("drift") or {}).get("total") or 0)}


def collect(day: str | None = None) -> dict[str, Any]:
    day = day or _today()
    availability = _availability()
    transfers = _transfers(day)
    traffic = _traffic(day)
    backup = _backup()
    evidence = _backup_evidence()
    drill = _drill()
    integrity = _integrity()
    anomalies = _anomalies(day)
    capacity_scan = _capacity_scan()
    reclaim = _reclaim(day)
    # 2.1.59：三项自检（设置 / 会话对账 / 端口核对）——只读汇总，偏差进弱提示，不新增告警
    selflines = _selflines()
    warnings: list[str] = []
    if availability.get("degraded"):
        warnings.append("处于只读降级")
    if availability.get("crash_streak"):
        warnings.append("连续崩溃 %d 次" % availability["crash_streak"])
    if backup and (not backup.get("verified_ok") or backup.get("stale")):
        warnings.append("备份未验真或已过期")
    # 2.1.33：本周备份证据不齐或不可还原，按等级进提示（缺证据照样提示，不用 0 顶替）
    # 目录里一份备份都没有时，上面那条「备份未验真或已过期」已经说清了，这里不重复占提示位；
    # 窗口里有备份但没验真/超期的，这条仍然要说（它讲的是「最近一周」而不是「有没有备份」）。
    # 2.1.38（Muse 2.1.33 尾巴）：抑制条件原来认的是「窗口内 0 份」，于是
    # 窗口外有旧备份（`backup_verify_stale_hours` 调大、最新那份已验真）时两条提示都不出现。
    # 现在只认「目录里一份备份都没有」（backups_total == 0），其余一律照实提示。
    _ev_no_backup = (evidence.get("level") == "missing"
                     and int(evidence.get("backups_total") or 0) == 0
                     and bool(backup))
    if evidence.get("level") in ("bad", "missing") and not _ev_no_backup:
        warnings.append(("本周备份证据：%s" % (evidence.get("headline") or "缺证据"))[:80])
    elif evidence.get("level") == "warn":
        warnings.append(("本周备份证据有缺口：%s" % (evidence.get("headline") or ""))[:80])
    # 2.1.26：演练没过、或长期没跑成功，都属于「真出事时不知道能不能恢复」
    if drill.get("available") and drill.get("overdue"):
        warnings.append("还原演练已过期（%s）" % (drill.get("last") or "从未跑过"))
    elif drill.get("available") and drill.get("ok") is False:
        warnings.append("还原演练未通过：%s" % (drill.get("headline") or "")[:60])
    elif not drill.get("available") and drill.get("enabled") and backup:
        warnings.append("还原演练尚未跑过")
    if integrity and integrity.get("available") is False:
        warnings.append("完整性体检尚未跑过")
    elif integrity and not integrity.get("db_ok", True):
        warnings.append("数据库体检未通过")
    if integrity and integrity.get("drift"):
        warnings.append("对账偏差 %d 项" % integrity["drift"])
    for item in anomalies:
        if item.get("level") == "P1":
            warnings.append("P1 异常：%s × %d" % (item["event"], item["count"]))
    # 2.1.42：容量统计退化成保守口径时，配额判定会慢且可能看到旧数字，必须说出来
    if capacity_scan.get("degraded") and capacity_scan.get("hint"):
        warnings.append(capacity_scan["hint"][:80])
    # 2.1.45：弱提示单独成列——它不是告警，不参与 ok 判定（ok = not warnings）
    notes = []
    if capacity_scan.get("note"):
        notes.append(capacity_scan["note"][:120])
    # 2.1.47：回收器当轮判断做不成时，把它明说（弱提示，不判红——它反而说明没误回收）
    if reclaim.get("note"):
        notes.append(reclaim["note"][:120])
    # 2.1.59：三项自检里点名了的那几行进弱提示（不参与 ok 判定，也不重复进 warnings）
    for text in selflines.get("notes") or []:
        notes.append(str(text)[:120])
    return {
        "day": day,
        "generated_at": _now_text(),
        "ok": not warnings,
        "warnings": warnings[:6],
        "notes": notes,
        "availability": availability,
        "transfers": transfers,
        "traffic": traffic,
        "capacity": _capacity(),
        "capacity_scan": capacity_scan,
        "reclaim": reclaim,
        "selflines": selflines,
        "anomalies": anomalies,
        "backup": backup,
        "backup_evidence": evidence,
        "drill": drill,
        "integrity": integrity,
    }


# ------------------------------------------------------------------ 生成与读取
def generate(day: str | None = None, force: bool = False) -> dict[str, Any]:
    day = day or _today()
    path = path_of(day)
    if path.exists() and not force:
        return {"skipped": True, "reason": "%s 的日报已存在" % day, "day": day}
    report = collect(day)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except OSError:
        log.warning("写健康日报失败：%s", path, exc_info=True)
        return {"skipped": False, "ok": False, "error": "写日报文件失败", "day": day}
    try:
        db.audit("daily_report", username=ACTOR,
                 detail=("生成 %s 健康日报：%s" % (day, "正常" if report["ok"] else
                                                 "；".join(report["warnings"][:3]))),
                 success=report["ok"])
    except Exception:  # noqa: BLE001
        log.debug("写日报审计失败", exc_info=True)
    return {"skipped": False, "day": day, "report": report}


def get(day: str) -> dict[str, Any]:
    path = path_of(day)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("健康日报损坏：%s", path)
        return {}
    return data if isinstance(data, dict) else {}


def days(limit: int = 14) -> list[str]:
    root = _dir()
    if not root.exists():
        return []
    names = [p.stem for p in root.glob("*.json") if p.stem[:4].isdigit()]
    return sorted(names, reverse=True)[:max(1, limit)]


def list_reports(limit: int = 14) -> list[dict[str, Any]]:
    out = []
    for day in days(limit):
        data = get(day)
        if not data:
            continue
        traffic = data.get("traffic") or {}
        out.append({"day": day, "ok": bool(data.get("ok")),
                    "warnings": len(data.get("warnings") or []),
                    "up": traffic.get("up_text", "0 B"), "down": traffic.get("down_text", "0 B")})
    return out


def latest() -> dict[str, Any]:
    for day in days(1):
        data = get(day)
        if data:
            return data
    return {}


def prune(keep_days: int = KEEP_DAYS) -> int:
    root = _dir()
    if not root.exists():
        return 0
    cutoff = time.time() - max(1, keep_days) * 86400
    removed = 0
    for path in root.glob("*.json"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            log.debug("删除过期日报失败：%s", path)
    return removed


def summary() -> dict[str, Any]:
    """首页卡片用的摘要：今天（可能还没生成）、昨天与最近 7 天。"""
    today = _today()
    today_report = get(today)
    reports = list_reports(7)
    return {
        "enabled": enabled(),
        "hour": report_hour(),
        "today": today,
        "today_report": today_report,
        "generated": bool(today_report),
        "reports": reports,
        "keep_days": KEEP_DAYS,
    }


# ------------------------------------------------------------------ 维护入口
def run_daily() -> dict[str, Any]:
    """维护任务：到点且当天还没生成才生成一次。"""
    if not enabled():
        return {"skipped": True, "reason": "未启用健康日报"}
    now = datetime.now()
    if now.hour < report_hour():
        return {"skipped": True, "reason": "未到生成时间（%d 点）" % report_hour()}
    result = generate(now.strftime("%Y-%m-%d"))
    removed = prune()
    if removed:
        result["pruned"] = removed
    return result
