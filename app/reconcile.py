# -*- coding: utf-8 -*-
"""2.1.6 崩溃后一致性收口（断电也能对上账）。

2.1.1 只保证「机器能起来」，不保证起来之后账是平的。断电/杀进程之后最常见的两种脏状态：

1. **记录说存在、磁盘没有**：`pending_uploads` 里留着一条未完成上传，指向的文件却没了
   （或被写成 0 字节）——续传页会一直挂着一条永远续不上的会话；
2. **磁盘有半截、记录已删**：组目录里躺着 `.part` 残片，库里没有任何登记
   ——没人认领、白占空间，还容易被误当成「损坏的文件」。

这里只做**对账**，默认只报告不动文件：

- `scan()` 扫两类偏差，产出清单与一句结论；
- `clean_records(kind)` 只删登记行（对应类型 1），不动磁盘；
- `adopt_orphans()` 给残片补一条 `broken` 登记，让它们回到续传/清理流程（对应类型 2），不动文件本身；
- 两种动作都写审计 `reconcile_clean` / `reconcile_adopt`；
- 本次若是崩溃后启动（心跳的启动原因不是计划内重启），结论里单独标一条「崩溃后首次对账」。
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import database as db
from . import heartbeat
from .config import DATA_DIR

log = logging.getLogger("reconcile")

REPORT_NAME = "reconcile.json"
REPORT_VERSION = 1
KEEP_RUNS = 30
MAX_ITEMS = 200
MAX_SCAN_FILES = 4000
RESIDUE_SUFFIXES = (".part", ".tmp", ".tmp-upload")


def report_path() -> Path:
    return Path(DATA_DIR) / REPORT_NAME


def _now_text(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d %H:%M:%S")


def _fmt_size(value: int) -> str:
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return ("%d %s" % (size, unit)) if unit == "B" else ("%.1f %s" % (size, unit))
        size /= 1024.0
    return "%.1f GB" % size


def _load() -> dict[str, Any]:
    path = report_path()
    if not path.exists():
        return {"version": REPORT_VERSION, "runs": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        log.debug("对账报告读取失败", exc_info=True)
        return {"version": REPORT_VERSION, "runs": []}
    if not isinstance(data, dict):
        return {"version": REPORT_VERSION, "runs": []}
    data.setdefault("version", REPORT_VERSION)
    data.setdefault("runs", [])
    return data


def _save(data: dict[str, Any]) -> None:
    path = report_path()
    runs = list(data.get("runs") or [])[-KEEP_RUNS:]
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps({"version": REPORT_VERSION, "runs": runs},
                                  ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except Exception:  # noqa: BLE001
        log.debug("对账报告写入失败", exc_info=True)


def reset_for_tests() -> None:
    try:
        report_path().unlink()
    except OSError:
        log.debug("reset_for_tests：报告文件不存在")


# ------------------------------------------------------------------ 类型 1
def _is_uploading(row: dict[str, Any]) -> bool:
    return str(row.get("state") or "") in ("broken", "running")


def missing_files() -> list[dict[str, Any]]:
    """记录说存在、磁盘没有（含 0 字节）。"""
    out: list[dict[str, Any]] = []
    try:
        rows = db.pending_list("", limit=5000)
    except Exception:  # noqa: BLE001
        log.debug("读取未完成上传失败", exc_info=True)
        return out
    for row in rows:
        if not _is_uploading(row):
            continue
        local = str(row.get("local_path") or "")
        if not local:
            continue
        size = 0
        if os.path.exists(local):
            try:
                size = os.path.getsize(local)
            except OSError:
                size = 0
        if size > 0:
            continue
        out.append({"id": int(row.get("id") or 0),
                    "username": str(row.get("username") or ""),
                    "protocol": str(row.get("protocol") or ""),
                    "vpath": str(row.get("vpath") or ""),
                    "local_path": local,
                    "state": str(row.get("state") or ""),
                    "updated_at": str(row.get("updated_at") or ""),
                    "size": size, "size_text": _fmt_size(size),
                    "why": "文件不存在" if not os.path.exists(local) else "文件为 0 字节"})
        if len(out) >= MAX_ITEMS:
            break
    return out


# ------------------------------------------------------------------ 类型 2
def _group_roots() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    try:
        for group in db.list_groups():
            root = str(group.get("root_dir") or "")
            if root:
                out.append((str(group.get("name") or ""), root))
    except Exception:  # noqa: BLE001
        log.debug("读取组目录失败", exc_info=True)
    return out


def _known_paths() -> set[str]:
    known: set[str] = set()
    try:
        for row in db.pending_list("", limit=5000):
            local = str(row.get("local_path") or "")
            if local:
                known.add(os.path.normcase(os.path.abspath(local)))
    except Exception:  # noqa: BLE001
        log.debug("读取已知路径失败", exc_info=True)
    return known


def orphan_files() -> list[dict[str, Any]]:
    """磁盘有半截、记录已删：组目录下的 `.part` / `.tmp` 残片，库里没有登记。"""
    known = _known_paths()
    out: list[dict[str, Any]] = []
    seen = 0
    for group_name, root in _group_roots():
        base = Path(root)
        if not base.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(str(base)):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")][:50]
            for name in filenames:
                seen += 1
                if seen > MAX_SCAN_FILES:
                    break
                if not name.lower().endswith(RESIDUE_SUFFIXES):
                    continue
                full = os.path.join(dirpath, name)
                if os.path.normcase(os.path.abspath(full)) in known:
                    continue
                try:
                    size = os.path.getsize(full)
                    mtime = os.path.getmtime(full)
                except OSError:
                    log.debug("残片读取失败，跳过：%s", full, exc_info=True)
                    continue
                out.append({"group": group_name, "path": full,
                            "rel_path": os.path.relpath(full, str(base)),
                            "size": size, "size_text": _fmt_size(size),
                            "mtime_text": _now_text(mtime)})
                if len(out) >= MAX_ITEMS:
                    return out
            if seen > MAX_SCAN_FILES:
                log.debug("对账扫描到上限 %d 个文件，提前结束", MAX_SCAN_FILES)
                break
    return out


# ------------------------------------------------------------------ 结论
def _crash_info() -> dict[str, Any]:
    try:
        info = heartbeat.summary()
    except Exception:  # noqa: BLE001
        log.debug("读取心跳失败", exc_info=True)
        return {"is_crash": False, "reason": "", "crash_streak": 0}
    reason = str(info.get("start_reason") or "")
    streak = int(info.get("crash_streak") or 0)
    clean = bool((info.get("boot") or {}).get("clean_exit"))
    is_crash = (not clean) or streak > 0
    return {"is_crash": is_crash, "reason": reason, "crash_streak": streak}


def _headline(counts: dict[str, int], crash: dict[str, Any]) -> tuple[bool, str]:
    total = counts.get("missing", 0) + counts.get("orphan", 0)
    if not total:
        if crash.get("is_crash"):
            return True, "账是平的（崩溃后首次对账，两类偏差都没有）"
        return True, "账是平的：两类偏差都没有"
    parts = []
    if counts.get("missing"):
        parts.append("%d 条记录指向的文件不见了" % counts["missing"])
    if counts.get("orphan"):
        parts.append("%d 个残片没人认领" % counts["orphan"])
    text = "对账有偏差：" + "；".join(parts)
    if crash.get("is_crash"):
        text += "（崩溃后首次对账）"
    return False, text


def scan(trigger: str = "manual", persist: bool = True) -> dict[str, Any]:
    """扫两类偏差并给结论；`persist=True` 时落盘 + 写审计。"""
    started = time.time()
    missing = missing_files()
    orphan = orphan_files()
    counts = {"missing": len(missing), "orphan": len(orphan)}
    crash = _crash_info()
    ok, headline = _headline(counts, crash)
    report = {
        "at": started, "at_text": _now_text(started), "trigger": str(trigger or "manual"),
        "missing": missing, "orphan": orphan, "counts": counts,
        "crash": crash, "ok": ok, "headline": headline,
        "elapsed_ms": int((time.time() - started) * 1000),
    }
    if persist:
        data = _load()
        data["runs"] = list(data.get("runs") or []) + [report]
        _save(data)
        try:
            db.audit("reconcile_scan", username="system",
                     detail="对账：%s" % headline[:150], success=ok)
        except Exception:  # noqa: BLE001
            log.debug("写对账审计失败", exc_info=True)
        if not ok:
            log.warning("启动对账有偏差：%s", headline)
    return report


# ------------------------------------------------------------------ 修复动作
def clean_records() -> dict[str, Any]:
    """按记录清理：只删「文件不见了」的登记行，不动磁盘上任何文件。"""
    rows = missing_files()
    removed = 0
    for row in rows:
        try:
            if db.pending_delete(int(row["id"])):
                removed += 1
        except Exception:  # noqa: BLE001
            log.debug("删除登记失败 id=%s", row.get("id"), exc_info=True)
    result = {"ok": True, "removed": removed, "total": len(rows)}
    try:
        db.audit("reconcile_clean", username="system",
                 detail="按记录清理：%d / %d 条登记已删（磁盘未动）" % (removed, len(rows)))
    except Exception:  # noqa: BLE001
        log.debug("写清理审计失败", exc_info=True)
    return result


def adopt_orphans() -> dict[str, Any]:
    """按磁盘补登记：给残片补一条 broken 登记，回到续传 / 清理流程，不动文件。"""
    rows = orphan_files()
    added = 0
    for row in rows:
        try:
            pid = db.pending_begin("", "residue", str(row.get("rel_path") or ""),
                                   str(row.get("path") or ""))
            if pid:
                db.pending_finish(pid, ok=False, bytes_done=int(row.get("size") or 0))
                added += 1
        except Exception:  # noqa: BLE001
            log.debug("补登记失败 path=%s", row.get("path"), exc_info=True)
    result = {"ok": True, "adopted": added, "total": len(rows)}
    try:
        db.audit("reconcile_adopt", username="system",
                 detail="按磁盘补登记：%d / %d 个残片已登记（文件未动）" % (added, len(rows)))
    except Exception:  # noqa: BLE001
        log.debug("写补登记审计失败", exc_info=True)
    return result


def last() -> dict[str, Any]:
    runs = _load().get("runs") or []
    return dict(runs[-1]) if runs else {}


def summary() -> dict[str, Any]:
    """给页面用的一层摘要。"""
    report = last()
    if not report:
        return {"available": False, "ok": True, "headline": "还没跑过崩溃对账",
                "counts": {"missing": 0, "orphan": 0}, "crash": {}, "at": "", "age_text": ""}
    at = float(report.get("at") or 0)
    return {"available": True, "ok": bool(report.get("ok")),
            "headline": report.get("headline", ""),
            "counts": report.get("counts") or {},
            "crash": report.get("crash") or {},
            "missing": (report.get("missing") or [])[:50],
            "orphan": (report.get("orphan") or [])[:50],
            "at": report.get("at_text", ""),
            "age_text": (("%d 分钟前" % int((time.time() - at) / 60)) if at else "未知"),
            "trigger": report.get("trigger", "")}
