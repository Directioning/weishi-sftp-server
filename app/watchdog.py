"""外部看门狗（2.1.1「坏了自己起来」）。

进程自己只能证明「我还活着」（心跳），证明不了「我死了」。真正能把它拉起来的
只能是另一个进程，所以这里给一个独立的、不需要管理台的小程序：

- 读 ``data/heartbeat.json``，超过阈值没有更新 → 认定卡死/已退出 → 拉起；
- 拉起方式两种：``service``（``sc start WeishiFTP``）与 ``portable``（直接跑 exe）；
- 卡死时先按心跳里的 pid 强杀（端口还占着的话 sc start 起不来），再启动；
- 指数退避 5→15→30→60→120→300 秒上限，避免「起不来就无限狂拉」把机器拖死；
- 每次动作写进 ``data/watchdog.json``（次数、上次动作、下次间隔、最近错误）和
  ``data/watchdog.log``，总览页直接看。

由 Windows 计划任务每 5 分钟跑一次 ``--once`` 最省事（见 tools/install_watchdog_task.py），
也可以 ``--loop`` 常驻。
"""
from __future__ import annotations

import argparse
import logging
import os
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
def _run(cmd: list[str], timeout: float = 30.0) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, str(exc)
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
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


# ------------------------------------------------------------------ 判定与记录
def _next_delay(attempts: int) -> int:
    idx = max(0, min(len(BACKOFF) - 1, attempts - 1))
    return BACKOFF[idx]


def run_once(stale_seconds: int | None = None,
             restart_fn: Callable[[str, str, str, int], tuple[bool, str]] | Callable[..., Any] | None = None,
             mode: str = "service", service: str = SERVICE_NAME, exe: str = "") -> dict:
    """跑一轮判定：心跳新鲜就什么都不做，过期就拉一次并记账。"""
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
                       "last_ok_ts": time.time(), "last_error": ""})
        record.setdefault("restarts", 0)
        heartbeat.write_watchdog(record)
        return {"action": "none", "state": "fresh", "age_sec": state["age_sec"],
                "attempts": 0}

    attempts += 1
    heartbeat_pid = int((state.get("heartbeat") or {}).get("pid") or 0)
    fn = restart_fn or default_restart
    try:
        ok, note = fn(mode, service, exe, heartbeat_pid)
    except Exception as exc:  # noqa: BLE001 - 看门狗自己不能因为拉不起来就退出
        ok, note = False, "%s: %s" % (type(exc).__name__, exc)
        log.exception("看门狗拉起动作异常")
    delay = _next_delay(attempts)
    history = list(record.get("history") or [])
    history.append({"at": heartbeat.now_text(), "action": "restart", "ok": bool(ok),
                    "note": note[:200], "state": state["state"],
                    "age_sec": state["age_sec"], "attempt": attempts})
    record.update({
        "attempts": attempts,
        "restarts": int(prev.get("restarts") or 0) + (1 if ok else 0),
        "last_action": "restart" if ok else "restart_failed",
        "last_action_at": heartbeat.now_text(),
        "last_action_ts": time.time(),
        "next_delay_sec": delay,
        "last_error": "" if ok else note[:200],
        "last_note": note[:200],
        "history": history[-20:],
    })
    heartbeat.write_watchdog(record)
    log.warning("心跳%s（%s），第 %d 次拉起：%s", "缺失" if state["state"] == "missing"
                else "过期", state.get("age_text"), attempts, note[:200])
    return {"action": "restart" if ok else "restart_failed", "state": state["state"],
            "age_sec": state["age_sec"], "attempts": attempts, "note": note,
            "next_delay_sec": delay}


def loop(interval: float = 30.0, stale_seconds: int | None = None, mode: str = "service",
         service: str = SERVICE_NAME, exe: str = "") -> None:
    """常驻模式：每 interval 秒跑一轮，直到 Ctrl+C。"""
    _setup_log()
    log.info("看门狗常驻启动：间隔 %s 秒，模式 %s", interval, mode)
    try:
        while True:
            result = run_once(stale_seconds=stale_seconds, mode=mode, service=service, exe=exe)
            if result["action"] != "none":
                time.sleep(min(30.0, max(1.0, float(result.get("next_delay_sec") or 5))))
            else:
                time.sleep(max(1.0, interval))
    except KeyboardInterrupt:
        log.info("看门狗退出")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="唯识科技SFTP 看门狗：心跳过期就把服务拉起来")
    parser.add_argument("--once", action="store_true", help="只跑一轮（计划任务用）")
    parser.add_argument("--loop", action="store_true", help="常驻运行")
    parser.add_argument("--interval", type=float, default=30.0, help="常驻模式检查间隔（秒）")
    parser.add_argument("--stale-minutes", type=float, default=0, help="心跳过期阈值（分钟），0 表示读设置")
    parser.add_argument("--mode", choices=["service", "portable"], default="service")
    parser.add_argument("--service", default=SERVICE_NAME)
    parser.add_argument("--exe", default="")
    args = parser.parse_args(argv)
    stale = int(args.stale_minutes * 60) if args.stale_minutes > 0 else None
    if args.loop:
        loop(args.interval, stale, args.mode, args.service, args.exe)
        return 0
    result = run_once(stale_seconds=stale, mode=args.mode, service=args.service, exe=args.exe)
    print("心跳状态：%s，动作：%s" % (result["state"], result["action"]))
    if result.get("note"):
        print("说明：%s" % result["note"])
    return 0 if result["action"] in ("none", "restart") else 1


if __name__ == "__main__":
    sys.exit(main())
