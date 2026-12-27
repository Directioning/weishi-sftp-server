"""磁盘低空间保护（1.9.6 / 审查意见 #19）。

写入前按目标目录所在磁盘的剩余空间判断是否放行：低于阈值直接拒绝并给出可读提示，
避免「写到一半磁盘满」导致文件损坏、数据库写不进去。阈值可在系统设置里调（MB），
填 0 表示关闭本保护（老机器或测试环境可用）。
"""
from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

from . import database as db

log = logging.getLogger("diskguard")

DEFAULT_THRESHOLD_MB = 2048
_last_alert_ts = 0.0
ALERT_INTERVAL_SEC = 3600
_cache: dict[str, tuple[float, int]] = {}
CACHE_SECONDS = 2.0


def threshold_bytes() -> int:
    mb = db.get_int_setting("min_free_mb", DEFAULT_THRESHOLD_MB)
    return max(0, mb) * 1024 * 1024


def _probe(path: Path) -> int:
    """取 path 所在磁盘剩余字节；path 不存在时向上找工作目录，最后退回盘符根。"""
    target = Path(path)
    for _ in range(8):
        try:
            if target.exists():
                return int(shutil.disk_usage(str(target)).free)
        except OSError:
            log.debug("diskguard.py:37 except OSError:", exc_info=True)
        if target.parent == target:
            break
        target = target.parent
    try:
        return int(shutil.disk_usage(str(Path(target).anchor or "/")).free)
    except OSError:
        return 0


def free_bytes(path: str | Path) -> int:
    key = str(path)
    now = time.monotonic()
    cached = _cache.get(key)
    if cached and now - cached[0] < CACHE_SECONDS:
        return cached[1]
    value = _probe(Path(path))
    _cache[key] = (now, value)
    return value


def reset_for_tests() -> None:
    _cache.clear()
    global _last_alert_ts
    _last_alert_ts = 0.0


def check_write(path: str | Path, needed: int = 0) -> tuple[bool, str]:
    """写盘前调用：返回 (是否放行, 提示语)。阈值 0 表示不限制。"""
    limit = threshold_bytes()
    if limit <= 0:
        return True, ""
    free = free_bytes(path)
    if free - max(0, int(needed)) < limit:
        return False, (f"服务器磁盘剩余空间不足（剩余 {free / 1024 ** 2:.0f} MB，"
                       f"保护阈值 {limit // 1024 ** 2} MB），已拒绝本次写入")
    return True, ""


def low_disk_report(paths: list[tuple[str, str]]) -> list[dict]:
    """检查若干 (标签, 路径)，返回低于阈值的项，供总览页与维护任务告警。"""
    limit = threshold_bytes()
    if limit <= 0:
        return []
    out = []
    for label, path in paths:
        if not path:
            continue
        free = free_bytes(path)
        if free < limit:
            out.append({"label": label, "path": str(path), "free": free,
                        "free_text": f"{free / 1024 ** 2:.0f} MB",
                        "threshold": limit})
    return out


def alert_if_low(paths: list[tuple[str, str]]) -> list[dict]:
    """维护任务调用：低空间时写一条 disk_low 审计，每小时最多一条。"""
    global _last_alert_ts
    low = low_disk_report(paths)
    if not low:
        return []
    now = time.time()
    if now - _last_alert_ts < ALERT_INTERVAL_SEC:
        return low
    _last_alert_ts = now
    detail = "；".join(f"{item['label']} {item['path']} 剩余 {item['free_text']}" for item in low)
    try:
        db.audit("disk_low", username="system", detail=detail[:400], success=False)
        log.warning("磁盘剩余空间不足：%s", detail)
    except Exception:  # noqa: BLE001
        log.exception("记录磁盘告警失败")
    return low
