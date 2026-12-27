"""未完成上传登记（1.9.14 / 审查意见 #38）。

问题：SFTP 与 FTP 都是直接写目标文件的，客户端半路断线、或服务被停掉，
磁盘上就留下半截文件，管理台看不到、也没人清理，久了白占空间还很像「文件损坏」。

做法：
- 上传开始时往 `pending_uploads` 写一行（账号、协议、虚拟路径、真实路径、开始时间）；
- 正常结束**删掉这行**，所以表里只剩「异常」的；
- 失败 / 服务重启时保留并把状态标成 `broken`，管理台「未完成上传」页据此列出；
- 定期清理（维护线程）按保留天数删记录，可选一并删除磁盘上的残留文件（默认只删记录，
  因为「意料之外地删文件」比「留个记录」风险大得多）。

为什么只写两次库：上传每秒可能有几千次 write 回调，逐块更新会把 SQLite 写爆。
所以只在开始与结束各写一次，中间进度不落库；页面上「已写入」显示的是最后一次已知值。
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import database as db

log = logging.getLogger("pending")


def begin(username: str, protocol: str, vpath: str, local_path: str) -> int:
    """登记一次上传。任何异常都返回 0，绝不影响传输本身。"""
    try:
        return db.pending_begin(username, protocol, vpath, local_path)
    except Exception:  # noqa: BLE001
        log.debug("登记未完成上传失败 path=%s", vpath, exc_info=True)
        return 0


def has_unfinished(local_path: str) -> bool:
    """1.9.16（#39）：这个真实路径上是否还挂着一条未完成上传（断线续传判定用）。"""
    path = (local_path or "").strip()
    if not path:
        return False
    try:
        found = db.pending_find_path(path)
    except Exception:  # noqa: BLE001
        log.debug("查询未完成上传失败 path=%s", path, exc_info=True)
        return False
    return bool(found)


def progress(pending_id: int, bytes_done: int) -> None:
    try:
        db.pending_progress(pending_id, bytes_done)
    except Exception:  # noqa: BLE001
        log.debug("更新未完成上传进度失败 id=%s", pending_id, exc_info=True)


def finish(pending_id: int, ok: bool, bytes_done: int = 0) -> None:
    try:
        db.pending_finish(pending_id, ok, bytes_done)
    except Exception:  # noqa: BLE001
        log.debug("结算未完成上传失败 id=%s", pending_id, exc_info=True)


def mark_restarted() -> int:
    """服务启动时调用：上一进程留下的 running 行都是被中断的上传。"""
    try:
        return db.pending_mark_running_broken()
    except Exception:  # noqa: BLE001
        log.debug("重置未完成上传状态失败", exc_info=True)
        return 0


def _fmt_size(value: int) -> str:
    value = int(value or 0)
    if value >= 1024 ** 3:
        return "%.2f GB" % (value / 1024.0 ** 3)
    if value >= 1024 ** 2:
        return "%.1f MB" % (value / 1024.0 ** 2)
    if value >= 1024:
        return "%.0f KB" % (value / 1024.0)
    return "%d B" % value


def rows(include_running: bool = False) -> list[dict[str, Any]]:
    """列出未完成上传，并标出磁盘上的残留文件当前到底多大。"""
    out: list[dict[str, Any]] = []
    items = db.pending_list("broken")
    if include_running:
        items += db.pending_list("running")
    for item in items:
        local = str(item.get("local_path") or "")
        exists = bool(local) and os.path.exists(local)
        disk = 0
        if exists:
            try:
                disk = os.path.getsize(local)
            except OSError:
                disk = 0
        row = dict(item)
        row["exists"] = exists
        row["disk_bytes"] = disk
        row["disk_text"] = _fmt_size(disk) if exists else "文件已不存在"
        row["done_text"] = _fmt_size(int(item.get("bytes_done") or 0))
        row["can_delete"] = exists
        out.append(row)
    return out


def dismiss(pending_id: int) -> bool:
    """只删记录，不动磁盘文件（用户自己确认过文件另有用途时用）。"""
    return db.pending_delete(pending_id)


def delete_file(pending_id: int, recycle: bool = True) -> tuple[bool, str]:
    """删除残留文件：默认先移入回收站（可恢复），回收站不可用才直接删。"""
    item = db.pending_get(pending_id)
    if not item:
        return False, "记录不存在"
    local = str(item.get("local_path") or "")
    if not local or not os.path.exists(local):
        db.pending_delete(pending_id)
        return True, "文件已不在磁盘上，已清理记录"
    vpath = str(item.get("vpath") or Path(local).name)
    ctx = {"username": str(item.get("username") or ""), "ip": "", "protocol": item.get("protocol")}
    moved = False
    if recycle:
        try:
            from . import protection
            moved = protection.recycle_file(local, vpath, ctx, "清理未完成上传")
        except Exception:  # noqa: BLE001
            log.debug("残留文件移入回收站失败 path=%s", local, exc_info=True)
    if not moved:
        try:
            os.remove(local)
        except OSError as exc:
            return False, "删除失败：%s" % exc
    db.pending_delete(pending_id)
    try:
        from . import storage
        root = str(item.get("local_path") or "")
        if root:
            storage.invalidate(os.path.dirname(root))
    except Exception:  # noqa: BLE001
        pass
    return True, "已移入回收站" if moved else "已删除"


def cleanup(keep_days: int, delete_files: bool = False) -> dict[str, int]:
    """定期清理：超过保留天数的记录一律清掉；delete_files 为真时顺带删残留文件。"""
    keep_days = max(0, int(keep_days or 0))
    cutoff = (datetime.now() - timedelta(days=keep_days)).strftime("%Y-%m-%d %H:%M:%S")
    removed_files = 0
    if delete_files:
        for item in db.pending_list("", limit=1000):
            if str(item.get("updated_at") or "") >= cutoff:
                continue
            local = str(item.get("local_path") or "")
            if local and os.path.exists(local):
                try:
                    os.remove(local)
                    removed_files += 1
                except OSError:
                    log.debug("清理残留文件失败 path=%s", local, exc_info=True)
    records = db.pending_purge_before(cutoff)
    if records or removed_files:
        log.info("清理未完成上传：记录 %d 条，文件 %d 个（保留 %d 天）",
                 records, removed_files, keep_days)
    try:
        db.set_settings({"pending_last_clean":
                       "%s（记录 %d 条 / 文件 %d 个）"
                       % (datetime.now().strftime("%Y-%m-%d %H:%M"), records, removed_files)})
    except Exception:  # noqa: BLE001
        log.debug("记录清理时间失败", exc_info=True)
    return {"records": records, "files": removed_files}


def stats() -> dict[str, Any]:
    """页面顶部的统计卡：记录数、残留文件数、残留占用、最近一次清理时间。"""
    out: dict[str, Any] = {"running": 0, "broken": 0, "total": 0,
                           "exists": 0, "disk_bytes": 0, "disk_text": "0 B",
                           "last_clean_text": ""}
    try:
        out.update(db.pending_stats())
    except Exception:  # noqa: BLE001
        log.debug("读取未完成上传统计失败", exc_info=True)
    disk = 0
    exists = 0
    try:
        for item in db.pending_list("", limit=5000):
            local = str(item.get("local_path") or "")
            if not local or not os.path.exists(local):
                continue
            exists += 1
            try:
                disk += os.path.getsize(local)
            except OSError:
                log.debug("pending.py:197 except OSError:", exc_info=True)
    except Exception:  # noqa: BLE001
        log.debug("统计残留文件大小失败", exc_info=True)
    out["exists"] = exists
    out["disk_bytes"] = disk
    out["disk_text"] = _fmt_size(disk)
    try:
        out["last_clean_text"] = db.get_setting("pending_last_clean", "") or ""
    except Exception:  # noqa: BLE001
        pass
    return out
