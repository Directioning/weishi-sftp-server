"""1.9.12（审查意见 #29 / #31）：跨协议会话计数与账号流量统计。

SFTP 与 FTP 各自维护自己的 sessions 字典，但「这个账号 / 这个组 / 整机一共多少条连接」
在分成两个协议之后就无法只靠各自的字典回答了，所以这里放一份共享登记表：

- 会话登记：sid → (protocol, username, group_id)，进程内、线程安全，服务停止或重启即清空；
  三级并发限制（账号 / 账号组 / 全站）都基于它判定，因此同一账号 SFTP + FTP 加起来算。
- 流量统计：按 (账号, 本地日期) 累加，先记内存、攒够阈值再落库
  （traffic_daily 表），避免每个数据块都写一次 SQLite。

单独成模块而不是塞进 database 的原因：这里是运行期状态，不能因为数据库短暂不可用
就让登录失败或连接计数错乱，所以内存账本始终是准的，落库失败只记日志。
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta

from . import database as db

log = logging.getLogger("limits")

# ---------------------------------------------------------------- 会话登记

_sess_lock = threading.Lock()
# sid -> [protocol, username, group_id, created]
_sessions: dict[str, list] = {}

# 2.1.54：登记/注销的累计计数，用来做「登记 − 注销 = 现在还在」的守恒核对。
# 以前只有一个当前字典，登记多了一次或注销少了一次都看不出来——两次登记会把并发
# 名额算重，注销多打一次又会把别人的名额放掉，两种都不会自己报错。
_SESS_BY_USER_CAP = 200
_sess_totals = {"registered": 0, "unregistered": 0, "unknown_unreg": 0}
_sess_by_user: dict[str, list] = {}   # username -> [registered, unregistered]

# 2.0.1：并发排队（准入）的运行期计数，供界面「限速与队列」卡片使用
# 2.1.40：补 entered / cancelled 两个计数，并把排队状态机（开始 / 获得空位 / 超时 / 取消）
# 逐条写进日志——2.1.36 的幽灵会话就是靠日志挖出来的，这条线要常态化。
_adm_lock = threading.Lock()
_adm_waiting = 0
_adm_peak_waiting = 0
_adm_admitted = 0
_adm_rejected = 0
_adm_entered = 0
_adm_cancelled = 0
_adm_max_wait = 0.0
_adm_waiters_by_user: dict[str, int] = {}
# 2.1.54：每个账号的排队结局分布（放行 / 超时 / 取消），与登记、回收三条来源对齐用
_ADM_USER_CAP = 200
_adm_outcome_by_user: dict[str, list] = {}   # username -> [admitted, rejected, cancelled]


def _waiters_for(username: str) -> int:
    with _adm_lock:
        return int(_adm_waiters_by_user.get(str(username), 0))


def admission_stats() -> dict:
    with _adm_lock:
        return {
            "waiting": _adm_waiting,
            "peak_waiting": _adm_peak_waiting,
            "entered": _adm_entered,
            "admitted": _adm_admitted,
            "rejected": _adm_rejected,
            "cancelled": _adm_cancelled,
            "max_wait_ms": round(_adm_max_wait * 1000.0, 1),
            "by_user": dict(_adm_waiters_by_user),
            # 2.1.54：每账号结局分布，键固定为 admitted / rejected / cancelled
            "by_user_outcome": {u: {"admitted": v[0], "rejected": v[1], "cancelled": v[2]}
                                for u, v in _adm_outcome_by_user.items()},
        }


def session_totals() -> dict:
    """2.1.54：登记 / 注销累计与每账号明细，供「登记 − 注销 = 现在」守恒核对。"""
    with _sess_lock:
        return {
            "registered": _sess_totals["registered"],
            "unregistered": _sess_totals["unregistered"],
            "unknown_unreg": _sess_totals["unknown_unreg"],
            "live": len(_sessions),
            "by_user": {u: {"registered": v[0], "unregistered": v[1]}
                        for u, v in _sess_by_user.items()},
        }


def reset_admission_stats() -> None:
    global _adm_waiting, _adm_peak_waiting, _adm_admitted, _adm_rejected
    global _adm_entered, _adm_cancelled, _adm_max_wait
    with _adm_lock:
        _adm_waiting = _adm_peak_waiting = _adm_admitted = _adm_rejected = 0
        _adm_entered = _adm_cancelled = 0
        _adm_max_wait = 0.0
        _adm_waiters_by_user.clear()
        _adm_outcome_by_user.clear()


def register(sid: str, protocol: str, username: str, group_id: int = 0) -> None:
    """登记一条已通过认证的连接。sid 必须唯一（SFTP 与 FTP 各自生成）。"""
    if not sid:
        return
    with _sess_lock:
        key = str(sid)
        if key in _sessions:
            # 同一 sid 登记两次会把并发名额算重，以往静默覆盖；这里至少留下痕迹
            log.warning("会话登记重复 sid=%s 账号=%s（覆盖原登记）", key, username)
        _sessions[key] = [str(protocol), str(username), int(group_id or 0), time.time()]
        _sess_totals["registered"] += 1
        user = str(username)
        rec = _sess_by_user.get(user)
        if rec is None and len(_sess_by_user) < _SESS_BY_USER_CAP:
            rec = _sess_by_user[user] = [0, 0]
        if rec:
            rec[0] += 1


def unregister(sid: str) -> None:
    with _sess_lock:
        key = str(sid)
        removed = _sessions.pop(key, None)
        _sess_totals["unregistered"] += 1
        user = str(removed[1]) if removed else ""
        if removed is None:
            # 注销一个不在登记表里的 sid：可能是重复注销（会放掉别人的名额），留痕以便对账
            _sess_totals["unknown_unreg"] += 1
            log.debug("会话注销了不存在 sid=%s（重复注销或已经回收）", key)
            return
        rec = _sess_by_user.get(user)
        if rec is None and len(_sess_by_user) < _SESS_BY_USER_CAP:
            rec = _sess_by_user[user] = [0, 0]
        if rec:
            rec[1] += 1


def clear() -> None:
    """服务停止 / 测试用：清空全部登记（累计计数一并归零，守恒核对才对得上）。"""
    with _sess_lock:
        _sessions.clear()
        _sess_totals["registered"] = _sess_totals["unregistered"] = 0
        _sess_totals["unknown_unreg"] = 0
        _sess_by_user.clear()


def snapshot() -> list[dict]:
    with _sess_lock:
        return [{"sid": sid, "protocol": v[0], "username": v[1], "group_id": v[2],
                 "created": v[3]} for sid, v in _sessions.items()]


def counts(username: str = "", group_id: int = 0) -> dict:
    """一次遍历算三个口径，登录路径上不用扫三遍。"""
    user_n = group_n = 0
    with _sess_lock:
        total = len(_sessions)
        for proto, name, gid, _created in _sessions.values():
            if username and name == username:
                user_n += 1
            if group_id and gid == int(group_id):
                group_n += 1
    return {"user": user_n, "group": group_n, "all": total}


def check_admission(username: str, group_id: int = 0, user_limit: int = 0,
                    group_limit: int = 0, global_limit: int = 0,
                    wait_seconds: float = 0.0, is_cancelled=None) -> tuple[bool, str]:
    """三级并发判定：账号 → 账号组 → 全站，逐级给出具体原因。

    0 或负数一律视为「该级不限」，方便只开其中一两级。

    2.0.1：超额时不再立刻拒绝——`wait_seconds > 0` 时先排队等空位，等到了就放行，
    等不到再拒绝并说明等了多久。两种协议（SFTP / FTP）都走这里，所以行为一致。

    2.1.36：排队期间每轮调 `is_cancelled()`（传了就调）判断客户端是否还活着。
    以前客户端已经断开，服务端仍把整个等待时间排满（缺省 5 秒），这段时间线程白占；
    更糟的是紧随其后的新连接会在握手前被断开，客户端只看到
    「transport shut down or saw EOF」，被误读成并发计数丢了。
    """
    user_limit, group_limit, global_limit = int(user_limit or 0), int(group_limit or 0), \
        int(global_limit or 0)

    def _judge() -> tuple[bool, str]:
        c = counts(username, group_id)
        if user_limit > 0 and c["user"] >= user_limit:
            return False, f"该账号并发连接已达上限 {user_limit}"
        if group_limit > 0 and c["group"] >= group_limit:
            return False, f"所属账号组并发连接已达上限 {group_limit}"
        if global_limit > 0 and c["all"] >= global_limit:
            return False, f"全站并发连接已达上限 {global_limit}"
        return True, ""

    ok, why = _judge()
    wait_seconds = float(wait_seconds or 0)
    if ok or wait_seconds <= 0:
        return ok, why

    deadline = time.monotonic() + wait_seconds
    started = time.monotonic()
    global _adm_waiting, _adm_peak_waiting, _adm_admitted, _adm_rejected
    global _adm_entered, _adm_cancelled, _adm_max_wait
    with _adm_lock:
        _adm_waiting += 1
        _adm_entered += 1
        if _adm_waiting > _adm_peak_waiting:
            _adm_peak_waiting = _adm_waiting
        _adm_waiters_by_user[username] = int(_adm_waiters_by_user.get(username, 0)) + 1
        depth = _adm_waiting
    # 2.1.41：开头的「在排」含自己，三种结局的「在排」都在递减后打（不含自己），
    # 口径只差这一处，所以在开头那条里显式标注「在排含本条」，翻日志对账不会差 1。
    log.info("准入排队 开始 user=%s 原因=%s 等待上限=%.1fs 队列深度=%d 计数=%s（在排含本条）",
             username, why or "并发已满", wait_seconds, depth, _adm_counter_text())
    outcome = "timeout"      # timeout / admit / cancel
    cancel_reason = ""
    try:
        while time.monotonic() < deadline:
            if is_cancelled is not None:
                try:
                    if is_cancelled():
                        outcome = "cancel"
                        cancel_reason = "客户端已断开"
                        break
                except Exception:  # noqa: BLE001 - 探测不能把准入带崩
                    pass
            # 排队位置：同账号在排的人数 + 自己；预估等待按已等时间与队列长度估
            position = 1 + _waiters_for(username)
            time.sleep(min(0.05, max(0.01, position * 0.01)))
            ok, _why = _judge()
            if ok:
                outcome = "admit"
                break
    finally:
        with _adm_lock:
            _adm_waiting = max(0, _adm_waiting - 1)
            left = int(_adm_waiters_by_user.get(username, 0)) - 1
            if left > 0:
                _adm_waiters_by_user[username] = left
            else:
                _adm_waiters_by_user.pop(username, None)

    waited = time.monotonic() - started
    with _adm_lock:
        _adm_max_wait = max(_adm_max_wait, waited)
        if outcome == "admit":
            _adm_admitted += 1
            slot = 0
        elif outcome == "cancel":
            _adm_cancelled += 1
            slot = 2
        else:
            _adm_rejected += 1
            slot = 1
        # 2.1.54：按账号记结局分布，和「登记 / 回收」两本账对齐时不用去翻日志
        rec = _adm_outcome_by_user.get(username)
        if rec is None and len(_adm_outcome_by_user) < _ADM_USER_CAP:
            rec = _adm_outcome_by_user[username] = [0, 0, 0]
        if rec:
            rec[slot] += 1
    # 三条结局统一在递减之后打快照：在排不含本条，与开头那条的标注一一对应
    snap = _adm_counter_text()
    if outcome == "admit":
        log.info("准入排队 获得空位 user=%s 等了=%.2fs 计数=%s", username, waited, snap)
        return True, ""
    if outcome == "cancel":
        log.info("准入排队 取消 user=%s 原因=%s 等了=%.2fs 计数=%s",
                 username, cancel_reason or "客户端已断开", waited, snap)
        return False, "排队中客户端已断开，取消等待"
    log.warning("准入排队 超时 user=%s 原因=%s 等了=%.2fs 计数=%s",
                username, why or "仍无空位", waited, snap)
    return False, f"{why}（已排队 {waited:.1f} 秒仍无空位）"


def _adm_counter_text() -> str:
    """排队计数快照（写进日志用）。调用前不持锁，自己拿。"""
    with _adm_lock:
        return ("在排=%d 峰值=%d 进入=%d 放行=%d 超时=%d 取消=%d 最长=%.0fms"
                % (_adm_waiting, _adm_peak_waiting, _adm_entered, _adm_admitted,
                   _adm_rejected, _adm_cancelled, _adm_max_wait * 1000.0))


# ---------------------------------------------------------------- 流量统计

_traffic_lock = threading.Lock()
# (username, day) -> [up, down, 上次落库时间]
_pending: dict[tuple[str, str], list] = {}
_dirty_rows = 0
FLUSH_BYTES = 4 * 1024 * 1024   # 攒够 4 MB 就落库
FLUSH_INTERVAL = 30.0           # 或者距上次落库超过 30 秒
_last_flush = time.time()
_last_purge_day = ""


def today_key() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def add(username: str, uploaded: int = 0, downloaded: int = 0) -> None:
    """记一次传输的字节数。单文件结束时调用，不做每块累加。"""
    username = str(username or "").strip()
    uploaded, downloaded = int(uploaded or 0), int(downloaded or 0)
    if not username or (uploaded <= 0 and downloaded <= 0):
        return
    day = today_key()
    key = (username, day)
    due = False
    with _traffic_lock:
        row = _pending.get(key)
        if row is None:
            row = _pending[key] = [0, 0, 0.0]
        row[0] += uploaded
        row[1] += downloaded
        global _dirty_rows
        _dirty_rows += 1
        pending_bytes = sum(r[0] + r[1] for r in _pending.values())
        if pending_bytes >= FLUSH_BYTES or (time.time() - _last_flush) >= FLUSH_INTERVAL:
            due = True
    if due:
        flush()


def pending_rows() -> int:
    with _traffic_lock:
        return len(_pending)


def flush(force: bool = False) -> int:
    """把内存里的增量写进 traffic_daily。返回写入的行数。

    只扣掉「本次确实写成功」的那部分字节：落库过程中新来的字节继续留在内存账本里，
    下一轮再写，所以长时间传输也不会丢数。
    """
    global _dirty_rows, _last_flush
    with _traffic_lock:
        if not _pending:
            _last_flush = time.time()
            return 0
        rows = [(name, day, int(v[0]), int(v[1])) for (name, day), v in _pending.items() if
                v[0] or v[1]]
    if not rows:
        return 0
    try:
        db.traffic_add_rows(rows)
    except Exception:  # noqa: BLE001 - 落库失败保留内存账本
        log.warning("流量统计落库失败，保留 %s 行待重试", len(rows), exc_info=True)
        return 0
    with _traffic_lock:
        for name, day, up, down in rows:
            cur = _pending.get((name, day))
            if cur is None:
                continue
            cur[0] -= up
            cur[1] -= down
            if cur[0] <= 0 and cur[1] <= 0:
                _pending.pop((name, day), None)
        _dirty_rows = 0
        _last_flush = time.time()
    _purge_if_new_day()
    return len(rows)


def _purge_if_new_day() -> None:
    """每天最多一次：清掉 400 天前的流量行，避免表无限增长。"""
    global _last_purge_day
    day = today_key()
    if _last_purge_day == day:
        return
    _last_purge_day = day
    try:
        cutoff = (datetime.now() - timedelta(days=400)).strftime("%Y-%m-%d")
        db.traffic_purge_before(cutoff)
    except Exception:  # noqa: BLE001
        log.debug("清理历史流量失败", exc_info=True)


# ---------------------------------------------------------------- 查询（含未落库增量）

def _pending_for(prefix_day: str = "", username: str = "") -> dict[tuple[str, str], list[int]]:
    """把还没落库的增量也算进查询结果，避免页面显示比实际少一截。"""
    out: dict[tuple[str, str], list[int]] = {}
    with _traffic_lock:
        for (name, day), v in _pending.items():
            if username and name != username:
                continue
            if prefix_day and not day.startswith(prefix_day):
                continue
            out[(name, day)] = [v[0], v[1]]
    return out


def user_totals(username: str, day_from: str, day_to: str) -> dict:
    """某账号在 [day_from, day_to] 区间内的上行/下行累计。"""
    up, down = db.traffic_user_range(username, day_from, day_to)
    for (_name, day), (u, d) in _pending_for(username=username).items():
        if day_from <= day <= day_to:
            up += u
            down += d
    return {"up": int(up), "down": int(down)}


def user_summary(username: str) -> dict:
    """账号页用：今日 + 本月。"""
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    month_start = now.strftime("%Y-%m-01")
    return {
        "today": user_totals(username, today, today),
        "month": user_totals(username, month_start, today),
    }


def overview(day_from: str, day_to: str) -> dict[str, dict]:
    """区间内按账号汇总；页面表格直接用。"""
    rows: dict[str, dict] = {}
    for row in db.traffic_rows(day_from, day_to):
        item = rows.setdefault(row["username"], {"up": 0, "down": 0})
        item["up"] += int(row["up_bytes"] or 0)
        item["down"] += int(row["down_bytes"] or 0)
    for (name, day), (u, d) in _pending_for().items():
        if day_from <= day <= day_to:
            item = rows.setdefault(name, {"up": 0, "down": 0})
            item["up"] += u
            item["down"] += d
    return rows


def daily_series(username: str = "", days: int = 7) -> list[dict]:
    """最近 N 天逐日汇总（username 为空则是全站），用于折线/柱状展示。"""
    end = datetime.now().date()
    start = end - timedelta(days=max(1, int(days)) - 1)
    key_from, key_to = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    buckets = {(start + timedelta(days=i)).strftime("%Y-%m-%d"): [0, 0]
               for i in range((end - start).days + 1)}
    for row in db.traffic_rows(key_from, key_to, username=username):
        b = buckets.get(row["day"])
        if b is None:
            continue
        b[0] += int(row["up_bytes"] or 0)
        b[1] += int(row["down_bytes"] or 0)
    for (name, day), (u, d) in _pending_for(username=username).items():
        b = buckets.get(day)
        if b is None:
            continue
        b[0] += u
        b[1] += d
    return [{"day": day, "up": v[0], "down": v[1]} for day, v in sorted(buckets.items())]


def reset_for_tests() -> None:
    """测试用：清空登记表与内存增量（不写库）。"""
    global _last_flush, _dirty_rows, _last_purge_day
    clear()
    with _traffic_lock:
        _pending.clear()
        _dirty_rows = 0
        _last_flush = time.time()
        _last_purge_day = ""
