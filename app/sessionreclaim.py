# -*- coding: utf-8 -*-
"""2.1.38：会话回收兜底——登记表里有、实际连接已经不在的会话，周期性清掉。

为什么做：2.1.36 / 2.1.37 的「幽灵会话」（客户端已经走了、服务端还登记着这条会话）
是照着现场日志一点点挖出来的，两次都发生在「登记之后、连接刚断」的窗口里。
2.1.36 / 2.1.37 已经在握手前后和排队准入时各补了一次探测，但那都只是某个时刻的检查：
只要还有任何一条路径漏掉一次 `remove_session`，这条幽灵会话就会一直占着账号的并发名额，
现场表现就是「明明没人连，却提示并发上限」。

做法：不改共享登记表（`limits`）的语义，只在它旁边加一个回收器：

- 各协议在自己的服务对象上注册探针 `probe(sid) -> True / False / None`：
  True = 这条连接确实还在；False = 这条连接已经不在了（包括服务自己的会话表里没有）；
  None = 这一轮判断不了（探针异常 / 拿不到套接字），**不猜，不动**；
- 回收器每 30 秒扫一遍登记表，只看创建超过 60 秒的会话；
- 连续两轮都判 False 才回收——单次误判不动手，避免把正在握手中、
  或会话表正在增删的瞬间误伤；
- 回收时写审计 `session_reclaim`，带协议 / 账号 / 原因，事后能查是哪条被清掉的。

为什么放独立线程而不是塞进心跳：心跳线程的约定是「只写心跳文件，别的什么都不做」，
它负责在被卡死时诚实暴露真相；回收要探套接字，可能阻塞，不能拖累心跳。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from . import limits, recailledger

log = logging.getLogger("sessionreclaim")

# 只在登记超过这么久之后才探：握手 / 认证刚登记完的会话先给足时间
MIN_AGE_SECONDS = 60.0
# 连续几轮都判「已走」才回收
STRIKES_BEFORE_REAP = 2

# 2.1.47：回收原因口径——把「为什么判这条会话不在」拆开记，不再一律算「已走」。
# 三个口径对应三种现场真相，日报里分列出来，事后才知道是该修登记表还是该修探针。
REASON_GONE = "gone"          # 探针判客户端已走（连接确实死了 / 对端已关）
REASON_MISSING = "missing"    # 服务自己的会话表里根本没有这条（登记表残留）
REASON_ERROR = "probe_error"  # 探针自己抛异常，判断不了
REASON_NO_PROBE = "no_probe"  # 该协议没注册探针，判断不了
# 2.1.52：探针判断不了（拿不到套接字 / 探针抛异常）时，去看服务自己的会话清单里
# 还有没有这条。清单里也没有，就是第二证据成立：登记表里这条是真残留。
REASON_PEER_ABSENT = "peer_absent"
REASON_LABELS = {
    REASON_GONE: "探针判客户端已走",
    REASON_MISSING: "服务会话表里没有",
    REASON_ERROR: "探针异常跳过",
    REASON_NO_PROBE: "该协议没注册探针",
    REASON_PEER_ABSENT: "第二证据：服务清单里已无此会话",
}
_BLAME = (REASON_GONE, REASON_MISSING, REASON_PEER_ABSENT, REASON_ERROR, REASON_NO_PROBE)
# 「这一轮判了还在」单独计一档：它不是问题原因，只为了让分布的总数能和检查次数对上
REASON_ALIVE = "alive"

_lock = threading.Lock()
_probes: dict[str, Callable[[str], Any]] = {}
# 2.1.52：协议侧的「对端清单」——服务自己当前持有的会话 sid 集合的来源。
# 只回答「服务自己有没有这条」，不回答「连接还活着没有」，所以它只是第二证据。
_peer_lists: dict[str, Callable[[], Any]] = {}
# 2.1.58：清单注册时一并交来的「服务是否在运行」判据。
# 空清单本身说明不了什么——服务没起来时它也是空的（分不清「没在服务」还是「真没有会话」）。
# 有了这个判据就能分开：服务确实在运行、清单又是空的，才按「真没有会话」处理。
_peer_running: dict[str, Callable[[], Any]] = {}
_strikes: dict[str, int] = {}
_checks = 0
_reaped = 0
_last_run: float = 0.0
_reason_total: dict[str, int] = {k: 0 for k in _BLAME + (REASON_ALIVE,)}
_reaped_by_reason: dict[str, int] = {k: 0 for k in _BLAME}
# 第二证据的命中分布：absent=清单里没有（按不在处理）/ present=清单里还有 / none=问不到
_evidence: dict[str, int] = {"absent": 0, "present": 0, "none": 0, "vacant": 0}

# 2.1.54：最近回收台账（sid → 记录）。回收器以前只累加计数，问不到「这条是不是被回收过」，
# 也就没法回答「有没有重复回收 / 回收之后又出现同一条」。台账有上限。
# 2.1.60：台账落一份小文件（``reclaim_ledger.json``，上限 200 条）到数据目录，重启后仍可对账。
_REAPED_LEDGER_MAX = recailledger.MAX_ITEMS
_reaped_ledger: dict[str, dict] = {}
_reap_dupes = 0
# 2.1.60：台账是否已从文件读过一次。读过就不再读——本进程回收的记录以内存为准，
# 反过来重读文件会把内存里更新的记录盖回旧的。
_ledger_loaded = False


def _ensure_ledger_loaded() -> dict:
    """进程起来后第一次取台账时，把上一次进程留在数据目录里的记录读回来。

    只在没读过时读一次；读失败也只当空台账，不影响回收与页面。
    """
    global _ledger_loaded
    with _lock:
        if _ledger_loaded:
            return {"loaded": 0, "merged": 0, "trimmed": 0}
        _ledger_loaded = True
        # 文件很小（上限 200 条），一次读盘放在锁里，省得边读边改成半条
        return recailledger.merge_into(_reaped_ledger)


def reload_ledger_from_disk() -> dict:
    """强制重读一次台账文件（自检 / 用例用；正常路径只在启动后第一次读）。"""
    global _ledger_loaded
    with _lock:
        _ledger_loaded = True
        return recailledger.merge_into(_reaped_ledger)


def _norm_probe_result(result: Any) -> tuple[bool | None, str]:
    """把探针返回值归一成 (alive, reason)。

    2.1.47 之前探针只回 True / False / None；现在允许直接回原因字符串
    （`"gone"` / `"missing"`），语义等同于「False + 说明为什么」。
    老探针照旧工作，新探针能把「服务会话表里没有」和「客户端已走」分开。
    """
    if isinstance(result, str):
        key = result.strip().lower()
        if key in (REASON_GONE, REASON_MISSING):
            return False, key
        if key in (REASON_ERROR, REASON_NO_PROBE):
            return None, key
    if result is True:
        return True, ""
    if result is False:
        return False, REASON_GONE
    return None, REASON_ERROR


def register_probe(protocol: str, probe: Callable[[str], Any]) -> None:
    """注册某协议的会话探针（重复注册以后来的为准）。"""
    if not protocol or not callable(probe):
        return
    with _lock:
        _probes[str(protocol).upper()] = probe


def unregister_probe(protocol: str, probe: Callable[[str], Any] | None = None) -> None:
    """注销探针。传了 probe 就只在同一个探针对象时才注销（避免新实例的探针被老实例摘掉）。"""
    key = str(protocol or "").upper()
    with _lock:
        current = _probes.get(key)
        if current is None:
            return
        if probe is not None and current is not probe:
            return
        _probes.pop(key, None)


def probes() -> list[str]:
    with _lock:
        return sorted(_probes)


def register_peer_list(protocol: str, source: Callable[[], Any],
                       running: Callable[[], Any] | None = None) -> None:
    """2.1.52：注册某协议的「对端清单」来源（返回该协议当前持有的 sid 集合）。

    探针判断不了时用它当第二证据。

    2.1.58：可以再交一个 `running` 判据（返回「该协议服务此刻是否在运行」）。
    - 清单非空且不含该 sid → 清单里已无此会话（第二证据成立），与以前一样；
    - 清单为空时，只有 `running()` 明确回 True 才按「真没有会话」处理（第二证据成立）；
      服务没在运行、`running()` 抛异常、或压根没交这个判据 → 仍然「不拿它下结论」。
      回归里发现的坑：服务刚停 / 没起来时清单本来就是空的，拿它当证据会把
      重启瞬间还挂着的会话误判成残留。
    """
    if not protocol or not callable(source):
        return
    key = str(protocol).upper()
    with _lock:
        _peer_lists[key] = source
        # 重新注册时判据以后来的为准：这次没交就摘掉旧的，免得和另一批对象串着用
        if callable(running):
            _peer_running[key] = running
        else:
            _peer_running.pop(key, None)


def unregister_peer_list(protocol: str, source: Callable[[], Any] | None = None) -> None:
    key = str(protocol or "").upper()
    with _lock:
        current = _peer_lists.get(key)
        if current is None:
            return
        if source is not None and current is not source:
            return
        _peer_lists.pop(key, None)
        _peer_running.pop(key, None)


def peer_lists() -> list[str]:
    with _lock:
        return sorted(_peer_lists)


def peer_running() -> list[str]:
    """2.1.58：哪些协议交了「服务是否在运行」判据（只看登记，不去调它）。"""
    with _lock:
        return sorted(_peer_running)


def _service_running(protocol: str, running_map: dict) -> bool | None:
    """2.1.58：该协议的服务此刻在不在运行。True/False，问不到或没交判据时 None。"""
    probe = running_map.get(protocol)
    if probe is None:
        return None
    try:
        val = probe()
    except Exception:  # noqa: BLE001 - 判据自己炸了只能是「说不清」
        log.debug("服务运行判据异常 协议=%s", protocol, exc_info=True)
        return None
    if val is True:
        return True
    if val is False:
        return False
    return None


def _second_evidence(protocol: str, sid: str, peer_map: dict,
                     running_map: dict | None = None) -> tuple[bool | None, str]:
    """2.1.52：第二证据——对端（服务自己）的会话清单里还有没有这条 sid。

    返回 (结论, 口径)：
      (True,  "present") 清单里还有这条；
      (False, "absent")  清单非空、里面没有这条；
      (False, "vacant")  2.1.58：服务在运行且清单为空 —— 真没有会话，等于清单里没有这条；
      (None,  "none")    问不到（没注册 / 抛异常 / 清单为空且服务没在运行或说不清）。
    """
    source = peer_map.get(protocol)
    if source is None:
        return None, "none"
    try:
        items = source()
    except Exception:  # noqa: BLE001 - 第二证据拿不到不影响主判定
        log.debug("对端清单读取失败 协议=%s", protocol, exc_info=True)
        return None, "none"
    if items is None:
        return None, "none"
    try:
        known = {str(x) for x in items}
    except TypeError:
        return None, "none"
    if not known:
        # 2.1.58：空清单先看服务在不在运行。服务确实在跑、清单又是空的，
        # 那这条 sid 一定不在清单里（真没有会话），可以算第二证据；
        # 服务没在跑 / 说不清时，空清单分不清「服务没起」还是「真没有会话」，
        # 不拿它下结论。
        if (running_map and _service_running(protocol, running_map)) is True:
            return False, "vacant"
        return None, "none"
    return (str(sid) in known), ("present" if str(sid) in known else "absent")


def _is_history(rec: Any) -> bool:
    """这条台账记录是不是上一次进程写的（2.1.60）。"""
    try:
        own = float((rec or {}).get("own") or 0)
    except (TypeError, ValueError, AttributeError):
        return False
    return bool(own) and own != recailledger.boot_mark()


def stats() -> dict:
    _ensure_ledger_loaded()
    with _lock:
        return {"probes": sorted(_probes), "checks": _checks, "reaped": _reaped,
                "strikes": len(_strikes), "last_run": _last_run,
                # 2.1.47：判断口径的累计分布 + 各口径实际回收了多少条
                "reasons": dict(_reason_total),
                "reaped_by_reason": dict(_reaped_by_reason),
                # 2.1.52：第二证据（对端清单）的命中分布与已注册清单
                "peer_lists": sorted(_peer_lists), "peer_evidence": dict(_evidence),
                # 2.1.58：哪些协议交了「服务是否在运行」判据（空清单判定口径的前置条件）
                "peer_running": sorted(_peer_running),
                # 2.1.54：回收台账规模与重复回收次数
                "ledger_size": len(_reaped_ledger), "reap_dupes": _reap_dupes,
                # 2.1.60：台账已落文件——带一句文件状态，以及其中几条来自上一次进程
                "ledger_file": recailledger.info(),
                "ledger_history": sum(1 for v in _reaped_ledger.values()
                                      if _is_history(v))}


def reaped_ledger(limit: int = 50) -> list[dict]:
    """2.1.54：最近被回收的会话（新的在前），给对账页与日报用。

    2.1.60：里面可能包含上一次进程留下的记录，每条带 ``stale`` 标明来源；
    页面据此区分「本进程回收的」与「重启前回收的」。
    """
    _ensure_ledger_loaded()
    with _lock:
        items = [dict(v) for v in _reaped_ledger.values()]
    boot = recailledger.boot_mark()
    for item in items:
        try:
            own = float(item.get("own") or 0)
        except (TypeError, ValueError):
            own = 0.0
        item["stale"] = bool(own) and own != boot
        item["when_text"] = "重启前" if item["stale"] else "本进程"
    items.sort(key=lambda v: float(v.get("last") or 0), reverse=True)
    return items[:max(0, int(limit))]


def reason_text(reasons: dict) -> str:
    """把口径分布压成一句人话（日报 / 页面用）。"""
    parts = []
    for key in _BLAME:
        n = int((reasons or {}).get(key) or 0)
        if n:
            parts.append("%s %d" % (REASON_LABELS[key], n))
    return "；".join(parts) if parts else "本轮没有需要判断的会话"


def reset_for_tests() -> None:
    global _checks, _reaped, _last_run, _reap_dupes, _ledger_loaded
    with _lock:
        _probes.clear()
        _peer_lists.clear()
        _peer_running.clear()
        _strikes.clear()
        _checks = 0
        _reaped = 0
        _last_run = 0.0
        _reaped_ledger.clear()
        _reap_dupes = 0
        # 2.1.60：reset 之后不再自动把文件里的旧记录读回来，用例要读就显式
        # 调 reload_ledger_from_disk()，免得共用数据目录时互相串。
        _ledger_loaded = True
        for key in _BLAME + (REASON_ALIVE,):
            _reason_total[key] = 0
        for key in _BLAME:
            _reaped_by_reason[key] = 0
        for key in _evidence:
            _evidence[key] = 0


def _audit(sid: str, protocol: str, username: str, reason: str,
           rounds: int = STRIKES_BEFORE_REAP) -> None:
    try:
        from . import database as db
        label = REASON_LABELS.get(reason, reason)
        db.audit("session_reclaim", username=username,
                 detail=("回收幽灵会话 sid=%s 协议=%s：连续 %d 轮判定客户端已不在（原因：%s），"
                         "释放并发名额" % (sid, protocol, rounds, label))[:200])
    except Exception:  # noqa: BLE001 - 审计写不进去不能反过来影响回收
        log.debug("回收会话写审计失败", exc_info=True)


def reconcile(now: float | None = None, min_age: float = MIN_AGE_SECONDS,
              strikes: int = STRIKES_BEFORE_REAP) -> dict:
    """扫一遍登记表，按探针结果回收幽灵会话。返回本轮结果（给日志 / 心跳 / 日报用）。"""
    global _checks, _reaped, _last_run, _reap_dupes
    _ensure_ledger_loaded()
    now = float(now or time.time())
    min_age = max(0.0, float(min_age))
    required = max(1, int(strikes))
    snap = limits.snapshot()
    live_sids = {str(item.get("sid")) for item in snap}
    with _lock:
        _last_run = now
        probe_map = dict(_probes)
        peer_map = dict(_peer_lists)
        running_map = dict(_peer_running)
        # 已经不在登记表里的 sid，连同它的记账一起清掉，账本不越攒越大
        for sid in [k for k in _strikes if k not in live_sids]:
            _strikes.pop(sid, None)
    reaped: list[dict] = []
    checked = 0
    skipped = 0
    unknown = 0
    evidenced = 0
    reasons = {key: 0 for key in _BLAME}
    for item in snap:
        sid = str(item.get("sid") or "")
        if not sid:
            continue
        proto = str(item.get("protocol") or "").upper()
        try:
            created = float(item.get("created") or now)
        except (TypeError, ValueError):
            created = now
        if now - created < min_age:
            skipped += 1
            continue
        probe = probe_map.get(proto)
        reason = ""
        if probe is None:
            # 没注册探针也去看一眼第二证据：协议没探针不代表问不到它的会话清单
            alive, reason = None, REASON_NO_PROBE
        else:
            try:
                alive, reason = _norm_probe_result(probe(sid))
            except Exception:  # noqa: BLE001 - 探针自己炸了只能算「判断不了」
                # 2.1.39（Muse 复审 2.1.38 尾巴 #2）：探针异常计入 unknown，不再冒充 checked
                log.debug("会话探针异常，本轮跳过 sid=%s", sid, exc_info=True)
                alive, reason = None, REASON_ERROR
        if alive is None:
            # 2.1.52：探针判断不了时，补第二证据——对端（服务自己）的会话清单里
            # 还有没有这条。清单里已没有 = 第二证据成立（按「已不在」走同一套
            # 连续两轮判定），减少长期挂在 unknown 的会话；清单里还有或问不到，
            # 照旧只记账不动手。
            second, how = _second_evidence(proto, sid, peer_map, running_map)
            if second is True:
                with _lock:
                    _evidence["present"] += 1
            elif second is None:
                with _lock:
                    _evidence["none"] += 1
            else:
                with _lock:
                    _evidence["absent"] += 1
                    # 2.1.58：空清单但服务在跑 → 单独记一档，事后能分清
                    # 「清单里还有别的会话、唯独没有这条」与「整张清单就是空的」
                    if how == "vacant":
                        _evidence["vacant"] += 1
                evidenced += 1
                reason = REASON_PEER_ABSENT
                alive = False
            if alive is None:
                unknown += 1
                reasons[reason or REASON_ERROR] += 1
                with _lock:
                    _reason_total[reason or REASON_ERROR] += 1
                continue
        checked += 1
        if alive is True:
            reason = REASON_ALIVE
        username = str(item.get("username") or "")
        with _lock:
            _checks += 1
            _reason_total[reason] += 1
            if reason in reasons:
                reasons[reason] += 1
            if alive is False:
                n = int(_strikes.get(sid, 0)) + 1
                _strikes[sid] = n
                if n < required:
                    continue
                _strikes.pop(sid, None)
            else:
                _strikes.pop(sid, None)
                continue
            _reaped += 1
            _reaped_by_reason[reason] += 1
            # 2.1.54：记进台账，重复回收（同一 sid 回收两次）单独计数，供对账页点名
            prev = _reaped_ledger.get(sid)
            if prev is not None:
                prev["count"] = int(prev.get("count") or 1) + 1
                prev["last"] = now
                _reap_dupes += 1
            else:
                if len(_reaped_ledger) >= _REAPED_LEDGER_MAX:
                    oldest = min(_reaped_ledger.items(),
                                 key=lambda kv: float(kv[1].get("last") or 0))
                    _reaped_ledger.pop(oldest[0], None)
                _reaped_ledger[sid] = {"sid": sid, "protocol": proto, "username": username,
                                       "reason": reason, "first": now, "last": now, "count": 1,
                                       # 2.1.60：记下是谁写的，读回来才分得清本进程与重启前
                                       "own": recailledger.boot_mark()}
        limits.unregister(sid)
        reaped.append({"sid": sid, "protocol": proto, "username": username,
                       "age": round(now - created, 1), "reason": reason,
                       "reason_text": REASON_LABELS.get(reason, reason)})
        log.warning("回收幽灵会话 sid=%s 协议=%s 账号=%s（连续 %d 轮判 %s）",
                    sid, proto, username, required, REASON_LABELS.get(reason, reason))
        _audit(sid, proto, username, reason, required)
    if reaped:
        # 2.1.60：只在真回收了会话之后写一次盘（一轮最多一次），且放在锁外做 IO。
        # 写不进去只记日志——台账丢了，回收照旧。
        with _lock:
            snapshot_items = dict(_reaped_ledger)
        recailledger.save(snapshot_items)
    return {"checked": checked, "skipped": skipped, "unknown": unknown,
            "evidenced": evidenced, "reaped": reaped, "reasons": reasons,
            "reasons_text": reason_text(reasons), "total": len(snap)}

