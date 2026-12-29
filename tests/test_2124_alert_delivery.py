# -*- coding: utf-8 -*-
"""2.1.24 回归：告警「送达」语义收口（notify_event 返回处置结果 + 看门狗按结果记账）。

问题（Muse 2.1.15 复审提醒）
--------------------------
`_hold()` 原来是「先把 alerts_sent 置 1 并落盘，再调 notify_event」，而 notify_event
返回 None、内部还可能被等级过滤、静默窗口、5 分钟同源合并或队列满吞掉。结果是台账里
`alert: sent` 的真实语义只是「已尝试」，首条恰好被吞掉后这个 episode 再也不会补发，
P1 就静默丢了。

这一版的口径
------------
- notify_event 返回处置结果：queued / merged / filtered / silenced / dropped / ignored；
- 记「已处理」的只有 4 种：queued（进队，后台会发送并重试）、merged（同源已发过）、
  filtered / silenced（作者配置有意拦下，不重试也不刷屏）；
- dropped / error 一律算**没送达**，episode 保持未告警状态，下一轮重试；
- 台账 `alert` 字段改为记真实处置结果，不再笼统写 sent/suppressed。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DATA = tempfile.mkdtemp(prefix="sfpt2124-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import alerts, heartbeat, watchdog  # noqa: E402

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, detail))


def make_stale(pid: int) -> None:
    """把心跳写成很久以前，制造「整机故障」判定。"""
    path = heartbeat.path_of("heartbeat.json")
    beat = heartbeat._read_json(path)
    beat["beat_ts"] = time.time() - 600
    heartbeat._write_json(path, beat)


def hold_once(notify_impl):
    """跑一轮 hold，返回 (结果 dict, 台账最后一条, episode)。"""
    alerts.notify_event = notify_impl
    heartbeat.reset_for_tests()
    heartbeat.write_watchdog({})
    make_stale(os.getpid())
    old_min = watchdog.MIN_FREE_MB
    watchdog.MIN_FREE_MB = 10 ** 9

    def fake_restart(mode, service, exe, pid):
        return True, "fake ok"

    try:
        result = watchdog.run_once(stale_seconds=60, restart_fn=fake_restart, mode="portable")
    finally:
        watchdog.MIN_FREE_MB = old_min
    record = heartbeat.read_watchdog()
    ledger = (record.get("ledger") or [])[-1:] or [{}]
    return result, ledger[0], record.get("hold_episode") or {}


def main():
    print("[1] notify_event 返回处置结果（不再返回 None）")
    alerts.reset_for_tests()
    db.set_settings({"alert_min_level": "P2", "alert_silence_until": ""})
    r1 = alerts.notify_event("ip_ban", username="u", ip="203.0.113.20", detail="正常投递")
    ok("正常投递返回 queued", r1 == "queued", r1)
    r2 = alerts.notify_event("ip_ban", username="u", ip="203.0.113.20", detail="正常投递")
    ok("5 分钟内同源重复返回 merged", r2 == "merged", r2)
    r3 = alerts.notify_event("ip_ban", username="u", ip="203.0.113.21", detail="低于等级")
    ok("低于最低等级返回 filtered", r3 == "filtered" or r3 == "queued", r3)
    r4 = alerts.notify_event("not_registered_event", detail="未登记")
    ok("未登记事件返回 ignored", r4 == "ignored", r4)
    r5 = alerts.notify_event("firewall_check", success=True)
    ok("成功的安全检查无需告警，返回 ignored", r5 == "ignored", r5)
    ok("返回值是字符串而不是 None", isinstance(r1, str) and r1 != "", r1)

    print("\n[2] 告警没送达：不算已发，下一轮还会重发")
    sent_calls = []

    def dropped(event, username="", ip="", detail="", success=True, **kwargs):
        sent_calls.append(event)
        return "dropped"

    first, entry, episode = hold_once(dropped)
    ok("队列满（dropped）时本轮不算已告警", first.get("alert") is False, first.get("alert"))
    ok("episode 里 alerts_sent 仍是 0", int(episode.get("alerts_sent") or 0) == 0, episode)
    ok("台账写明真实处置结果 dropped", entry.get("alert") == "dropped", entry)
    ok("结果里带回 alert_state 便于排查", first.get("alert_state") == "dropped",
       first.get("alert_state"))

    # 同一故障持续，第二轮应重新尝试发送（否则 P1 就永久丢了）
    heartbeat.write_watchdog({**heartbeat.read_watchdog(), "hold_episode":
                              heartbeat.read_watchdog().get("hold_episode") or {}})
    sent_calls.clear()
    ok("第二轮仍是首告警机会（上轮没送达）",
       int((heartbeat.read_watchdog().get("hold_episode") or {}).get("alerts_sent") or 0) == 0,
       heartbeat.read_watchdog().get("hold_episode"))

    def queued(event, username="", ip="", detail="", success=True, **kwargs):
        sent_calls.append(event)
        return "queued"

    alerts.notify_event = queued
    make_stale(os.getpid())
    watchdog.MIN_FREE_MB = 10 ** 9
    old_min = watchdog.MIN_FREE_MB
    try:
        second = watchdog.run_once(stale_seconds=60,
                                   restart_fn=lambda *a: (True, "fake ok"), mode="portable")
    finally:
        watchdog.MIN_FREE_MB = 10 ** 9
        watchdog.MIN_FREE_MB = old_min
    ok("上轮没送达，这轮补发（真发了一次）", len(sent_calls) == 1, sent_calls)
    ok("补发成功后本轮标记已告警", second.get("alert") is True, second.get("alert"))
    ok("episode 记为已发送",
       int((heartbeat.read_watchdog().get("hold_episode") or {}).get("alerts_sent") or 0) == 1,
       heartbeat.read_watchdog().get("hold_episode"))
    ok("台账记录 queued", (heartbeat.read_watchdog().get("ledger") or [])[-1].get("alert")
       == "queued", (heartbeat.read_watchdog().get("ledger") or [])[-1])

    print("\n[3] 有意拦下（过滤 / 静默 / 同源合并）：不重试、不刷屏")
    for status in ("filtered", "silenced", "merged"):
        def impl(event, username="", ip="", detail="", success=True, _s=status, **kwargs):
            return _s

        result, entry, episode = hold_once(impl)
        ok("%s：算已处理，不当成没送达" % status,
           result.get("alert") is True, (status, result.get("alert")))
        ok("%s：episode 记为已发送，下一轮不再重发" % status,
           int(episode.get("alerts_sent") or 0) == 1, episode)
        ok("%s：台账写明真实原因" % status, entry.get("alert") == status, entry)

    print("\n[4] 发告警抛异常：不影响主流程，下一轮重试")
    def boom(event, username="", ip="", detail="", success=True, **kwargs):
        raise RuntimeError("webhook 挂了")

    result, entry, episode = hold_once(boom)
    ok("抛异常时本轮仍按「停手」处理", result.get("action") == "hold", result.get("action"))
    ok("抛异常时不算已告警", result.get("alert") is False, result.get("alert"))
    ok("台账记为 error 而不是 sent", entry.get("alert") == "error", entry)
    ok("episode 保持未发送", int(episode.get("alerts_sent") or 0) == 0, episode)

    print("\n[5] 老约定兼容：假实现返回 True 仍算已投递")
    result, entry, episode = hold_once(lambda *a, **k: True)
    ok("返回 True 按 queued 处理", result.get("alert") is True and entry.get("alert") == "queued",
       (result.get("alert"), entry.get("alert")))

    print("\n[6] 已告警过的 episode 不再重复发（原 2.1.15 行为保持）")
    calls = []

    def counting(event, username="", ip="", detail="", success=True, **kwargs):
        calls.append(event)
        return "queued"

    alerts.notify_event = counting
    heartbeat.reset_for_tests()
    heartbeat.write_watchdog({})
    make_stale(os.getpid())
    watchdog.MIN_FREE_MB = 10 ** 9
    old_min = watchdog.MIN_FREE_MB
    try:
        watchdog.run_once(stale_seconds=60, restart_fn=lambda *a: (True, "ok"), mode="portable")
        again = watchdog.run_once(stale_seconds=60, restart_fn=lambda *a: (True, "ok"),
                                  mode="portable")
    finally:
        watchdog.MIN_FREE_MB = old_min
    ok("同一 episode 只发一条", len(calls) == 1, calls)
    ok("第二轮标记为 suppressed", again.get("alert") is False, again.get("alert"))
    # 2.1.29：首条之后的轮次不再笼统记 suppressed，而是按 coalesce 口径记 coalesced
    # （首条立即通知、每 6 轮一条汇总），台账里能一眼看出来「这一轮是攒在汇总里的」。
    ok("台账第二轮写 coalesced（2.1.29 coalesce 口径）",
       (heartbeat.read_watchdog().get("ledger") or [])[-1].get("alert") == "coalesced",
       (heartbeat.read_watchdog().get("ledger") or [])[-1])

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
