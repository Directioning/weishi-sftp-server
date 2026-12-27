"""账号组磁盘用量：SFTP / FTP / 管理台共用的唯一来源（1.9.4）。

之前 SFTP 自己缓存 120 秒、FTP 自己缓存 15 秒，且扫描超过 5 秒就把半截结果
当成最终值缓存下来，导致大目录下配额被少算、两个协议还可能得出不同结论。
这里统一成一份缓存：

- 命中新鲜缓存（默认 30 秒）直接返回，不重复扫描；
- 过期后做一次带时间预算的扫描，预算内没扫完就标记 ``complete=False``
  并立刻启一个后台线程补全，后台结果会覆盖缓存，且不会把半截数字当成最终值；
- 写入 / 删除后调用 :func:`invalidate`，下一次检查立即重扫，不必等缓存过期；
- :func:`describe` 给管理台用，能看出「统计中 / 已完整 / 最近一次扫描时间」。
"""
from __future__ import annotations

import logging
import os
import threading
import time

log = logging.getLogger("storage")

# 缓存有效期：写入后会被 invalidate() 主动失效，这个值只影响“别处改动了目录”的情况
FRESH_SECONDS = 30.0
# 单次同步扫描的时间预算：超时就先返回已扫到的量，后台继续补全
SCAN_BUDGET = 5.0

_lock = threading.RLock()
_cache: dict[str, dict] = {}
_scanning: set[str] = set()
_last_error: dict[str, str] = {}


def _scan(root: str, budget: float = 0.0) -> tuple[int, bool]:
    """扫描目录，返回 (总字节, 是否扫完)。budget<=0 表示不限时。"""
    total = 0
    deadline = time.perf_counter() + budget if budget > 0 else None
    try:
        for current, _dirs, files in os.walk(root):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(current, name))
                except OSError:
                    log.debug("storage.py:39 except OSError:", exc_info=True)
                    continue
            if deadline is not None and time.perf_counter() > deadline:
                return total, False
    except OSError:
        return total, False
    return total, True


def _spawn_rescan(root: str) -> None:
    """后台完整扫描，完成后覆盖缓存。同一目录同时只会有一个补全线程。"""
    with _lock:
        if root in _scanning:
            return
        _scanning.add(root)

    def worker() -> None:
        try:
            total, complete = _scan(root)
            with _lock:
                entry = _cache.setdefault(root, {})
                entry["bytes"] = total
                entry["complete"] = complete
                entry["at"] = time.time()
                entry["scanning"] = False
        except Exception as exc:  # noqa: BLE001 - 后台线程不能把异常抛出去
            with _lock:
                _last_error[root] = str(exc)
                entry = _cache.setdefault(root, {})
                entry["scanning"] = False
        finally:
            with _lock:
                _scanning.discard(root)

    threading.Thread(target=worker, name="usage-scan", daemon=True).start()


def usage(root: str, budget: float = SCAN_BUDGET) -> dict:
    """返回 {'bytes','complete','scanning','at'}；root 不存在时返回 0 且 complete。"""
    root = str(root or "")
    if not root:
        return {"bytes": 0, "complete": True, "scanning": False, "at": time.time()}
    now = time.time()
    with _lock:
        entry = _cache.get(root)
        if entry and now - float(entry.get("at") or 0) < FRESH_SECONDS:
            return dict(entry)
        if entry and entry.get("scanning"):
            # 前一次扫描还没补完，先把已知的（可能不完整的）用量给出去
            return dict(entry)
    total, complete = _scan(root, budget)
    entry = {"bytes": total, "complete": complete, "scanning": not complete, "at": now}
    with _lock:
        _cache[root] = entry
    if not complete:
        _spawn_rescan(root)
    return dict(entry)


def used_bytes(root: str) -> int:
    """只要字节数，配额判断用这个。"""
    return int(usage(root)["bytes"])


def over_quota(root: str, quota_mb: int) -> tuple[bool, int]:
    """返回 (是否超配额, 当前用量字节)。quota_mb<=0 表示不限。

    1.9.8：判定不再只看一个布尔值——扫描未完成（用量偏小）时不能当成“没超”，
    具体状态见 :func:`check_quota`。这里保留旧接口给老调用方，内部走同一套判定。
    """
    info = check_quota(root, quota_mb)
    return info["over"], info["used"]


# 扫描未完成时最多等这么久，等后台补全结果再判定；超时则按“已知量 + 保守标记”处理
QUOTA_WAIT = 2.0
# 已知量未超、但统计尚未完成时，为“新数据可能把余量吃掉”预留的比例
QUOTA_HEADROOM = 0.02

# 1.9.9（审查意见 20）：上传开始时先“预留”字节数，完成后结算。
# 之前两个大文件同时上传时，各自看到的都是上传前的用量，一起把配额写爆；
# 现在在途字节计入 pending，配额检查把它们算进去。
_reserve_lock = threading.RLock()
_reservations: dict[str, list] = {}   # token -> [root, bytes]


def begin_upload(root: str) -> str:
    """开始一次上传：返回预留令牌。调用方必须在完成/中断时 end_upload。"""
    token = os.urandom(8).hex()
    with _reserve_lock:
        _reservations[token] = [str(root or ""), 0]
    return token


def add_upload(token: str, nbytes: int) -> int:
    """登记已写入的字节，返回该上传累计预留量。"""
    n = max(0, int(nbytes or 0))
    with _reserve_lock:
        entry = _reservations.get(token)
        if entry is None:
            return 0
        entry[1] += n
        return int(entry[1])


def end_upload(token: str) -> None:
    """上传结束（成功、失败或客户端断开）后结算，释放预留。"""
    with _reserve_lock:
        _reservations.pop(token, None)


def pending(root: str) -> int:
    """该目录下所有在途上传已写入的字节数合计。"""
    root = str(root or "")
    total = 0
    with _reserve_lock:
        for item_root, used in _reservations.values():
            if item_root == root:
                total += int(used)
    return total


def describe_reservations(root: str = "") -> dict:
    root = str(root or "")
    with _reserve_lock:
        items = [(r, int(u)) for r, u in _reservations.values()]
    if root:
        items = [it for it in items if it[0] == root]
    return {"count": len(items), "bytes": sum(u for _r, u in items)}


def check_quota(root: str, quota_mb: int, pending_bytes: int | None = None,
                wait: float = QUOTA_WAIT) -> dict:
    """配额三态判定，SFTP / FTP / 管理台统一走这里。

    state:
      - ``unlimited``：未设配额；
      - ``ok``：统计已完成且未超额；
      - ``over``：已超额（会被拒绝写入）；
      - ``counting``：扫描超时/后台补全中，已知量未超额。此时放行，但按预留量
        保守判断：已知量已接近上限时按超额处理，避免统计滞后时被写爆。
    """
    quota = int(quota_mb or 0)
    root = str(root or "")
    extra = max(0, int(pending_bytes or 0))
    total_pending = extra + pending(root) if quota > 0 else 0
    if quota <= 0:
        return {"state": "unlimited", "over": False, "used": 0, "pending": 0,
                "quota": 0, "limit": 0, "complete": True, "scanning": False}
    entry = usage(root)
    deadline = time.perf_counter() + max(0.0, wait)
    while not entry.get("complete", True) and time.perf_counter() < deadline:
        time.sleep(0.1)
        entry = usage(root)
    complete = bool(entry.get("complete", True))
    used = int(entry.get("bytes") or 0) + total_pending
    limit = quota * 1024 * 1024
    if used >= limit:
        state = "over"
    elif not complete and used >= limit * (1 - QUOTA_HEADROOM):
        # 统计没扫完但已知量已经贴近上限：宁可按超额处理，也不要写超
        state = "over"
    elif not complete:
        state = "counting"
    else:
        state = "ok"
    return {"state": state, "over": state == "over", "used": used, "pending": total_pending,
            "quota": quota, "limit": limit, "complete": complete,
            "scanning": bool(entry.get("scanning"))}


def invalidate(root: str = "") -> None:
    """写入 / 删除 / 改名后调用，让下一次检查立即重扫。"""
    with _lock:
        if root:
            _cache.pop(str(root), None)
        else:
            _cache.clear()
        if root:
            _last_error.pop(str(root), None)


def describe(root: str = "") -> dict:
    """给管理台看的健康信息；root 为空时返回全部已缓存目录。"""
    with _lock:
        if root:
            entry = dict(_cache.get(str(root)) or {})
            return {"root": str(root), "cached": bool(entry),
                    "bytes": int(entry.get("bytes") or 0),
                    "complete": bool(entry.get("complete", True)),
                    "scanning": bool(entry.get("scanning")),
                    "at": entry.get("at") or 0,
                    "error": _last_error.get(str(root), "")}
        return {"roots": len(_cache), "scanning": len(_scanning)}


def reset_for_tests() -> None:
    with _lock:
        _cache.clear()
        _scanning.clear()
        _last_error.clear()
    with _reserve_lock:
        _reservations.clear()
