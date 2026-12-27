# -*- coding: utf-8 -*-
"""2.0.12 传输可靠性与断点续传二期：服务端统一续传登记。

1.9.16（审查意见 #39）解决了「续传写入半截文件时不做版本快照」，但续传这件事
在服务端一直没有自己的账：SFTP 与 FTP 各自看「有没有未完成记录」，保留期按天算，
并发上传同一文件谁后写谁覆盖，客户端一次整文件重传还会把已经计过账的流量再算一遍。

这一层只做四件事，且都不改变协议侧的行为（FTPS 的 REST、SFTP 的偏移读写仍由客户端决定）：

* **统一登记**：``begin()`` 在两种协议的上传开始时调用，顺便算出「这次可以从哪个偏移续」
  （已落盘大小），并把手里的占用登记到进程内互斥表；
* **并发互斥**：同一真实路径已有上传在跑时，后到者拿到 ``reason="busy"``，
  调用方直接拒绝并提示「已有上传会话」，不再靠「谁最后写谁赢」；
* **过期对账**：``reconcile()`` 按小时级 TTL（默认 72 小时）清理残片记录与文件，并写审计；
* **流量只计一次**：``skip`` 表示本次会话开头有多少字节是「重传已计过账的部分」，
  调用方在 ``limits.add`` 时扣掉，避免断点续传与整文件重传把流量翻倍。

所有函数都不抛异常（除 ``begin`` 的显式拒绝），失败只记日志——传输路径上宁可少一次登记，
也不能因为统计模块出问题让用户传不了文件。
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from . import database as db

log = logging.getLogger("resume")

DEFAULT_TTL_HOURS = 72
MAX_TTL_HOURS = 24 * 30

# 真实路径 -> 本次上传的占用信息（进程内互斥；跨进程靠 pending 表的 running 行兜底）
_active: dict[str, dict[str, Any]] = {}
_active_lock = threading.Lock()


def ttl_hours() -> int:
    """残片保留小时数（设置项 resume_ttl_hours，默认 72）。"""
    try:
        value = int(db.get_setting("resume_ttl_hours") or DEFAULT_TTL_HOURS)
    except (TypeError, ValueError):
        value = DEFAULT_TTL_HOURS
    except Exception:  # noqa: BLE001
        value = DEFAULT_TTL_HOURS
    return max(1, min(MAX_TTL_HOURS, value))


def _cutoff_stamp() -> str:
    return (datetime.now() - timedelta(hours=ttl_hours())).strftime("%Y-%m-%d %H:%M:%S")


def _disk_size(local_path: str) -> int:
    try:
        return int(os.path.getsize(local_path)) if local_path and os.path.exists(local_path) else 0
    except OSError:
        return 0


def _age_ok(row: dict[str, Any]) -> bool:
    stamp = str(row.get("updated_at") or row.get("started_at") or "")
    return bool(stamp) and stamp >= _cutoff_stamp()


def session_of(local_path: str) -> dict[str, Any] | None:
    """该真实路径上还挂着的未完成上传（未过期的才算），没有返回 None。"""
    path = (local_path or "").strip()
    if not path:
        return None
    try:
        row = db.pending_find_path(path)
    except Exception:  # noqa: BLE001
        log.debug("查询续传会话失败 path=%s", path, exc_info=True)
        return None
    if not row or not _age_ok(row):
        return None
    return row


def is_busy(local_path: str) -> bool:
    """同一路径是否已有上传在跑（进程内占用 + 别的进程留下的 running 行）。"""
    path = (local_path or "").strip()
    if not path:
        return False
    with _active_lock:
        if path in _active:
            return True
    try:
        row = db.pending_find_path(path)
    except Exception:  # noqa: BLE001
        return False
    return bool(row and str(row.get("state")) == "running" and _age_ok(row))


def resume_offset(local_path: str) -> int:
    """可续传的偏移 = 磁盘上已落盘的大小；没有有效会话返回 0。"""
    if not session_of(local_path):
        return 0
    return _disk_size(local_path)


def decide(local_path: str) -> dict[str, Any]:
    """给写入前的调用方一个明确结论：resume / fresh / busy。

    ``offset`` 只在 ``resume`` 时有意义；``reason`` 用于日志与页面提示。
    """
    if is_busy(local_path):
        return {"action": "busy", "offset": 0, "reason": "该文件已有上传会话在进行"}
    session = session_of(local_path)
    if not session:
        return {"action": "fresh", "offset": 0, "reason": "没有可续传的会话"}
    offset = _disk_size(local_path)
    if offset <= 0:
        return {"action": "fresh", "offset": 0, "reason": "残片不存在或为空"}
    return {"action": "resume", "offset": offset, "reason": "接续未完成上传",
            "session_id": session.get("id"), "started_at": session.get("started_at")}


def begin(username: str, protocol: str, vpath: str, local_path: str) -> dict[str, Any]:
    """上传开始时登记会话。返回 ``{ok, id, offset, skip, resumed, reason}``。

    ``ok=False`` 表示同一路径已有上传（调用方应拒绝这次上传）。
    """
    path = (local_path or "").strip()
    out: dict[str, Any] = {"ok": True, "id": 0, "offset": 0, "skip": 0,
                           "resumed": False, "reason": ""}
    if path:
        with _active_lock:
            if path in _active:
                out["ok"] = False
                out["reason"] = "该文件已有上传会话在进行"
                return out
    offset = resume_offset(path)
    if offset > 0:
        out["offset"] = offset
        # 续传时客户端会重发开头这 offset 字节（或直接用 REST 从 offset 开始），
        # 但这部分流量上一次已经计过账了，结算时扣掉。
        out["skip"] = offset
        out["resumed"] = True
        out["reason"] = "接续未完成上传"
    try:
        pending_id = db.pending_begin(username, protocol, vpath, path)
    except Exception:  # noqa: BLE001
        log.debug("登记续传会话失败 path=%s", path, exc_info=True)
        pending_id = 0
    out["id"] = int(pending_id or 0)
    if path:
        with _active_lock:
            _active[path] = {"id": out["id"], "started": time.time(), "offset": offset,
                             "username": str(username or "")}
    if out["resumed"]:
        log.info("续传 %s：从 %s 字节继续（协议 %s，账号 %s）",
                 vpath, offset, protocol, username)
    return out


def progress(pending_id: int, bytes_done: int) -> None:
    """把已写字节写回会话行（调用方应按秒节流，避免每块都写库）。"""
    if not pending_id:
        return
    try:
        db.pending_progress(pending_id, int(bytes_done or 0))
    except Exception:  # noqa: BLE001
        log.debug("更新续传进度失败 id=%s", pending_id, exc_info=True)


def end(pending_id: int, local_path: str = "", ok: bool = True,
        bytes_done: int = 0) -> None:
    """会话结束：清占用；正常结束删行，失败保留为 broken 供下次续传。"""
    path = (local_path or "").strip()
    if path:
        with _active_lock:
            _active.pop(path, None)
    if pending_id:
        try:
            db.pending_finish(pending_id, ok, int(bytes_done or 0))
        except Exception:  # noqa: BLE001
            log.debug("结算续传会话失败 id=%s", pending_id, exc_info=True)


def credits(bytes_done: int, skip: int) -> int:
    """本次会话应该计入流量的字节 = 实际写入 - 已计过账的重传部分。"""
    try:
        done = int(bytes_done or 0)
        already = int(skip or 0)
    except (TypeError, ValueError):
        return int(bytes_done or 0)
    return max(0, done - already)


def reconcile(delete_files: bool = False) -> dict[str, Any]:
    """按 TTL 清理过期残片：返回过期条数、删掉的记录数与文件数，并写审计。

    默认**不删文件**（与 1.9.14 的取舍一致：意料之外地删文件风险更大），
    页面上的「连残留文件一起删」由管理员显式勾选。
    """
    cutoff = _cutoff_stamp()
    expired_rows: list[dict[str, Any]] = []
    try:
        for row in db.pending_list("", limit=2000):
            if str(row.get("updated_at") or "") < cutoff:
                expired_rows.append(row)
    except Exception:  # noqa: BLE001
        log.debug("列出过期残片失败", exc_info=True)
    removed_files = 0
    if delete_files:
        for row in expired_rows:
            local = str(row.get("local_path") or "")
            if local and os.path.exists(local):
                try:
                    os.remove(local)
                    removed_files += 1
                except OSError:
                    log.debug("删除过期残片失败 path=%s", local, exc_info=True)
    removed = 0
    try:
        removed = int(db.pending_purge_before(cutoff) or 0)
    except Exception:  # noqa: BLE001
        log.debug("清理过期残片记录失败", exc_info=True)
    result = {"expired": len(expired_rows), "records": removed,
              "files": removed_files, "ttl_hours": ttl_hours(),
              "cutoff": cutoff}
    if expired_rows or removed or removed_files:
        log.info("续传对账：过期 %d 条，清记录 %d 条，清文件 %d 个（TTL %d 小时）",
                 len(expired_rows), removed, removed_files, ttl_hours())
        try:
            db.audit("resume_expired", detail="过期 %d 条 / 记录 %d 条 / 文件 %d 个（TTL %d 小时）"
                     % (len(expired_rows), removed, removed_files, ttl_hours()))
        except Exception:  # noqa: BLE001
            log.debug("写续传对账审计失败", exc_info=True)
    try:
        db.set_settings({"resume_last_clean": "%s（过期 %d 条 / 记录 %d 条 / 文件 %d 个）"
                         % (datetime.now().strftime("%Y-%m-%d %H:%M"), len(expired_rows),
                            removed, removed_files)})
    except Exception:  # noqa: BLE001
        log.debug("记录续传对账时间失败", exc_info=True)
    return result


def stats() -> dict[str, Any]:
    """页面统计卡：可续传会话数、可续传字节、进行中会话、TTL 与上次对账。"""
    from .pending import _fmt_size
    resume_rows: list[dict[str, Any]] = []
    busy = 0
    try:
        for row in db.pending_list("broken", limit=1000):
            if not _age_ok(row):
                continue
            size = _disk_size(str(row.get("local_path") or ""))
            if size <= 0:
                continue
            item = dict(row)
            item["disk_bytes"] = size
            item["disk_text"] = _fmt_size(size)
            resume_rows.append(item)
        busy = len([r for r in db.pending_list("running", limit=1000) if _age_ok(r)])
    except Exception:  # noqa: BLE001
        log.debug("统计续传会话失败", exc_info=True)
    with _active_lock:
        in_process = len(_active)
    total_bytes = sum(int(r.get("disk_bytes") or 0) for r in resume_rows)
    try:
        last_clean = db.get_setting("resume_last_clean", "") or ""
    except Exception:  # noqa: BLE001
        last_clean = ""
    return {"resumable": len(resume_rows), "bytes": total_bytes,
            "bytes_text": _fmt_size(total_bytes),
            "busy": busy, "in_process": in_process,
            "ttl_hours": ttl_hours(), "last_clean": last_clean,
            "sessions": resume_rows[:100]}


def reset_for_tests() -> None:
    with _active_lock:
        _active.clear()
