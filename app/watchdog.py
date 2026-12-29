"""外部看门狗（2.1.1「坏了自己起来」，2.1.14 加分级处置与归因台账）。

进程自己只能证明「我还活着」（心跳），证明不了「我死了」。真正能把它拉起来的
只能是另一个进程，所以这里给一个独立的、不需要管理台的小程序：

- 读 ``data/heartbeat.json``，超过阈值没有更新 → 认定卡死/已退出；
- **2.1.14：先归因，再动手**。同类故障不该用同一套动作：
  - ``process_missing``（心跳过期且进程已不在）→ 只启动，**不杀**（pid 可能已被复用，杀错进程比不杀更糟）；
  - ``port_silent``（进程在、Web/SFTP 端口都连不上）→ 卡死，强杀 + 启动；
  - ``hung``（进程在、端口在，但心跳不动）→ 业务线程卡死，强杀 + 启动；
  - ``host_fault``（盘余量低于下限这类整机问题）→ **不动手**，记账 + 告警，等人看
    （重启只会反复失败，还会把现场冲掉）；
  - ``unknown``（判断不出来）→ 按 2.1.1 的老行为强杀 + 启动，宁可多拉一次；
    **2.1.15 加频率护栏**：1 小时内未知原因已拉 ``UNKNOWN_RESTART_MAX`` 次还不起来，
    转停手 + P1 ``watchdog_restart_limit``，不再无限拉（无限拉会掩盖现场、变持续抖动）。
- 拉起方式两种：``service``（``sc start WeishiFTP``）与 ``portable``（直接跑 exe）；
- 指数退避 5→15→30→60→120→300 秒上限，避免「起不来就无限狂拉」把机器拖死；
- 每次动作连同**归因证据**（进程是否在、端口是否在听、盘余量、心跳年龄与最后时间）写进
  ``data/watchdog.json`` 的 ``ledger``（最近 20 条）与 ``data/watchdog.log``，总览页直接看；
- 停手类动作（host_fault / 未知故障撞上限）按 **episode 只发一条 P1**，恢复或换原因后再发
  （2.1.15 修：2.1.14 是每轮都发，整机故障期间约 5 分钟一条，P1 失去了分量）。

由 Windows 计划任务每 5 分钟跑一次 ``--once`` 最省事（见 tools/install_watchdog_task.py），
也可以 ``--loop`` 常驻。
"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler
from typing import Any, Callable

from . import heartbeat
from .config import APP_VERSION, DATA_DIR

log = logging.getLogger("watchdog")

SERVICE_NAME = "WeishiFTP"
BACKOFF = [5, 15, 30, 60, 120, 300]
LOG_NAME = "watchdog.log"
LEDGER_MAX = 20
# 2.1.29：同一条 hold 故障（同一 episode）首条 P1 之后，每 N 轮发一条汇总，避免「还在坏着」被忘掉
COALESCE_ROUNDS = 6
PROBE_TIMEOUT = 1.5
MIN_FREE_MB = 200          # 数据盘低于这个余量：按整机故障处理，不再盲目重启
UNKNOWN_RESTART_MAX = 3    # 2.1.15：未知原因 1 小时内最多自动拉起这么多次
UNKNOWN_WINDOW_SEC = 3600

CAUSE_PROCESS_MISSING = "process_missing"
CAUSE_PORT_SILENT = "port_silent"
CAUSE_HUNG = "hung"
CAUSE_HOST = "host_fault"
CAUSE_UNKNOWN = "unknown"

ACTION_NONE = "none"
ACTION_START = "start"
ACTION_RESTART = "restart"
ACTION_HOLD = "hold"


def _setup_log() -> None:
    if log.handlers:
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(DATA_DIR / LOG_NAME, maxBytes=1024 * 1024, backupCount=3,
                                  encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s",
                                           datefmt="%Y-%m-%d %H:%M:%S"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


# ------------------------------------------------------------------ 进程动作
def _decode(raw: bytes) -> str:
    """Windows 命令行输出编码不固定（中文系统 tasklist/sc 是 GBK），逐个试。"""
    for enc in ("utf-8", "gbk", "mbcs", "latin-1"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError) as exc:
            log.debug("watchdog._decode: %s 解不开（%s），换下一个编码试试",
                      enc, type(exc).__name__)
    return raw.decode("utf-8", errors="replace")


def _run(cmd: list[str], timeout: float = 30.0) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, str(exc)
    out = _decode((proc.stdout or b"") + (proc.stderr or b"")).strip()
    return int(proc.returncode or 0), out


def kill_pid(pid: int) -> tuple[bool, str]:
    """按 pid 强杀；进程已经不在了也算成功。"""
    if pid <= 0:
        return False, "没有 pid"
    code, out = _run(["taskkill", "/PID", str(pid), "/F"])
    text = ("已强杀 pid %d" % pid) if code == 0 else ("强杀 pid %d 返回 %s：%s" % (pid, code, out[:120]))
    return code == 0, text


def service_state(name: str = SERVICE_NAME) -> str:
    code, out = _run(["sc", "query", name])
    if code != 0:
        return "unknown"
    for line in out.splitlines():
        if "STATE" in line.upper():
            for word in ("RUNNING", "STOPPED", "START_PENDING", "STOP_PENDING",
                         "PAUSED", "STOP_PENDING"):
                if word in line.upper():
                    return word
    return "unknown"


def restart_service(name: str = SERVICE_NAME) -> tuple[bool, str]:
    code, out = _run(["sc", "start", name])
    if code == 0:
        return True, "已执行 sc start %s" % name
    # 1056 = 服务已在运行；这种情况下先停再起，否则「卡死但仍在跑」永远拉不起来
    if "1056" in out:
        _run(["sc", "stop", name])
        for _ in range(20):
            time.sleep(1.0)
            if service_state(name) in ("STOPPED", "unknown"):
                break
        code2, out2 = _run(["sc", "start", name])
        if code2 == 0:
            return True, "已重启服务 %s（先 stop 再 start）" % name
        return False, "重启服务失败：%s" % (out2[:160] or code2)
    return False, "启动服务失败：%s" % (out[:160] or code)


def start_portable(exe: str) -> tuple[bool, str]:
    if not exe or not os.path.exists(exe):
        return False, "找不到可执行文件：%s" % (exe or "(未指定)")
    env = dict(os.environ)
    # 2.1.1：让被拉起的进程知道自己是被看门狗拉起来的，总览页据此写启动原因
    env["SFTP_START_REASON"] = "看门狗拉起（心跳超时）"
    try:
        subprocess.Popen([exe], cwd=os.path.dirname(exe) or None, env=env,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        return False, "启动失败：%s" % exc
    return True, "已启动 %s" % os.path.basename(exe)


def default_restart(mode: str, service: str, exe: str, pid: int) -> tuple[bool, str]:
    notes = []
    if pid > 0:
        ok_kill, note_kill = kill_pid(pid)
        notes.append(note_kill)
        if ok_kill:
            time.sleep(2.0)
    if mode == "portable":
        ok, note = start_portable(exe)
    else:
        ok, note = restart_service(service)
    notes.append(note)
    return ok, "；".join(notes)


# ------------------------------------------------------------------ 归因（2.1.14）
def pid_alive(pid: int) -> bool:
    """进程还在不在。宁可返回 True 也不要在不确定时去杀进程。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        code, out = _run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"], timeout=15.0)
        if code != 0:
            return True                     # 查不出来就别当成「已死」
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _ports() -> list[int]:
    """要探测的端口：Web 与 SFTP。读不到设置时用默认值。"""
    values = []
    try:
        from . import database as db
        pairs = (("web_port", "8080"), ("sftp_port", "2222"))
        for key, default in pairs:
            try:
                values.append(int(db.get_setting(key, default) or default))
            except (TypeError, ValueError):
                values.append(int(default))
    except Exception:  # noqa: BLE001 - 库不可用不影响「端口在不在听」的判断
        log.debug("watchdog._ports: 读设置失败，用默认端口", exc_info=True)
        values = [8080, 2222]
    return [p for p in values if 0 < p < 65536]


def probe_port(port: int, host: str = "127.0.0.1", timeout: float = PROBE_TIMEOUT) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def free_mb() -> int | None:
    try:
        import shutil
        return int(shutil.disk_usage(str(DATA_DIR)).free / (1024 * 1024))
    except OSError:
        return None


def diagnose(state: dict[str, Any] | None = None, mode: str = "service",
             service: str = SERVICE_NAME) -> dict[str, Any]:
    """把「心跳不动了」拆成能动手的不同原因，并留下证据。判断本身不改任何东西。"""
    state = state or heartbeat.status()
    hb = state.get("heartbeat") or {}
    pid = int(hb.get("pid") or 0)
    alive = pid_alive(pid) if pid else False
    ports = _ports()
    opened = [p for p in ports if probe_port(p)]
    free = free_mb()
    service = service_state(service) if mode != "portable" else ""

    evidence = {
        "pid": pid,
        "pid_alive": alive,
        "ports": ports,
        "ports_open": opened,
        "free_mb": free,
        "service_state": service,
        # 2.1.15：重启前到底什么状态，事后要能还原（心跳最后时间与年龄）
        "hb_at": hb.get("at") or "",
        "hb_age_sec": state.get("age_sec"),
        "hb_state": state.get("state") or "",
    }
    if free is not None and free < MIN_FREE_MB:
        cause = CAUSE_HOST
        evidence["reason"] = "数据盘余量 %d MB，低于 %d MB 下限" % (free, MIN_FREE_MB)
    elif not pid:
        cause = CAUSE_UNKNOWN
        evidence["reason"] = "心跳里没有 pid"
    elif not alive:
        cause = CAUSE_PROCESS_MISSING
        evidence["reason"] = "进程 %d 已不在" % pid
    elif ports and not opened:
        cause = CAUSE_PORT_SILENT
        evidence["reason"] = "进程在，但端口 %s 都不通" % (",".join(str(p) for p in ports))
    elif ports:
        cause = CAUSE_HUNG
        evidence["reason"] = "进程在、端口 %s 在听，但心跳不动" % ",".join(str(p) for p in opened)
    else:
        cause = CAUSE_UNKNOWN
        evidence["reason"] = "没有可探测的端口"
    return {"cause": cause, "evidence": evidence}


def decide(cause: str) -> str:
    """原因 → 动作。分级处置的核心就这张小表。"""
    if cause == CAUSE_PROCESS_MISSING:
        return ACTION_START          # 进程都没了，别再杀一次（pid 可能已被复用）
    if cause in (CAUSE_PORT_SILENT, CAUSE_HUNG):
        return ACTION_RESTART
    if cause == CAUSE_HOST:
        return ACTION_HOLD           # 整机问题，重启只会反复失败并冲掉现场
    return ACTION_RESTART


def start_only(mode: str, service: str = SERVICE_NAME, exe: str = "") -> tuple[bool, str]:
    """只启动，不杀任何进程。"""
    if mode == "portable":
        return start_portable(exe)
    return restart_service(service)


def _unknown_recent(record: dict[str, Any]) -> list[float]:
    """最近 1 小时内「未知原因」触发的自动拉起时间戳（2.1.15 的频率护栏）。"""
    now = time.time()
    out = []
    for item in record.get("unknown_restart_ts") or []:
        try:
            stamp = float(item)
        except (TypeError, ValueError) as exc:
            log.debug("watchdog._unknown_recent: 跳过读不懂的时间戳 %r（%s）",
                      item, type(exc).__name__)
            continue
        if 0 <= now - stamp <= UNKNOWN_WINDOW_SEC:
            out.append(stamp)
    return out


def _hold(record: dict[str, Any], state: dict[str, Any], verdict: dict[str, Any], cause: str,
          detail: str, event: str, attempts: int) -> dict:
    """停手：记账 + 同一故障 episode 只发一次 P1（恢复或换原因后再发）。

    2.1.15 修：2.1.14 的 hold 分支每轮都发一次 P1，整机故障持续期间约 5 分钟一条，
    把「P1 稀缺」这件事冲掉了。现在按 episode 记账，同因同事件只发首条。
    """
    history = list(record.get("history") or [])
    history.append({"at": heartbeat.now_text(), "action": ACTION_HOLD, "ok": False,
                    "note": detail[:200], "state": state["state"], "age_sec": state["age_sec"],
                    "cause": cause, "attempt": attempts + 1})
    counts = dict(record.get("cause_counts") or {})
    counts[cause] = int(counts.get(cause) or 0) + 1

    key = "%s|%s" % (cause, event)
    episode = dict(record.get("hold_episode") or {})
    if episode.get("key") != key:
        episode = {"key": key, "cause": cause, "event": event,
                   "first_at": heartbeat.now_text(), "first_ts": time.time(), "alerts_sent": 0,
                   "rounds_since_alert": 0}
    first_alert = int(episode.get("alerts_sent") or 0) == 0
    # 2.1.24：先发再记账。以前是「先置位再发」，notify_event 返回 None、还可能被等级过滤、
    # 静默、同源合并或队列满吞掉，台账里那句「已告警」其实只是「尝试过」，于是首条被吞掉后
    # 这个 episode 再也不会补发。现在按返回的处置结果决定记什么、要不要下轮重试。
    # 2.1.29（Muse 复审）：首条立即通知之后不再一直沉默——每 COALESCE_ROUNDS 轮发一条汇总，
    # 既不让整机故障刷成每轮一条，也不让「还在坏着」这件事被彻底忘掉。
    status = "suppressed"
    if first_alert:
        status = _notify_hold(event, detail)
        if _counts_as_done(status):
            episode["alerts_sent"] = 1
            episode["rounds_since_alert"] = 0
        else:
            log.warning("本轮 P1 未送达（%s），保持未告警状态，下一轮重试", status)
    else:
        rounds = int(episode.get("rounds_since_alert") or 0) + 1
        if rounds >= COALESCE_ROUNDS:
            span_min = int(max(0, time.time() - float(episode.get("first_ts") or time.time())) / 60)
            summary = "%s（同一故障已持续约 %d 分钟，本轮为第 %d 次汇总）" % (
                detail[:160], span_min, int(episode.get("alerts_sent") or 0) + 1)
            status = _notify_hold(event, summary)
            if _counts_as_done(status):
                episode["alerts_sent"] = int(episode.get("alerts_sent") or 1) + 1
                episode["rounds_since_alert"] = 0
            else:
                # 没送达就保留轮次，下一轮接着试
                episode["rounds_since_alert"] = rounds
        else:
            episode["rounds_since_alert"] = rounds
            status = "coalesced"
    record.update({"attempts": attempts + 1, "last_action": ACTION_HOLD,
                   "last_action_at": heartbeat.now_text(), "last_action_ts": time.time(),
                   "next_delay_sec": BACKOFF[-1], "cause": cause, "cause_counts": counts,
                   "last_error": "", "history": history[-20:], "hold_episode": episode})
    record["ledger"] = (list(record.get("ledger") or []) + [{
        "at": heartbeat.now_text(), "cause": cause, "action": ACTION_HOLD, "ok": False,
        "note": detail[:160], "alert": status,
        "evidence": verdict.get("evidence") or {}}])[-LEDGER_MAX:]
    heartbeat.write_watchdog(record)
    log.error(detail)
    if not first_alert:
        log.info("同一故障 episode 已告警过，本轮不再重复发 P1（%s）", key)
    return {"action": ACTION_HOLD, "state": state["state"], "age_sec": state["age_sec"],
            "attempts": attempts + 1, "cause": cause, "note": detail,
            "alert": bool(first_alert and _counts_as_done(status)),
            "alert_state": status,
            "evidence": verdict.get("evidence") or {}, "next_delay_sec": BACKOFF[-1]}


def _notify_hold(event: str, detail: str) -> str:
    """发一条 P1，返回处置结果字符串（``queued`` / ``filtered`` / ``silenced`` / ``dropped`` ...）。"""
    try:
        from . import alerts
        result = alerts.notify_event(event, username="system", detail=detail[:200], success=False)
    except Exception:  # noqa: BLE001 - 告警失败不能影响主流程
        log.debug("watchdog._hold: 发告警失败", exc_info=True)
        return "error"
    # 兼容把 notify_event 换成假实现的调用方（返回 True/None 的老约定）
    if result is True or result is None:
        return "queued"
    return str(result)


def _counts_as_done(status: str) -> bool:
    """这次算「已处理过」就不再重试；只有真没送达的才算没处理。

    - ``queued``：进队了，后台线程负责发送与重试；
    - ``merged``：同源 5 分钟内已发过一条，本条并入计数（已覆盖）；
    - ``filtered`` / ``silenced``：作者配置有意拦下，不重试也不刷屏；
    - ``dropped`` / ``error`` / 其它：**没送达**，保持未告警，下一轮重试。
    """
    return status in ("queued", "merged", "filtered", "silenced")


# ------------------------------------------------------------------ 判定与记录
def _next_delay(attempts: int) -> int:
    idx = max(0, min(len(BACKOFF) - 1, attempts - 1))
    return BACKOFF[idx]


def run_once(stale_seconds: int | None = None,
             restart_fn: Callable[[str, str, str, int], tuple[bool, str]] | Callable[..., Any] | None = None,
             mode: str = "service", service: str = SERVICE_NAME, exe: str = "",
             probe: bool = True) -> dict:
    """跑一轮判定：心跳新鲜就什么都不做，过期就归因、按原因处置并记账。

    ``probe=False`` 时跳过端口/进程探测（测试与老调用方用），等价于 2.1.1 的
    「心跳过期就强杀 + 拉起」。``restart_fn`` 仍然是「动作执行器」，
    签名保持 ``(mode, service, exe, pid)``，只是 pid 在「只启动」场景下传 0。
    """
    _setup_log()
    limit = int(stale_seconds or heartbeat.stale_seconds_default())
    state = heartbeat.status(limit)
    prev = heartbeat.read_watchdog()
    attempts = int(prev.get("attempts") or 0)
    record: dict[str, Any] = dict(prev)
    record.update({"version": heartbeat.STATE_VERSION, "enabled": True,
                   "mode": mode, "service": service, "exe": exe,
                   "stale_sec": limit, "app_version": APP_VERSION})

    if state["state"] == "fresh":
        if attempts:
            log.info("心跳恢复新鲜（间隔 %s），退避计数归零", state["age_text"])
        record.update({"attempts": 0, "next_delay_sec": 0, "last_ok_at": heartbeat.now_text(),
                       "last_ok_ts": time.time(), "last_error": "", "cause": "",
                       "action_hint": "", "hold_episode": {},
                       "unknown_restart_ts": _unknown_recent(record)})
        record.setdefault("restarts", 0)
        heartbeat.write_watchdog(record)
        return {"action": ACTION_NONE, "state": "fresh", "age_sec": state["age_sec"],
                "attempts": 0, "cause": "", "evidence": {}}

    heartbeat_pid = int((state.get("heartbeat") or {}).get("pid") or 0)
    verdict = diagnose(state, mode=mode, service=service) if probe else {
        "cause": CAUSE_UNKNOWN,
        "evidence": {"reason": "未做探测（probe=False）", "pid": heartbeat_pid},
    }
    cause = str(verdict.get("cause") or CAUSE_UNKNOWN)
    planned = decide(cause)
    reason = str((verdict.get("evidence") or {}).get("reason") or cause)

    # 2.1.15：未知原因不能无限拉。1 小时内已经拉过 UNKNOWN_RESTART_MAX 次还起不来，
    # 说明不是「偶发一次」，再拉只会掩盖现场、把故障变成持续抖动 → 停手等人。
    recent_unknown = _unknown_recent(record)
    if cause == CAUSE_UNKNOWN and planned != ACTION_HOLD \
            and len(recent_unknown) >= UNKNOWN_RESTART_MAX:
        detail = ("看门狗暂停自动拉起：未知原因 1 小时内已自动拉起 %d 次仍起不来（%s），"
                  "请人工介入排查" % (len(recent_unknown), reason))
        return _hold(record, state, verdict, cause, detail, "watchdog_restart_limit", attempts)

    if planned == ACTION_HOLD:
        # 整机问题：不重启，只记账 + 告警，让人来处理，避免「起不来就狂拉」把现场冲掉
        detail = "看门狗暂停自动拉起：%s" % reason
        return _hold(record, state, verdict, cause, detail, "watchdog_host_fault", attempts)

    if restart_fn is not None:
        fn = restart_fn
    elif planned == ACTION_START:
        fn = lambda m, s, e, p: start_only(m, s, e)      # noqa: E731 - 就地绑定，只为保持老签名
    else:
        fn = lambda m, s, e, p: default_restart(m, s, e, p)  # noqa: E731

    attempts += 1
    action = ACTION_START if planned == ACTION_START else ACTION_RESTART
    pid_for_action = 0 if action == ACTION_START else heartbeat_pid
    try:
        ok, note = fn(mode, service, exe, pid_for_action)
    except Exception as exc:  # noqa: BLE001 - 看门狗自己不能因为拉不起来就退出
        ok, note = False, "%s: %s" % (type(exc).__name__, exc)
        log.exception("看门狗拉起动作异常")
    delay = _next_delay(attempts)
    history = list(record.get("history") or [])
    history.append({"at": heartbeat.now_text(), "action": action, "ok": bool(ok),
                    "note": note[:200], "state": state["state"],
                    "age_sec": state["age_sec"], "attempt": attempts, "cause": cause})
    counts = dict(record.get("cause_counts") or {})
    counts[cause] = int(counts.get(cause) or 0) + 1
    record.update({
        "attempts": attempts,
        "restarts": int(prev.get("restarts") or 0) + (1 if ok else 0),
        "last_action": action if ok else "%s_failed" % action,
        "last_action_at": heartbeat.now_text(),
        "last_action_ts": time.time(),
        "next_delay_sec": delay,
        "last_error": "" if ok else note[:200],
        "last_note": note[:200],
        "cause": cause,
        "cause_counts": counts,
        "history": history[-20:],
        "hold_episode": {},
    })
    if cause == CAUSE_UNKNOWN:
        # 记下这次「未知原因拉起」，供 1 小时频率护栏统计
        record["unknown_restart_ts"] = (recent_unknown + [time.time()])[-10:]
    record["ledger"] = (list(record.get("ledger") or []) + [{
        "at": heartbeat.now_text(), "cause": cause, "action": action, "ok": bool(ok),
        "note": note[:160],
        "evidence": verdict.get("evidence") or {}}])[-LEDGER_MAX:]
    heartbeat.write_watchdog(record)
    log.warning("心跳%s（%s），归因 %s，第 %d 次 %s：%s",
                "缺失" if state["state"] == "missing" else "过期", state.get("age_text"),
                cause, attempts, action, note[:200])
    return {"action": action if ok else "%s_failed" % action, "state": state["state"],
            "age_sec": state["age_sec"], "attempts": attempts, "note": note,
            "cause": cause, "evidence": verdict.get("evidence") or {},
            "next_delay_sec": delay}


def loop(interval: float = 30.0, stale_seconds: int | None = None, mode: str = "service",
         service: str = SERVICE_NAME, exe: str = "", probe: bool = True) -> None:
    """常驻模式：每 interval 秒跑一轮，直到 Ctrl+C。"""
    _setup_log()
    log.info("看门狗常驻启动：间隔 %s 秒，模式 %s，探测 %s", interval, mode, probe)
    try:
        while True:
            result = run_once(stale_seconds=stale_seconds, mode=mode, service=service, exe=exe,
                              probe=probe)
            if result["action"] != ACTION_NONE:
                time.sleep(min(30.0, max(1.0, float(result.get("next_delay_sec") or 5))))
            else:
                time.sleep(max(1.0, interval))
    except KeyboardInterrupt:
        log.info("看门狗退出")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="唯识科技SFTP 看门狗：心跳过期先归因（进程/端口/整机），再按原因处置")
    parser.add_argument("--once", action="store_true", help="只跑一轮（计划任务用）")
    parser.add_argument("--loop", action="store_true", help="常驻运行")
    parser.add_argument("--interval", type=float, default=30.0, help="常驻模式检查间隔（秒）")
    parser.add_argument("--stale-minutes", type=float, default=0, help="心跳过期阈值（分钟），0 表示读设置")
    parser.add_argument("--mode", choices=["service", "portable"], default="service")
    parser.add_argument("--service", default=SERVICE_NAME)
    parser.add_argument("--exe", default="")
    parser.add_argument("--no-probe", action="store_true",
                        help="跳过端口/进程探测，按老行为直接强杀重启（仅排障时用）")
    args = parser.parse_args(argv)
    stale = int(args.stale_minutes * 60) if args.stale_minutes > 0 else None
    probe = not args.no_probe
    if args.loop:
        loop(args.interval, stale, args.mode, args.service, args.exe, probe)
        return 0
    result = run_once(stale_seconds=stale, mode=args.mode, service=args.service, exe=args.exe,
                      probe=probe)
    print("心跳状态：%s，归因：%s，动作：%s" % (result["state"], result.get("cause") or "未探测",
                                              result["action"]))
    if result.get("note"):
        print("说明：%s" % result["note"])
    return 0 if result["action"] in (ACTION_NONE, ACTION_START, ACTION_RESTART) else 1


if __name__ == "__main__":
    sys.exit(main())
