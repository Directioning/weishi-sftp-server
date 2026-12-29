"""备份台账与自动验真（2.1.0）。

自用场景最怕的不是「没备份」，而是「备份是坏的」：文件在、zip 能打开，但真到要恢复时才发现
数据库读不出来、条数对不上。原来只有手动点「恢复演练」这一条路，没人点就等于从来没验证过。

这里把「备份存在」升级成「备份被验证过」：

- 每次自动备份之后（默认开启），对新备份真跑一次恢复演练：解包到临时目录、打开数据库、
  核对表与条数、加载主机密钥，全程不动生产数据；
- 结论写进备份台账 `data/backup_verify.json`，按文件名记：大小、生成时间、验真时间、耗时、
  结论、第一个失败项；
- 最新备份超过设定小时数没更新 → P2 告警 `backup_stale`，恢复后自动「已恢复」；
- 最新备份验真失败 → P1 告警 `backup_verify_fail`（自用时这是最高优先级：手里可能已经没有可用备份）；
- 管理台「备份台账」一屏看清：哪一份验证过、哪一份只是躺在那儿。

设计上不引入新依赖，也不改数据库结构：台账是数据目录里的一个 JSON，坏了就重建（不影响恢复）。
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import alerts, autobackup, backup, database as db
from .config import DATA_DIR

log = logging.getLogger("backupwatch")

LEDGER_NAME = "backup_verify.json"
LEDGER_VERSION = 1
CATEGORY = "备份验真"
ACTOR = "system"
DEFAULT_STALE_HOURS = 36
MIN_STALE_HOURS = 1
MAX_STALE_HOURS = 24 * 30
# 2.1.21：异地留档提醒。本机备份再多，机器本身坏了一样全没，所以另记一笔「拷到别处是哪天」。
OFFSITE_LAST_KEY = "backup_offsite_last"
OFFSITE_DAYS_KEY = "backup_offsite_days"
DEFAULT_OFFSITE_DAYS = 7
MAX_OFFSITE_DAYS = 365


def ledger_path() -> Path:
    return DATA_DIR / LEDGER_NAME


def stale_hours() -> int:
    value = db.get_int_setting("backup_verify_stale_hours", DEFAULT_STALE_HOURS)
    return max(MIN_STALE_HOURS, min(MAX_STALE_HOURS, value))


def enabled() -> bool:
    return db.get_setting("backup_verify_enabled", "1") == "1"


def _load() -> dict[str, Any]:
    path = ledger_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": LEDGER_VERSION, "items": {}}
    if not isinstance(data, dict):
        return {"version": LEDGER_VERSION, "items": {}}
    data.setdefault("version", LEDGER_VERSION)
    if not isinstance(data.get("items"), dict):
        data["items"] = {}
    return data


def _save(data: dict[str, Any]) -> None:
    path = ledger_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except OSError:
        log.warning("备份台账写入失败（不影响备份与恢复）：%s", path)


def _stamp(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d %H:%M:%S")


def files() -> list[dict[str, Any]]:
    """备份目录里的文件，按时间从旧到新（list_backups 已按文件名排序）。"""
    return autobackup.list_backups()


def _newest(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not items:
        return None
    best = None
    best_mtime = -1.0
    for item in items:
        try:
            mtime = os.path.getmtime(item["path"])
        except OSError:
            log.warning("读取备份修改时间失败，跳过该文件：%s", item.get("path"))
            continue
        if mtime > best_mtime:
            best, best_mtime = item, mtime
    return best


def records() -> list[dict[str, Any]]:
    """台账视图：每份备份 + 验真状态（verified / failed / unverified），新的在前。"""
    data = _load()
    items = files()
    rows: list[dict[str, Any]] = []
    for item in items:
        rec = data["items"].get(item["name"]) or {}
        if not rec:
            status = "unverified"
        elif rec.get("ok"):
            status = "verified"
        else:
            status = "failed"
        rows.append({
            "name": item["name"],
            "path": item["path"],
            "size": item["size"],
            "size_text": _size_text(item["size"]),
            "created": item["mtime"],
            "status": status,
            "verified_at": rec.get("verified_at", ""),
            "seconds": rec.get("seconds"),
            "checks": rec.get("checks"),
            "detail": rec.get("detail", ""),
            "failed_item": rec.get("failed_item", ""),
        })
    rows.reverse()
    return rows


def _size_text(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} 字节"


# ---------------- 2.1.21：异地留档 ----------------
def offsite_days() -> int:
    """异地留档的提醒周期（天）；0 表示关掉这条提醒。"""
    value = db.get_int_setting(OFFSITE_DAYS_KEY, DEFAULT_OFFSITE_DAYS)
    return max(0, min(MAX_OFFSITE_DAYS, value))


def offsite_last() -> str:
    return (db.get_setting(OFFSITE_LAST_KEY, "") or "").strip()


def _days_since(stamp: str, today: datetime | None = None) -> int | None:
    """「登记日期」到今天的整日差；日期解析不了返回 None（按未登记处理）。"""
    today = (today or datetime.now()).date()
    try:
        when = datetime.strptime(stamp[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    return (today - when).days


def offsite_state(now: datetime | None = None) -> dict[str, Any]:
    """异地留档状态：周期、上次登记日期、距今天数、是否逾期。

    判定口径（写在这里以免以后被改乱）：

    * 周期 0 → 关闭提醒，永远不逾期（用户明确不想被提醒这件事）；
    * 从来没登记过 → 逾期，说明「还没拷出去过」；
    * 备份目录里一份备份都没有 → 不单独提醒异地（先解决「有没有备份」）；
    * 其余按「距上次登记的天数 > 周期」判逾期，正好等于周期那天不催。
    """
    limit = offsite_days()
    last = offsite_last()
    age = _days_since(last, now)
    if limit == 0:
        return {"enabled": False, "days": 0, "last": last, "age_days": age,
                "overdue": False, "detail": "异地留档提醒已关闭"}
    if not files():
        return {"enabled": True, "days": limit, "last": last, "age_days": age,
                "overdue": False, "detail": "备份目录里还没有备份，先让自动备份跑一次"}
    if age is None:
        return {"enabled": True, "days": limit, "last": last, "age_days": None,
                "overdue": True,
                "detail": f"还没有登记过异地留档（提醒周期 {limit} 天）："
                          "备份只在本机，机器坏了就一起没了"}
    overdue = age > limit
    if overdue:
        detail = f"上次异地留档是 {age} 天前（提醒周期 {limit} 天）：备份只在本机，建议拷一份到别处"
    else:
        detail = f"上次异地留档是 {age} 天前（周期 {limit} 天），在窗口内"
    return {"enabled": True, "days": limit, "last": last, "age_days": age,
            "overdue": overdue, "detail": detail}


def mark_offsite(note: str = "", actor: str = ACTOR,
                 now: datetime | None = None) -> dict[str, Any]:
    """登记「已经拷到别处」：写日期、留审计、把提醒恢复掉。"""
    stamp = (now or datetime.now()).strftime("%Y-%m-%d")
    db.set_settings({OFFSITE_LAST_KEY: stamp})
    detail = f"登记异地留档：{stamp}"
    if (note or "").strip():
        detail += f"，备注：{note.strip()[:120]}"
    db.audit("backup_offsite_mark", username=actor or ACTOR, detail=detail[:400])
    sent = notify()
    return {"ok": True, "date": stamp, "detail": detail, "alerts": sent}


def verify_file(path: Path, *, audit: bool = True) -> dict[str, Any]:
    """对指定备份文件跑一次真恢复演练并记账。任何异常都不抛出，结论里说明。"""
    path = Path(path)
    started = time.time()
    stamp = _stamp(started)
    record: dict[str, Any] = {"name": path.name, "ok": False, "verified_at": stamp,
                              "failed_item": "", "detail": "", "checks": 0,
                              "seconds": 0.0, "size": 0, "mtime": 0.0}
    try:
        blob = path.read_bytes()
    except OSError as exc:
        record["detail"] = f"读取备份失败：{type(exc).__name__}"
        record["failed_item"] = "读取备份文件"
        return _finish(record, started, path, audit)
    record["size"] = len(blob)
    try:
        result = backup.drill_restore(blob)
    except Exception as exc:  # noqa: BLE001
        record["detail"] = f"演练异常：{type(exc).__name__}: {exc}"[:200]
        record["failed_item"] = "演练执行"
        return _finish(record, started, path, audit)
    checks = result.get("checks") or []
    bad = [c for c in checks if not c.get("ok")]
    record["ok"] = bool(result.get("ok"))
    record["checks"] = len(checks)
    record["failed_item"] = bad[0].get("item", "") if bad else ""
    record["detail"] = (bad[0].get("detail", "") if bad
                        else f"{len(checks)} 项检查全部通过，可安全用于恢复")
    if bad:
        record["detail"] = f"{record['failed_item']}：{record['detail']}"[:200]
    return _finish(record, started, path, audit)


def _finish(record: dict[str, Any], started: float, path: Path,
            audit: bool) -> dict[str, Any]:
    record["seconds"] = round(time.time() - started, 2)
    try:
        record["mtime"] = os.path.getmtime(path)
    except OSError:
        record["mtime"] = 0.0
    data = _load()
    data["items"][record["name"]] = record
    _save(data)
    prune()
    if audit:
        detail = (f"{record['name']}：{'通过' if record['ok'] else '未通过'}，"
                  f"{record['checks']} 项，{record['seconds']} 秒")
        if not record["ok"] and record["detail"]:
            detail += f"，{record['detail']}"
        db.audit("backup_verify", username=ACTOR, path=record["name"],
                 detail=detail[:400], success=bool(record["ok"]))
    log.info("备份验真 %s：ok=%s，%s 秒", record["name"], record["ok"], record["seconds"])
    notify()
    return record


def verify_latest(force: bool = False) -> dict[str, Any] | None:
    """验真最新一份备份。已验过且文件没变时跳过（force 强制重跑）。"""
    newest = _newest(files())
    if not newest:
        return None
    if not force:
        rec = _load()["items"].get(newest["name"]) or {}
        if rec and rec.get("ok") and abs(float(rec.get("mtime") or 0) -
                                         os.path.getmtime(newest["path"])) < 1:
            return rec
    return verify_file(Path(newest["path"]))


def verify_after_backup() -> dict[str, Any]:
    """自动备份之后调用：开关关着就跳过，否则验真最新一份。"""
    if not enabled():
        return {"ok": True, "skipped": True, "reason": "自动验真未启用"}
    record = verify_latest()
    if record is None:
        return {"ok": False, "skipped": True, "reason": "备份目录里还没有备份"}
    return record


def age_hours(now: float | None = None) -> float | None:
    newest = _newest(files())
    if not newest:
        return None
    try:
        mtime = os.path.getmtime(newest["path"])
    except OSError:
        return None
    return round(((now or time.time()) - mtime) / 3600.0, 1)


def stale(now: float | None = None) -> dict[str, Any]:
    hours = age_hours(now)
    limit = stale_hours()
    if hours is None:
        return {"ok": False, "name": "", "hours": None, "threshold": limit,
                "detail": "备份目录里还没有任何备份"}
    newest = _newest(files()) or {}
    return {"ok": hours <= limit, "name": newest.get("name", ""), "hours": hours,
            "threshold": limit,
            "detail": (f"最新备份 {hours} 小时前（阈值 {limit} 小时）" if hours > limit
                       else f"最新备份 {hours} 小时前，在 {limit} 小时窗口内")}


def summary(now: float | None = None) -> dict[str, Any]:
    rows = records()
    verified = [r for r in rows if r["status"] == "verified"]
    failed = [r for r in rows if r["status"] == "failed"]
    latest = rows[0] if rows else None
    state = stale(now)
    offsite = offsite_state(now)
    if not rows:
        headline = "还没有备份"
        level = "off"
    elif latest and latest["status"] == "failed":
        headline = f"最新备份验真未通过（{latest['failed_item'] or '未知项'}）"
        level = "bad"
    elif not state["ok"]:
        headline = f"最新备份已 {state['hours']} 小时未更新（阈值 {state['threshold']} 小时）"
        level = "warn"
    elif latest and latest["status"] == "unverified":
        headline = "最新备份尚未验真"
        level = "warn"
    elif offsite["overdue"]:
        headline = "备份已可用，但还没异地留档"
        level = "warn"
    else:
        headline = f"最新备份已验真可用（{latest['verified_at']}）"
        level = "good"
    return {
        "total": len(rows),
        "verified": len(verified),
        "failed": len(failed),
        "unverified": len([r for r in rows if r["status"] == "unverified"]),
        "latest": latest,
        "latest_verified": bool(latest and latest["status"] == "verified"),
        "age_hours": state["hours"],
        "stale": not state["ok"],
        "stale_detail": state["detail"],
        "threshold": state["threshold"],
        "enabled": enabled(),
        "offsite": offsite,
        "headline": headline,
        "level": level,
        "rows": rows,
    }


# ---------------- 2.1.33：本周备份证据 ----------------
WEEK_SECONDS = 7 * 86400
MISSING_TEXT = "缺证据"


def _hours_between(later: float, earlier: float) -> float:
    return round(max(0.0, (later - earlier) / 3600.0), 1)


def weekly_evidence(now: float | None = None) -> dict[str, Any]:
    """把「自动备份 + 恢复演练」的结论合成一条本周备份证据（2.1.33）。

    为什么单独做一条：单个指标各自都对，也说明不了「这周真出事能不能恢复」。
    作者要看的是三句话——最近一次成功备份是什么时候、本周最旧那份到底能不能还原、
    备份有没有拷到别的机器上。三条里任何一条没证据，必须写「缺证据」，
    不能拿 0 或者「看起来有文件」顶替，否则等于用假证据下结论。

    判定口径（写死在这里，避免以后被改乱）：
    - 窗口 = 最近 7 天（`WEEK_SECONDS`），只认窗口内的备份；
    - 「最近成功」= 窗口内最新一份**验真通过**的备份；没有就写缺证据；
    - 「最旧可还原」= 窗口内最旧一份的验真状态：通过→可还原、失败→不可还原、
      没验过→缺证据（不猜它能还原）；
    - 「异地留档」沿用 2.1.21 的口径（周期 0 视为关掉提醒）；
    - 汇总等级：有备份但最旧那份不可还原 → bad；缺任何一项证据或异地逾期 → warn/missing；
      三件齐备 → good。目录里一份备份都没有 → missing（不是 bad，先解决「有没有」）。
    """
    now = now or time.time()
    rows = records()          # 新的在前
    # 台账里的 created 是格式化字符串（给人看的），判窗口要用文件真实 mtime
    stamp_of: dict[str, float] = {}
    for row in rows:
        try:
            stamp_of[row["name"]] = os.path.getmtime(row["path"])
        except OSError:
            log.warning("读取备份修改时间失败，跳过该文件：%s", row.get("name"))
    window = sorted([r for r in rows
                     if stamp_of.get(r["name"]) is not None
                     and stamp_of[r["name"]] >= now - WEEK_SECONDS],
                    key=lambda r: stamp_of[r["name"]])   # 按真实时间从旧到新
    missing: list[str] = []
    if not rows:
        missing.append("备份目录里没有任何备份")
    elif not window:
        missing.append("最近 7 天没有新备份")

    latest_ok = next((r for r in reversed(window) if r["status"] == "verified"), None)
    if window and latest_ok is None:
        failed = [r for r in window if r["status"] == "failed"]
        missing.append("最近 7 天没有验真通过的备份" +
                       ("（有 %d 份验真未通过）" % len(failed) if failed else ""))

    oldest = window[0] if window else None
    oldest_restorable: bool | None = None
    if oldest:
        if oldest["status"] == "verified":
            oldest_restorable = True
        elif oldest["status"] == "failed":
            oldest_restorable = False
        else:
            missing.append("本周最旧一份（%s）还没验真" % oldest["name"])

    offsite = offsite_state(datetime.fromtimestamp(now))
    offsite_evidence = bool(offsite.get("age_days") is not None) and bool(offsite.get("last"))
    if offsite.get("enabled") and not offsite_evidence and rows:
        missing.append("异地留档从没登记过")

    if not rows:
        level, headline = "missing", "本周没有备份证据：备份目录里一份备份都没有"
    elif oldest_restorable is False:
        level = "bad"
        headline = "本周备份证据不成立：最旧一份（%s）还原演练未通过" % oldest["name"]
    elif latest_ok is None:
        level = "missing"
        headline = "本周备份证据不全：%s" % "；".join(missing[:2])
    elif missing or offsite.get("overdue"):
        level = "warn"
        headline = ("本周备份可用，但有缺口：%s"
                    % "；".join(missing[:2] if missing else ["异地留档已逾期"]))
    else:
        level = "good"
        headline = "本周备份证据齐备：最近成功 %s，最旧一份可还原，异地留档在窗口内" % (
            latest_ok.get("verified_at") or "")

    # 三句话给人看：每条都明确写「缺证据」而不是 0
    if latest_ok is None:
        latest_line = "最近成功备份：%s" % MISSING_TEXT
        latest_hours = None
    else:
        latest_hours = _hours_between(now, stamp_of.get(latest_ok["name"]) or 0.0)
        latest_line = "最近成功备份：%s（%s 小时前，验真通过 %s）" % (
            latest_ok["name"], latest_hours, latest_ok.get("verified_at") or "")
    if oldest is None:
        oldest_line = "本周最旧一份：%s" % MISSING_TEXT
    elif oldest_restorable is True:
        oldest_line = "本周最旧一份：%s，可还原（%s 验真通过）" % (
            oldest["name"], oldest.get("verified_at") or "")
    elif oldest_restorable is False:
        oldest_line = "本周最旧一份：%s，不可还原（%s）" % (
            oldest["name"], oldest.get("failed_item") or oldest.get("detail") or "演练未通过")
    else:
        oldest_line = "本周最旧一份：%s，%s（还没验真，不猜它能还原）" % (
            oldest["name"], MISSING_TEXT)
    if not offsite.get("enabled"):
        offsite_line = "异地留档：提醒已关闭（按用户设置，不催）"
    elif offsite.get("age_days") is None:
        offsite_line = "异地留档：%s（从没登记过）" % MISSING_TEXT
    elif offsite.get("overdue"):
        offsite_line = "异地留档：已逾期（%s 天前登记，周期 %s 天）" % (
            offsite["age_days"], offsite["days"])
    else:
        offsite_line = "异地留档：%s 天前登记，在 %s 天窗口内" % (
            offsite["age_days"], offsite["days"])

    return {
        "window_days": 7,
        "level": level,
        "headline": headline,
        "lines": [latest_line, oldest_line, offsite_line],
        "missing": missing,
        "backups_total": len(rows),
        "backups_in_window": len(window),
        "latest_success": {
            "name": latest_ok["name"] if latest_ok else "",
            "verified_at": latest_ok.get("verified_at") if latest_ok else "",
            "age_hours": latest_hours,
        },
        "oldest": {
            "name": oldest["name"] if oldest else "",
            "created": _stamp(stamp_of[oldest["name"]]) if oldest and stamp_of.get(
                oldest["name"]) else "",
            "status": oldest["status"] if oldest else "",
            "restorable": oldest_restorable,
        },
        "offsite": {"enabled": bool(offsite.get("enabled")),
                    "last": offsite.get("last", ""),
                    "age_days": offsite.get("age_days"),
                    "days": offsite.get("days"),
                    "overdue": bool(offsite.get("overdue"))},
    }


def _resolve_all(event: str) -> bool:
    """把该事件的活动告警全部标记恢复。

    告警的活动 key 是「事件 + IP + 详情前 40 字」，同事件可能因为详情不同存在多条；
    这里按活动列表逐个还原原 key，避免条件恢复后仍挂着一条旧告警。
    """
    done = False
    for item in alerts.active_alerts():
        if item.get("event") != event:
            continue
        if alerts.resolve_event(event, username=ACTOR, ip=item.get("ip") or "",
                                detail=item.get("detail") or ""):
            done = True
    return done


def notify() -> dict[str, Any]:
    """按台账现状发告警：过期 P2、验真失败 P1，条件恢复时发「已恢复」。"""
    info = summary()
    sent: dict[str, str] = {}
    if info["stale"]:
        alerts.notify_event("backup_stale", username=ACTOR,
                            detail=info["stale_detail"], success=False, level="P2")
        sent["backup_stale"] = "sent"
    else:
        sent["backup_stale"] = "resolved" if _resolve_all("backup_stale") else "noop"
    latest = info["latest"]
    if latest and latest["status"] == "failed":
        alerts.notify_event("backup_verify_fail", username=ACTOR,
                            detail=f"{latest['name']}：{latest['detail']}"[:200],
                            success=False, level="P1")
        sent["backup_verify_fail"] = "sent"
    elif latest and latest["status"] == "verified":
        sent["backup_verify_fail"] = (
            "resolved" if _resolve_all("backup_verify_fail") else "noop")
    # 2.1.21：异地留档逾期。只提醒「有没有拷出去」，不改备份本身任何状态。
    offsite = info["offsite"]
    if offsite["overdue"]:
        alerts.notify_event("backup_offsite", username=ACTOR,
                            detail=offsite["detail"], success=False, level="P2")
        sent["backup_offsite"] = "sent"
    else:
        sent["backup_offsite"] = (
            "resolved" if _resolve_all("backup_offsite") else "noop")
    return sent


def prune() -> int:
    """删掉文件已经不在的台账条目，避免台账无限长。"""
    data = _load()
    alive = {item["name"] for item in files()}
    stale_names = [name for name in data["items"] if name not in alive]
    for name in stale_names:
        data["items"].pop(name, None)
    if stale_names:
        _save(data)
    return len(stale_names)
