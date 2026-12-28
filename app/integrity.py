# -*- coding: utf-8 -*-
"""2.1.2 数据完整性对账（开着车也能体检）。

自用时没有任何外部监控，最常见的坏法不是「服务挂了」（2.1.1 已经能自己起来），
而是「服务好好的，但账已经不平了」：数据库文件损坏、审计链被改过、
快照登记了却找不到文件、回收站里躺着没人认领的文件。
这些都要等到用户报错才发现，而那时往往已经晚了一版。

这里做三件事，只读、可重复跑：

1. 数据库真体检：`PRAGMA quick_check(3)`（比 `integrity_check` 快一个量级，
   自用场景够用），异常顺带把 WAL 截断一次；
2. 审计链复核：`verify_audit_chain()` 逐行重算，断链指出第一处坏行；
3. 三方对账：版本快照 / 回收站 / 未完成上传，与磁盘实际文件核对，
   分成「登记在库、磁盘没有」与「磁盘有、库里没有」两份清单。

默认只报告、不动文件；要清理必须显式调 `apply_cleanup()`：
登记行删掉、孤儿文件移入 `quarantine/integrity-<时间>/`，不直接删。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from . import alerts
from . import database as db
from .config import DATA_DIR

log = logging.getLogger("integrity")

REPORT_NAME = "integrity.json"
REPORT_VERSION = 1
CATEGORY = "完整性对账"
ACTOR = "system"
KEEP_RUNS = 20
MAX_ITEMS = 200          # 每份清单最多列多少条，超出只给计数
SNAPSHOT_SUFFIX = ".bak"

_lock = threading.Lock()


# ------------------------------------------------------------------ 基础
def report_path() -> Path:
    return Path(DATA_DIR) / REPORT_NAME


def _now_text(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def enabled() -> bool:
    try:
        return db.get_setting("integrity_enabled", "1") == "1"
    except Exception:  # noqa: BLE001 - 设置读不到按默认开处理
        return True


def daily_enabled() -> bool:
    try:
        return db.get_setting("integrity_daily", "1") == "1"
    except Exception:  # noqa: BLE001
        return True


def _load() -> dict[str, Any]:
    path = report_path()
    if not path.exists():
        return {"version": REPORT_VERSION, "runs": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("完整性对账报告损坏，重建：%s", path)
        return {"version": REPORT_VERSION, "runs": []}
    if not isinstance(data, dict):
        return {"version": REPORT_VERSION, "runs": []}
    data.setdefault("runs", [])
    data.setdefault("version", REPORT_VERSION)
    return data


def _save(data: dict[str, Any]) -> None:
    path = report_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except OSError:
        log.warning("写完整性对账报告失败：%s", path, exc_info=True)


def last() -> dict[str, Any]:
    runs = _load().get("runs") or []
    return dict(runs[-1]) if runs else {}


def summary() -> dict[str, Any]:
    """给页面用的一层摘要：结论、时间、四项计数与最近一次清单。"""
    report = last()
    if not report:
        return {"available": False, "enabled": enabled(), "daily": daily_enabled()}
    at = float(report.get("at") or 0)
    return {
        "available": True,
        "enabled": enabled(),
        "daily": daily_enabled(),
        "at": report.get("at_text", ""),
        "age_text": (("%d 分钟前" % int((time.time() - at) / 60)) if at else "未知"),
        "trigger": report.get("trigger", ""),
        "ok": bool(report.get("ok")),
        "db": report.get("db") or {},
        "audit": report.get("audit") or {},
        "drift": report.get("drift") or {},
        "elapsed_ms": report.get("elapsed_ms", 0),
        "restore_hint": report.get("restore_hint") or {},
    }


def reset_for_tests() -> None:
    try:
        report_path().unlink()
    except OSError:
        log.debug("reset_for_tests：报告文件不存在")


# ------------------------------------------------------------------ 单项检查
def check_db() -> dict[str, Any]:
    started = time.perf_counter()
    result = db.db_integrity_check()
    return {"ok": bool(result.get("ok")), "detail": str(result.get("detail") or "")[:500],
            "elapsed_ms": int((time.perf_counter() - started) * 1000)}


def check_audit() -> dict[str, Any]:
    started = time.perf_counter()
    result = db.verify_audit_chain()
    out = {"ok": bool(result.get("ok")), "checked": int(result.get("checked") or 0),
           "bad_id": result.get("bad_id"),
           "elapsed_ms": int((time.perf_counter() - started) * 1000)}
    if not out["ok"]:
        out["detail"] = ("审计链在 id=%s 断开（期望 %s…，实际 %s…）"
                         % (result.get("bad_id"),
                            str(result.get("expected") or "")[:12],
                            str(result.get("actual") or "")[:12]))
    return out


def _files_under(root: Path, suffix: str = "", skip_part: bool = True) -> list[Path]:
    if not root.exists():
        return []
    out: list[Path] = []
    for item in root.rglob("*"):
        try:
            is_file = item.is_file()
        except OSError:
            log.debug("扫描目录项失败：%s", item)
            is_file = False
        if not is_file:
            continue
        if skip_part and item.name.endswith(".part"):
            continue
        if suffix and not item.name.endswith(suffix):
            continue
        out.append(item)
    return out


def reconcile() -> dict[str, Any]:
    """三类对象与磁盘对账。只读：不删行、不动文件。"""
    result: dict[str, Any] = {
        "snapshot_missing": [], "snapshot_orphan": [], "snapshot_unregistered": 0,
        "recycle_missing": [], "recycle_orphan": [], "recycle_unregistered": 0,
        "pending_missing": [], "pending_missing_count": 0,
        "counts": {},
    }
    versions_root = Path(DATA_DIR) / "versions"
    recycle_root = Path(DATA_DIR) / "recycle"

    # 1) 版本快照
    try:
        with db.connect() as con:
            snap_rows = [dict(r) for r in con.execute(
                "SELECT id, group_id, vpath, stored_path, size FROM version_snapshots")]
    except Exception:  # noqa: BLE001 - 表坏了由数据库体检负责报告
        log.warning("读取版本快照登记失败", exc_info=True)
        snap_rows = []
    registered: set[str] = set()
    for row in snap_rows:
        stored = str(row.get("stored_path") or "")
        registered.add(os.path.normcase(stored))
        path = Path(stored)
        try:
            exists = path.is_file()
            size = path.stat().st_size if exists else -1
        except OSError:
            exists, size = False, -1
        if not exists or size != int(row.get("size") or 0):
            result["snapshot_missing"].append({
                "id": row.get("id"), "vpath": row.get("vpath"), "file": path.name,
                "reason": "文件不存在" if not exists else "大小不一致（登记 %s，实际 %s）"
                          % (row.get("size"), size),
            })
    orphan_files = [p for p in _files_under(versions_root, SNAPSHOT_SUFFIX)
                    if os.path.normcase(str(p)) not in registered]
    result["snapshot_orphan"] = [{"file": p.name, "size": p.stat().st_size}
                                 for p in orphan_files[:MAX_ITEMS]]
    result["snapshot_unregistered"] = max(0, len(orphan_files) - MAX_ITEMS)

    # 2) 回收站：只有 pending（未还原）的登记才应该对应磁盘文件
    try:
        with db.connect() as con:
            rec_rows = [dict(r) for r in con.execute(
                "SELECT id, name, stored_path, size, restored_at FROM recycle_items")]
    except Exception:  # noqa: BLE001
        log.warning("读取回收站登记失败", exc_info=True)
        rec_rows = []
    rec_registered: set[str] = set()
    for row in rec_rows:
        stored = str(row.get("stored_path") or "")
        rec_registered.add(os.path.normcase(stored))
        if row.get("restored_at"):
            continue
        path = Path(stored)
        try:
            exists = path.is_file()
        except OSError:
            exists = False
        if not exists:
            result["recycle_missing"].append({"id": row.get("id"), "name": row.get("name"),
                                              "reason": "登记在库，磁盘上没有"})
    rec_orphans = [p for p in _files_under(recycle_root)
                   if os.path.normcase(str(p)) not in rec_registered]
    result["recycle_orphan"] = [{"file": p.name, "size": p.stat().st_size}
                                for p in rec_orphans[:MAX_ITEMS]]
    result["recycle_unregistered"] = max(0, len(rec_orphans) - MAX_ITEMS)

    # 3) 未完成上传：登记为 broken 的记录必须有半截文件，否则是账上幽灵
    try:
        broken = db.pending_list("broken", limit=10000)
    except Exception:  # noqa: BLE001
        log.warning("读取未完成上传失败", exc_info=True)
        broken = []
    for row in broken:
        path = Path(str(row.get("local_path") or ""))
        try:
            exists = path.is_file()
            size = path.stat().st_size if exists else -1
        except OSError:
            exists, size = False, -1
        if not exists:
            result["pending_missing"].append({"id": row.get("id"),
                                             "vpath": row.get("vpath"),
                                             "reason": "登记在库，半截文件已不在"})
        elif size < int(row.get("bytes_done") or 0):
            result["pending_missing"].append({
                "id": row.get("id"), "vpath": row.get("vpath"),
                "reason": "磁盘 %s 字节少于已记的 %s 字节（写坏或被截断）"
                          % (size, row.get("bytes_done")),
            })
    pending_total = len(result["pending_missing"])
    result["pending_missing"] = result["pending_missing"][:MAX_ITEMS]
    result["pending_missing_count"] = pending_total

    result["counts"] = {
        "snapshot_missing": len(result["snapshot_missing"]),
        "snapshot_orphan": len(result["snapshot_orphan"]) + result["snapshot_unregistered"],
        "recycle_missing": len(result["recycle_missing"]),
        "recycle_orphan": len(result["recycle_orphan"]) + result["recycle_unregistered"],
        "pending_missing": len(result["pending_missing"]),
    }
    result["total"] = sum(result["counts"].values())
    result["ok"] = result["total"] == 0
    return result


# ------------------------------------------------------------------ 自愈建议
def restore_hint() -> dict[str, Any]:
    """数据库坏到这个程度时，最近一份「已验真」的备份就是唯一出路。"""
    try:
        from . import backupwatch
        records = backupwatch.records()
    except Exception:  # noqa: BLE001
        return {}
    for row in reversed(list(records or [])):
        if row.get("verified_ok"):
            return {"name": row.get("name", ""), "created_at": row.get("created_at", ""),
                    "verified_at": row.get("verified_at", "")}
    return {}


# ------------------------------------------------------------------ 主入口
def run(trigger: str = "manual") -> dict[str, Any]:
    """跑一遍完整体检，结论存档并发告警。"""
    started = time.perf_counter()
    db_result = check_db()
    audit_result = check_audit()
    drift = reconcile()
    ok = bool(db_result.get("ok")) and bool(audit_result.get("ok"))
    hint = {} if ok else restore_hint()
    report = {
        "version": REPORT_VERSION,
        "at": time.time(),
        "at_text": _now_text(),
        "day": _today(),
        "trigger": trigger,
        "ok": ok,
        "db": db_result,
        "audit": audit_result,
        "drift": drift,
        "restore_hint": hint,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    with _lock:
        data = _load()
        data["runs"] = (data.get("runs") or [])[-KEEP_RUNS + 1:] + [report]
        data["version"] = REPORT_VERSION
        _save(data)
    try:
        _notify(report)
    except Exception:  # noqa: BLE001 - 告警失败不影响体检结论
        log.warning("完整性告警投递失败", exc_info=True)
    detail = ("数据库 %s；审计链 %s（%d 行）；对账偏差 %d 项%s"
              % ("正常" if db_result.get("ok") else "异常",
                 "完整" if audit_result.get("ok") else "断开",
                 audit_result.get("checked", 0), drift.get("total", 0),
                 ("；建议从备份 %s 恢复" % hint.get("name")) if hint else ""))
    try:
        db.audit("integrity_check", username=ACTOR, detail=detail[:400], success=ok)
    except Exception:  # noqa: BLE001
        log.debug("写完整性审计失败", exc_info=True)
    return report


def _notify(report: dict[str, Any]) -> None:
    db_result = report.get("db") or {}
    audit_result = report.get("audit") or {}
    drift = report.get("drift") or {}
    hint = report.get("restore_hint") or {}
    if db_result.get("ok"):
        alerts.resolve_event("integrity_fail", username=ACTOR, detail="数据库完整性")
    else:
        alerts.notify_event("integrity_fail", username=ACTOR, success=False,
                            detail=("数据库体检未通过：%s%s"
                                    % (db_result.get("detail", ""),
                                       ("；可从备份 %s 恢复" % hint.get("name")) if hint else "")),
                            level="P1")
    if audit_result.get("ok"):
        alerts.resolve_event("audit_chain_broken", username=ACTOR, detail="审计链完整")
    else:
        alerts.notify_event("audit_chain_broken", username=ACTOR, success=False,
                            detail=audit_result.get("detail") or "审计链断开", level="P1")
    if int(drift.get("total") or 0) == 0:
        alerts.resolve_event("reconcile_drift", username=ACTOR, detail="对账无偏差")
    else:
        counts = drift.get("counts") or {}
        alerts.notify_event("reconcile_drift", username=ACTOR, success=False,
                            detail=("对账偏差 %d 项（快照缺文件 %d / 快照孤儿 %d / 回收站缺文件 %d / "
                                    "回收站孤儿 %d / 未完成上传异常 %d）"
                                    % (drift.get("total", 0),
                                       counts.get("snapshot_missing", 0),
                                       counts.get("snapshot_orphan", 0),
                                       counts.get("recycle_missing", 0),
                                       counts.get("recycle_orphan", 0),
                                       counts.get("pending_missing", 0))),
                            level="P2")


def run_daily() -> dict[str, Any]:
    """维护任务入口：一天只跑一次，跨重启也不重复。"""
    if not enabled() or not daily_enabled():
        return {"skipped": True, "reason": "未启用完整性体检"}
    if last().get("day") == _today():
        return {"skipped": True, "reason": "今天已经体检过"}
    return {"skipped": False, "report": run(trigger="daily")}


# ------------------------------------------------------------------ 清理
def _quarantine_dir() -> Path:
    return Path(DATA_DIR) / "quarantine" / ("integrity-" + time.strftime("%Y%m%d-%H%M%S"))


def apply_cleanup(kinds: Iterable[str] = ("snapshots", "recycle", "pending")) -> dict[str, Any]:
    """按上一次报告的偏差执行清理。

    - 「登记在库、磁盘没有」→ 删登记行（快照 / 回收站 / 未完成上传）；
    - 「磁盘有、库里没有」→ 移入 quarantine/integrity-<时间>/，不直接删，
      万一删错了还能找回来。
    """
    kinds = tuple(kinds)
    report = last()
    if not report:
        return {"ok": False, "detail": "还没有体检报告，先跑一次检查"}
    drift = report.get("drift") or {}
    dest = _quarantine_dir()
    removed_rows = 0
    moved_files = 0
    errors: list[str] = []
    try:
        with db.connect() as con:
            if "snapshots" in kinds:
                for item in drift.get("snapshot_missing") or []:
                    cur = con.execute("DELETE FROM version_snapshots WHERE id=?",
                                       (item.get("id"),))
                    removed_rows += max(0, cur.rowcount)
                for item in drift.get("snapshot_orphan") or []:
                    src = Path(DATA_DIR) / "versions"
                    hit = _find_by_name(src, str(item.get("file") or ""))
                    if hit is None:
                        continue
                    dest.mkdir(parents=True, exist_ok=True)
                    try:
                        shutil.move(str(hit), str(dest / hit.name))
                        moved_files += 1
                    except OSError as exc:
                        errors.append("移动 %s 失败：%s" % (hit.name, exc))
            if "recycle" in kinds:
                for item in drift.get("recycle_missing") or []:
                    cur = con.execute("DELETE FROM recycle_items WHERE id=?",
                                      (item.get("id"),))
                    removed_rows += max(0, cur.rowcount)
                for item in drift.get("recycle_orphan") or []:
                    src = Path(DATA_DIR) / "recycle"
                    hit = _find_by_name(src, str(item.get("file") or ""))
                    if hit is None:
                        continue
                    dest.mkdir(parents=True, exist_ok=True)
                    try:
                        shutil.move(str(hit), str(dest / hit.name))
                        moved_files += 1
                    except OSError as exc:
                        errors.append("移动 %s 失败：%s" % (hit.name, exc))
            if "pending" in kinds:
                for item in drift.get("pending_missing") or []:
                    cur = con.execute("DELETE FROM pending_uploads WHERE id=?",
                                      (item.get("id"),))
                    removed_rows += max(0, cur.rowcount)
    except Exception as exc:  # noqa: BLE001 - 清理失败要把原因说清
        log.warning("完整性清理失败", exc_info=True)
        return {"ok": False, "detail": "清理失败：%s" % exc}
    try:
        db.audit("integrity_cleanup", username=ACTOR,
                 detail=("清理偏差：删除登记 %d 行，移入隔离 %d 个文件%s"
                         % (removed_rows, moved_files,
                            ("；错误：" + "；".join(errors[:3])) if errors else "")),
                 success=not errors)
    except Exception:  # noqa: BLE001
        log.debug("写清理审计失败", exc_info=True)
    return {"ok": True, "removed_rows": removed_rows, "moved_files": moved_files,
            "quarantine": str(dest) if moved_files else "", "errors": errors}


def _find_by_name(root: Path, name: str) -> Path | None:
    if not name:
        return None
    for item in _files_under(root):
        if item.name == name:
            return item
    return None
