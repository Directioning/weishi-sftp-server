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

# ── 2.1.28 大目录体验 ────────────────────────────────────────────────────────
# 口径：**不改扫描算法**（还是 os.walk 全量数一遍，预算与后台补全跟以前一样），
# 补的是「看得见」：扫描进行中报已扫文件/目录数与已用秒数，扫完记本次耗时；
# 文件数到 BIG_FILES 或单次扫描超过 SLOW_SECONDS 就给一句可执行建议。
# 阈值写死不做成设置项——少一个假承诺面（与 drill 的体积上限同思路）。
SLOW_SECONDS = 5.0
BIG_FILES = 20000
_progress: dict[str, dict] = {}

# ── 2.1.42 扫描缓存健康口径 ────────────────────────────────────────────────
# 缓存命中率高、扫描又快又完整，配额判断才准；命中率低、或扫描屡屡超出预算
# （退化成「先给半截数字 + 后台补全」），判断会一直在保守口径上跑——能写但慢，
# 大目录下还容易看到「刚传完刷新还是旧数字」。这里只记账，不改扫描算法。
SCAN_STATS = {"requests": 0, "hits": 0, "waiting": 0, "misses": 0,
              "incomplete": 0, "errors": 0}
_scan_stats_lock = threading.Lock()
_last_scan_error = {"text": "", "at": 0.0}


def _scan_bump(key: str, n: int = 1) -> None:
    with _scan_stats_lock:
        SCAN_STATS[key] = int(SCAN_STATS.get(key, 0)) + int(n)


def _scan_note_error(exc: Exception, root: str = "") -> None:
    """2.1.43：扫描出错统一记一笔（同步路径与后台补全共用，不重复计数）。

    Muse 2.1.42 尾巴 #3：原来只有后台补全线程抛异常才 ``errors += 1``，
    同步 ``_scan`` 撞上 OSError 时只算一次 misses，现场看 ``scan_stats``
    会以为一次都没出错。现在两条路都落到这里。
    """
    text = str(exc)[:200]
    if root:
        with _lock:
            _last_error[root] = str(exc)
    _scan_bump("errors")
    with _scan_stats_lock:
        _last_scan_error["text"] = text
        _last_scan_error["at"] = time.time()


def _progress_start(root: str) -> dict:
    item = {"root": root, "running": True, "dirs": 0, "files": 0, "bytes": 0,
            "started_at": time.time(), "seconds": 0.0, "complete": False,
            "finished_at": 0.0, "at": time.time()}
    with _lock:
        _progress[root] = item
    return item


def bigdir_hint(files: int, seconds: float, running: bool = False, dirs: int = 0) -> str:
    """给页面用的一句话：扫描中报进度，扫完只在「大/慢」时给建议，其余返回空串。"""
    if running:
        return "正在统计：已扫 %s 个文件 / %s 个目录，已用 %.0f 秒" % (
            format(int(files), ","), format(int(dirs), ","), max(0.0, seconds))
    if int(files) >= BIG_FILES or float(seconds) >= SLOW_SECONDS:
        return ("目录较大（%s 个文件，本次统计 %.1f 秒）：配额统计与容量刷新会变慢，"
                "建议按子目录拆到不同账号组，或定期清理历史文件" % (
            format(int(files), ","), float(seconds)))
    return ""


def _scan(root: str, budget: float = 0.0) -> tuple[int, bool]:
    """扫描目录，返回 (总字节, 是否扫完)。budget<=0 表示不限时。

    2.1.28：扫描过程中把「已扫目录数 / 文件数 / 字节 / 已用秒数」写进 _progress，
    供管理台轮询显示进度；算法本身（os.walk + 预算 + 后台补全）没有改动。
    """
    total = 0
    dirs = 0
    seen = 0
    started = time.perf_counter()
    deadline = started + budget if budget > 0 else None
    prog = _progress_start(root)

    def _mark(complete: bool) -> None:
        elapsed = time.perf_counter() - started
        with _lock:
            item = _progress.get(root)
            if not item:
                return
            item.update({"dirs": dirs, "files": seen, "bytes": total,
                         "seconds": round(elapsed, 2), "running": not complete,
                         "complete": complete, "at": time.time()})
            if complete:
                item["finished_at"] = time.time()

    try:
        for current, _dirs, files in os.walk(root):
            dirs += 1
            for name in files:
                seen += 1
                try:
                    total += os.path.getsize(os.path.join(current, name))
                except OSError:
                    log.debug("storage.py:39 except OSError:", exc_info=True)
                    continue
            if seen and seen % 500 == 0:
                _mark(False)
                # 2.1.28：大文件都堆在同一个目录里时，内层循环也要能按时收手
                if deadline is not None and time.perf_counter() > deadline:
                    return total, False
            # 至少数到一点东西再判超时，避免极小预算下「一个文件都没扫就返回 0」
            if deadline is not None and (dirs > 1 or seen > 0) \
                    and time.perf_counter() > deadline:
                _mark(False)
                return total, False
    except OSError as exc:
        # 2.1.43：同步扫描撞上 OSError 也算一次「扫描出错」，不再只记 misses
        _mark(False)
        _scan_note_error(exc, root)
        return total, False
    _mark(True)
    return total, True


def _spawn_rescan(root: str) -> None:
    """后台完整扫描，完成后覆盖缓存。同一目录同时只会有一个补全线程。"""
    with _lock:
        if root in _scanning:
            return
        _scanning.add(root)

    def worker() -> None:
        try:
            with _lock:
                # 2.1.20：只扣「扫描开始时已经落盘」的那部分；扫描期间新写下的继续计入，
                # 否则并发写会在这段窗口里被算漏（宁可保守一点）。
                before = int(_unbanked.get(root, 0))
            total, complete = _scan(root)
            with _lock:
                entry = _cache.setdefault(root, {})
                entry["bytes"] = total
                entry["complete"] = complete
                entry["at"] = time.time()
                entry["scanning"] = False
                _unbanked[root] = max(0, int(_unbanked.get(root, 0)) - before)
        except Exception as exc:  # noqa: BLE001 - 后台线程不能把异常抛出去
            with _lock:
                entry = _cache.setdefault(root, {})
                entry["scanning"] = False
            _scan_note_error(exc, root)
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
    _scan_bump("requests")
    with _lock:
        entry = _cache.get(root)
        if entry and now - float(entry.get("at") or 0) < FRESH_SECONDS:
            _scan_bump("hits")
            return dict(entry)
        if entry and entry.get("scanning"):
            # 前一次扫描还没补完，先把已知的（可能不完整的）用量给出去
            _scan_bump("waiting")
            return dict(entry)
    with _lock:
        before_scan = int(_unbanked.get(root, 0))
    _scan_bump("misses")
    total, complete = _scan(root, budget)
    if not complete:
        _scan_bump("incomplete")
    entry = {"bytes": total, "complete": complete, "scanning": not complete, "at": now}
    with _lock:
        _cache[root] = entry
        # 2.1.20：扫描开始前已经落盘的字节现在进了 total，从 unbanked 里扣掉，避免重复计
        _unbanked[root] = max(0, int(_unbanked.get(root, 0)) - before_scan)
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

# ── 2.0.8 配额模式 ────────────────────────────────────────────────────────────
# 之前只有一种口径：用量贴近上限时按超额处理，统计没扫完（counting）先放行。
# 现场对「宁可写不进、也不要写超」和「统计慢点也别打断业务」的要求不一样，
# 2.0.8 把它做成可配置的三档：
#   loose    宽松：超额只告警放行（写审计事件），统计未完成照常放行；
#   standard 标准：现有口径（默认，行为与 1.9.8 起完全一致）；
#   strict   严格：统计未完成一律拒绝新增写入，且不留 headroom 放行。
MODE = "standard"
MODES = ("loose", "standard", "strict")
MODE_TEXT = {"loose": "宽松（超额放行并告警）",
             "standard": "标准（统计未完成时保守放行）",
             "strict": "严格（统计未完成即拒绝）"}
# 已知量未超、但统计尚未完成时，为「新数据可能把余量吃掉」预留的比例
QUOTA_HEADROOM = 0.02

STATS = {"admitted": 0, "rejected": 0, "loose_allowed": 0, "strict_guarded": 0,
         "reservations_swept": 0}
_stats_lock = threading.RLock()


def set_mode(mode: str) -> str:
    """切换配额模式；非法值回落到 standard 并返回实际生效值。"""
    global MODE
    value = str(mode or "").strip().lower()
    if value not in MODES:
        value = "standard"
    MODE = value
    return MODE


def get_mode() -> str:
    return MODE


def _bump(key: str, n: int = 1) -> None:
    with _stats_lock:
        STATS[key] = int(STATS.get(key, 0)) + int(n)


def stats() -> dict:
    with _stats_lock:
        return dict(STATS, mode=MODE)


def reset_stats() -> None:
    with _stats_lock:
        for k in ("admitted", "rejected", "loose_allowed", "strict_guarded",
                  "reservations_swept"):
            STATS[k] = 0


# 1.9.9（审查意见 20）：上传开始时先“预留”字节数，完成后结算。
# 之前两个大文件同时上传时，各自看到的都是上传前的用量，一起把配额写爆；
# 现在在途字节计入 pending，配额检查把它们算进去。
# 2.0.8 把「申请 → 预留 → 结算」做成原子序列：admit() 在锁内一次判定并登记预留，
# 判定通过后才允许写这一块；写完 commit()，放弃则 release()，结束 end_upload()。
_reserve_lock = threading.RLock()
_reservations: dict[str, dict] = {}   # token -> {"root": str, "used": int, "reserved": int, "at": float}

# 2.1.20（审查 P1-3）：口径统一。之前「已写字节」被算了两次——一次在目录扫描里
# （半截文件本身就在盘上、体积已被扫到），一次在预留台账的 used 里，
# 于是 10 GB 配额传一个 6 GB 文件，传到 5 GB 就被判超额。
# 现在只保留两笔真实缺口：未落盘的 reserved + 「扫描之后才写下去、扫描里还没有」的 unbanked。
# 每存一次新扫描结果就把对应的 unbanked 扣掉（扫描开始时已存在的部分），
# 扫描期间写入的部分继续计入，宁可保守一点也不要算漏。
_unbanked: dict[str, int] = {}

# 2.1.12（审查 Q4）：预留令牌只在「上传结束」那一条正常路径上释放——进程被杀、
# 客户端半路消失、连接被强关都会留下幽灵预留，让该目录的可用空间永远少一块。
# 这里按「最后一次活动时间」做兜底清扫：超过 SWEEP_TTL 没有动静的令牌一律回收。
SWEEP_TTL = 900.0        # 15 分钟没有任何块级活动就视为孤儿
SWEEP_INTERVAL = 60.0    # 最频繁一分钟扫一次，不给关键路径加锁竞争
_last_sweep = 0.0


def begin_upload(root: str) -> str:
    """开始一次上传：返回预留令牌。调用方必须在完成/中断时 end_upload。"""
    token = os.urandom(8).hex()
    with _reserve_lock:
        _reservations[token] = {"root": str(root or ""), "used": 0, "reserved": 0,
                                "at": time.time()}
    return token


def sweep_orphans(ttl: float = SWEEP_TTL, now: float | None = None) -> dict:
    """回收长时间没有活动的预留令牌；返回 {removed, bytes}，并记入统计。"""
    global _last_sweep
    now = time.time() if now is None else float(now)
    removed = 0
    freed = 0
    with _reserve_lock:
        for token, entry in list(_reservations.items()):
            last = float(entry.get("at") or 0)
            if now - last < float(ttl):
                continue
            freed += int(entry.get("used") or 0) + int(entry.get("reserved") or 0)
            _reservations.pop(token, None)
            removed += 1
        _last_sweep = now
    if removed:
        _bump("reservations_swept", removed)
        log.warning("回收超时上传预留 %s 个（%s 字节），多半是连接异常中断留下的", removed, freed)
    return {"removed": removed, "bytes": freed}


def _maybe_sweep() -> None:
    """关键路径上的轻量兜底：最多一分钟一次，且不阻塞太久。"""
    if time.time() - _last_sweep < SWEEP_INTERVAL:
        return
    sweep_orphans()


def reserve(token: str, nbytes: int) -> int:
    """申请块级预留（还没落盘）。返回该令牌当前预留量。"""
    n = max(0, int(nbytes or 0))
    with _reserve_lock:
        entry = _reservations.get(token)
        if entry is None:
            return 0
        entry["reserved"] = int(entry["reserved"]) + n
        entry["at"] = time.time()
        return int(entry["reserved"])


def release(token: str, nbytes: int) -> int:
    """放弃块级预留（写失败/客户端取消）。返回剩余预留量。"""
    n = max(0, int(nbytes or 0))
    with _reserve_lock:
        entry = _reservations.get(token)
        if entry is None:
            return 0
        entry["reserved"] = max(0, int(entry["reserved"]) - n)
        entry["at"] = time.time()
        return int(entry["reserved"])


def commit(token: str, nbytes: int) -> int:
    """预留转实写：预留减少、已写增加。返回该令牌累计实写量。

    2.1.20：同时记入 ``_unbanked``——这批字节已经落盘，但要等下一次目录扫描才进 bytes，
    在此之前必须由配额判定自己补上。
    """
    n = max(0, int(nbytes or 0))
    with _reserve_lock:
        entry = _reservations.get(token)
        if entry is None:
            return 0
        entry["reserved"] = max(0, int(entry["reserved"]) - n)
        entry["used"] = int(entry["used"]) + n
        entry["at"] = time.time()
        root = str(entry.get("root") or "")
        if n and root:
            _unbanked[root] = int(_unbanked.get(root, 0)) + n
        return int(entry["used"])


def add_upload(token: str, nbytes: int) -> int:
    """兼容老调用方：直接登记「已写入」字节，返回累计量。"""
    return commit(token, nbytes)


def end_upload(token: str) -> None:
    """上传结束（成功、失败或客户端断开）后结算，释放预留。"""
    with _reserve_lock:
        _reservations.pop(token, None)


def pending(root: str) -> int:
    """该目录下所有在途上传的（已写 + 已预留）字节数合计。"""
    _maybe_sweep()
    root = str(root or "")
    total = 0
    with _reserve_lock:
        for item in _reservations.values():
            if item["root"] == root:
                total += int(item["used"]) + int(item["reserved"])
    return total


def describe_reservations(root: str = "") -> dict:
    root = str(root or "")
    with _reserve_lock:
        items = [(it["root"], int(it["used"]), int(it["reserved"]))
                 for it in _reservations.values()]
    if root:
        items = [it for it in items if it[0] == root]
    return {"count": len(items),
            "bytes": sum(u + r for _root, u, r in items),
            "used": sum(u for _root, u, _r in items),
            "reserved": sum(r for _root, _u, r in items)}


def reserved_bytes(root: str = "") -> int:
    """该目录下「已预留但还没落盘」的字节数。"""
    _maybe_sweep()
    root = str(root or "")
    with _reserve_lock:
        return sum(int(it["reserved"]) for it in _reservations.values() if it["root"] == root)


def unbanked_bytes(root: str = "") -> int:
    """已经落盘、但要等下一次目录扫描才会被算进去的字节数（2.1.20）。"""
    with _reserve_lock:
        return int(_unbanked.get(str(root or ""), 0))


def footprint(root: str = "", extra: int = 0) -> dict:
    """配额判定的唯一口径（2.1.20 / 审查 P1-3）。

    = 扫描到的已用量 + 未落盘预留 + 扫描之后才写下去的字节 + 本次申请。
    `admit()`（逐块写入）与 `check_quota()`（会话建立 / 管理台 / FTP 写前）都走这里，
    两个协议得到的数字必须一致，也不会再把同一个文件的字节数算两遍。
    """
    root = str(root or "")
    extra = max(0, int(extra or 0))
    entry = usage(root) if root else {"bytes": 0, "complete": True, "scanning": False}
    banked = int(entry.get("bytes") or 0)
    reserved = reserved_bytes(root)
    unbanked = unbanked_bytes(root)
    return {"used": banked + reserved + unbanked + extra, "banked": banked,
            "reserved": reserved, "unbanked": unbanked, "extra": extra,
            "complete": bool(entry.get("complete", True)),
            "scanning": bool(entry.get("scanning"))}


def admit(token: str, root: str, quota_mb: int, nbytes: int, mode: str | None = None) -> dict:
    """写入前的原子判定 + 预留。

    一次锁内完成「算出含本块的在途量 → 按模式判定 → 通过则登记预留」，
    避免两个并发上传各自判定通过后一起把配额写爆。
    返回 dict：``ok`` / ``state`` / ``used`` / ``limit`` / ``reason``。
    """
    n = max(0, int(nbytes or 0))
    quota = int(quota_mb or 0)
    root = str(root or "")
    use_mode = (mode or MODE)
    if quota <= 0:
        return {"ok": True, "state": "unlimited", "used": 0, "limit": 0, "pending": 0,
                "mode": use_mode, "reason": ""}
    limit = quota * 1024 * 1024
    _maybe_sweep()
    # 2.1.20：口径统一到 footprint。目录扫描（慢，不能持锁）先做，
    # 「预留 + 扫描后新写」必须在锁内重新取，否则并发申请会各自看到旧的在途量。
    banked_fp = footprint(root)
    banked = int(banked_fp["banked"])
    complete = bool(banked_fp["complete"])
    with _reserve_lock:
        reserved = sum(int(it["reserved"]) for it in _reservations.values()
                       if it["root"] == root)
        unbanked = int(_unbanked.get(root, 0))
        inflight = reserved + unbanked
        used = banked + inflight + n
        if use_mode == "strict" and not complete:
            _bump("rejected")
            _bump("strict_guarded")
            return {"ok": False, "state": "counting_strict", "used": used, "limit": limit,
                    "pending": inflight + n, "mode": use_mode,
                    "reason": "严格模式：用量统计未完成，暂不接收写入"}
        if used >= limit:
            if use_mode == "loose":
                _bump("loose_allowed")
                if token:
                    item = _reservations.get(token)
                    if item is not None:
                        item["reserved"] = int(item["reserved"]) + n
                return {"ok": True, "state": "over_loose", "used": used, "limit": limit,
                        "pending": inflight + n, "mode": use_mode,
                        "reason": "宽松模式：已超配额，放行并告警"}
            _bump("rejected")
            return {"ok": False, "state": "over", "used": used, "limit": limit,
                    "pending": inflight + n, "mode": use_mode,
                    "reason": "账号组空间配额已满"}
        if not complete and used >= limit * (1 - QUOTA_HEADROOM):
            if use_mode == "loose":
                _bump("loose_allowed")
            else:
                _bump("rejected")
                return {"ok": False, "state": "over", "used": used, "limit": limit,
                        "pending": inflight + n, "mode": use_mode,
                        "reason": "已知量贴近配额上限且统计未完成，按超额处理"}
        if token:
            item = _reservations.get(token)
            if item is not None:
                item["root"] = root
                item["reserved"] = int(item["reserved"]) + n
        _bump("admitted")
        return {"ok": True, "state": "ok" if complete else "counting", "used": used,
                "limit": limit, "pending": inflight + n, "mode": use_mode, "reason": ""}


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
    if quota <= 0:
        return {"state": "unlimited", "over": False, "used": 0, "pending": 0,
                "quota": 0, "limit": 0, "complete": True, "scanning": False}
    # 2.1.20（P1-3）：与 admit() 同一个口径，不再各自算一套在途量
    deadline = time.perf_counter() + max(0.0, wait)
    fp = footprint(root, extra=extra)
    while not fp["complete"] and time.perf_counter() < deadline:
        time.sleep(0.1)
        fp = footprint(root, extra=extra)
    complete = bool(fp["complete"])
    used = int(fp["used"])
    total_pending = int(fp["reserved"]) + int(fp["unbanked"]) + extra
    limit = quota * 1024 * 1024
    mode = MODE
    if mode == "strict" and not complete:
        state = "over"
    elif used >= limit:
        state = "over"
        if mode == "loose":
            state = "over_loose"
    elif not complete and used >= limit * (1 - QUOTA_HEADROOM):
        # 统计没扫完但已知量已经贴近上限：宁可按超额处理，也不要写超
        state = "over"
    elif not complete:
        state = "counting"
    else:
        state = "ok"
    over = state in ("over",)
    return {"state": state, "over": over, "used": used, "pending": total_pending,
            "quota": quota, "limit": limit, "complete": complete, "mode": mode,
            "scanning": bool(fp.get("scanning")),
            "banked": int(fp.get("banked") or 0),
            "reserved": int(fp.get("reserved") or 0),
            "unbanked": int(fp.get("unbanked") or 0)}


def invalidate(root: str = "") -> None:
    """写入 / 删除 / 改名后调用，让下一次检查立即重扫。"""
    with _lock:
        if root:
            _cache.pop(str(root), None)
            _last_error.pop(str(root), None)
            # 2.1.20：缓存丢了，下一次会重扫把盘上一切算进来，unbanked 也就该清零
            _unbanked[str(root)] = 0
        else:
            # 2.1.25：清全部时要连 _unbanked 一起清。以前只清 _cache，之后 footprint 的
            # 扫描结果已经把盘上字节算进去了，却还把「已落盘但未入账」的字节再加一遍，
            # 会算重一遍（方向是多算、可能误拒，不会写爆，但口径统一后不应留这个例外）。
            _cache.clear()
            _unbanked.clear()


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


def scan_status(root: str = "") -> dict:
    """2.1.28：大目录进度与耗时快照（只读，不触发扫描）。

    root 为空时只看总体状态（是否有目录在扫）。页面/接口轮询这个，扫得慢也能看见「扫到哪了」。
    """
    key = str(root or "")
    now = time.time()
    with _lock:
        item = dict(_progress.get(key) or {})
        entry = dict(_cache.get(key) or {}) if key else {}
    files = int(item.get("files") or 0)
    dirs = int(item.get("dirs") or 0)
    running = bool(item.get("running"))
    seconds = float(item.get("seconds") or 0.0)
    if running:
        seconds = max(0.0, now - float(item.get("started_at") or now))
    slow = (not running) and (seconds >= SLOW_SECONDS or files >= BIG_FILES)
    return {"root": key, "known": bool(item), "running": running,
            "files": files, "dirs": dirs,
            "bytes": int(item.get("bytes") or entry.get("bytes") or 0),
            "seconds": round(seconds, 2), "slow": slow, "slow_limit": SLOW_SECONDS,
            "big_files": BIG_FILES, "complete": bool(item.get("complete", False)),
            "scanning": running or bool(entry.get("scanning")),
            "at": item.get("at") or entry.get("at") or 0,
            "hint": bigdir_hint(files, seconds, running=running, dirs=dirs)}


def scan_stats() -> dict:
    """2.1.42：容量扫描的缓存命中率与退化提示（日报与设置页用，只读不触发扫描）。

    口径写清楚，免得被当成「性能评分」：
    - ``requests``：调 ``usage()`` 的总次数（一次配额检查算一次）；
    - ``hits``：30 秒内直接命中缓存、没有重扫；
    - ``waiting``：前一次后台补全还没结束，先给已知量；
    - ``misses``：真扫了一次（含预算内扫完与被截断两种）；
    - ``incomplete``：扫描没在时间预算内扫完，配额判断走保守口径；
    - ``errors``：扫描出错次数（后台补全线程抛异常，或同步扫描撞上 OSError）。

    命中率只作趋势看：刚启动、频繁写入都会把命中率压低，不据此判定好坏；
    真正值得动手的是 ``incomplete`` 占比高（大目录）与 ``errors`` 非零（真错）。
    2.1.43（Muse 2.1.42 尾巴 #2）：命中率判据的分母剔掉 ``waiting``——那些请求是
    上一次补全没跑完、先拿旧数，怪不到「缓存被清」头上；waiting 占大头时另给一句。
    """
    with _scan_stats_lock:
        data = dict(SCAN_STATS)
        err_text = _last_scan_error["text"]
        err_at = float(_last_scan_error["at"] or 0.0)
    requests = int(data.get("requests") or 0)
    hits = int(data.get("hits") or 0)
    waiting = int(data.get("waiting") or 0)
    misses = int(data.get("misses") or 0)
    incomplete = int(data.get("incomplete") or 0)
    errors = int(data.get("errors") or 0)
    data["hit_rate"] = round(100.0 * hits / requests, 1) if requests else 0.0
    if requests:
        data["hit_text"] = "%d 次请求中 %d 次命中缓存（%.1f%%），重扫 %d 次" % (
            requests, hits, data["hit_rate"], misses)
    else:
        data["hit_text"] = "本次启动还没有容量扫描请求"
    data["last_error"] = err_text
    data["last_error_at"] = err_at
    data["degraded"] = False
    data["hint"] = ""
    if errors:
        data["degraded"] = True
        data["hint"] = "容量扫描出错 %d 次，最近一次：%s" % (
            errors, (err_text or "详情见日志")[:80])
    elif misses >= 4 and incomplete * 2 >= misses:
        data["degraded"] = True
        data["hint"] = ("容量扫描 %d 次里有 %d 次没在 %.0f 秒预算内扫完，"
                        "配额判断一直走保守口径（能写但慢，刷新可能看到旧数字）："
                        "建议按子目录拆到不同账号组或清理历史文件" % (
                            misses, incomplete, SCAN_BUDGET))
    elif (hits + misses) >= 8 and hits * 2 < (hits + misses):
        data["degraded"] = True
        if waiting * 2 >= requests:
            data["hint"] = ("容量扫描缓存命中率偏低（%s）：其中 %d 次是在等上一次扫描补完，"
                            "不是缓存被清；先看「没在预算内扫完」那一项是不是也高" % (
                                data["hit_text"], waiting))
        else:
            data["hint"] = ("容量扫描缓存命中率偏低（%s）：多半是刚启动或写入频繁时不断清缓存，"
                            "配额刷新会变慢；持续偏低再看是不是大目录" % data["hit_text"])
    # 2.1.45（Muse 2.1.43 尾巴 #1）：给 waiting 一句独立弱提示。
    # 原来 waiting 只挂在「命中率偏低」那个判据里面：waiting 占大头、但 hits+misses < 8
    # 或命中比例尚可时，既不判退化、也不给任何话——「一直在等补全」在页面上完全看不见。
    # 弱提示不判 degraded，也不进日报 warnings（不改变 ok），只作一句解释。
    data["note"] = ""
    if waiting and requests and waiting * 2 >= requests and not data["degraded"]:
        data["note"] = ("%d 次请求里有 %d 次在等上一次扫描补完（先给已知量，不是缓存被清）；"
                        "补全若一直卡着，再看「没在预算内扫完」那一项" % (requests, waiting))
    return data


def reset_scan_stats() -> None:
    """用例之间清扫描记账（不影响缓存本身）。"""
    with _scan_stats_lock:
        for key in SCAN_STATS:
            SCAN_STATS[key] = 0
        _last_scan_error["text"] = ""
        _last_scan_error["at"] = 0.0


def reset_for_tests() -> None:
    with _lock:
        _cache.clear()
        _scanning.clear()
        _last_error.clear()
        # 2.1.25：_unbanked 也要清，否则上一个用例留下的「未入账字节」串到下一个用例
        _unbanked.clear()
        # 2.1.28：扫描进度是运行态，用例之间不该串
        _progress.clear()
    with _reserve_lock:
        _reservations.clear()
    reset_scan_stats()
    reset_stats()
    set_mode("standard")
