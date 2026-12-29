# -*- coding: utf-8 -*-
"""2.1.29 回归：静默结束后补发 + 看门狗台账 coalesce。

两处都是 Muse 复审里点出的「告警会被悄悄吃掉」的延伸：

1. **静默期内被压下的告警压完就没了**：`notify_event` 在静默窗口里返回 `silenced`，
   看门狗那边把 `silenced` 当成「作者配置有意拦下、算已处理」，于是这一轮 P1 被吃掉；
   静默结束后同一故障即使还在 hold，也只会因为 episode 已记账而不再发 —— 等于整机故障
   在维护窗口里发生，事后无人知道。本版把被压下的条目记进 `_pending_resend`（同 key 合并
   计数、上限 50 条、超限丢最老的），静默结束后第一次有告警进出时补发一次，明细里写清
   静默期内累计几条。
2. **同一条 hold 故障首条之后就一直沉默**：2.1.15 为了不刷屏改成同 episode 只发首条，
   但整机故障持续几小时时，「还在坏着」这件事就彻底没人提。本版加 coalesce：
   首条立即通知，之后每 `COALESCE_ROUNDS`（6）轮发一条汇总，汇总里带持续时长与第几次汇总。

反例口径（都写成本用例）：
- 静默没解除时 flush 不动；解除后只补一次，同 key 不重复补；
- 队列满时补发放回待发表，不静默丢失；
- 首条 hold 没送达（dropped）时不推进轮次，下一轮继续按首条重试；
- 不同 cause 视为新 episode，首条立刻发。
"""
from __future__ import annotations

import os
import queue
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DATA = tempfile.mkdtemp(prefix="sfpt2130-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import alerts  # noqa: E402
from app import heartbeat, watchdog  # noqa: E402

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


def _drain():
    try:
        while True:
            alerts._queue.get_nowait()
    except queue.Empty:
        pass


# ------------------------------------------------------- 1) 静默期补发（alerts）


def case_silenced_remembered():
    print("\n[1] 静默期内压下的告警记进待补发表")
    alerts.reset_for_tests()
    orig_thread = alerts._ensure_thread
    alerts._ensure_thread = lambda: None
    try:
        alerts.silence(minutes=30, reason="维护窗口")
        r1 = alerts.notify_event("service_down", username="watchdog", ip="10.0.0.5",
                                 detail="看门狗重启")
        ok("静默期返回 silenced", r1 == "silenced", r1)
        ok("待补发表记 1 条", alerts.pending_resend_count() == 1,
           alerts.pending_resend_count())
        r2 = alerts.notify_event("service_down", username="watchdog", ip="10.0.0.5",
                                 detail="看门狗重启")
        ok("同 key 再压一次仍是 silenced", r2 == "silenced", r2)
        ok("同 key 合并计数，不堆成 2 条", alerts.pending_resend_count() == 1,
           alerts.pending_resend_count())
        item = list(alerts._pending_resend.values())[0]
        ok("同 key 累计 2 条", int(item.get("count") or 0) == 2, item.get("count"))
        ok("health 能看到待补发条数", alerts.health().get("pending_resend") == 1,
           alerts.health().get("pending_resend"))
        ok("静默未解除时 flush 不动", alerts.flush_pending() == [],
           alerts.pending_resend_count())
    finally:
        alerts._ensure_thread = orig_thread
        alerts.silence(minutes=0)
        _drain()
        alerts.reset_for_tests()


def case_flush_after_silence():
    print("\n[2] 静默解除后补发一次，累计条数写进明细")
    alerts.reset_for_tests()
    orig_thread = alerts._ensure_thread
    alerts._ensure_thread = lambda: None
    try:
        alerts.silence(minutes=30, reason="维护窗口")
        alerts.notify_event("service_down", username="watchdog", ip="10.0.0.6", detail="重启")
        alerts.notify_event("disk_low", username="watchdog", ip="", detail="D 盘满")
        alerts.notify_event("service_down", username="watchdog", ip="10.0.0.6", detail="重启")
        ok("两个 key 各记 1 条", alerts.pending_resend_count() == 2,
           alerts.pending_resend_count())

        alerts.silence(minutes=0)          # 解除静默
        flushed = alerts.flush_pending()
        ok("解除后补发 2 条", len(flushed) == 2, flushed)
        ok("补发后待发表清空", alerts.pending_resend_count() == 0,
           alerts.pending_resend_count())
        ok("补发计入 resent", alerts.health().get("resent") == 2,
           alerts.health().get("resent"))
        detail = ""
        while True:
            try:
                item = alerts._queue.get_nowait()
            except queue.Empty:
                break
            if item.get("event") == "service_down":
                detail = item.get("detail") or ""
        ok("明细里写清静默期内累计 2 条", "静默期内累计 2 条" in detail, detail)

        ok("补发只补一次，再 flush 为空", alerts.flush_pending() == [])
    finally:
        alerts._ensure_thread = orig_thread
        alerts.silence(minutes=0)
        _drain()
        alerts.reset_for_tests()


def case_next_notify_flushes():
    print("\n[3] 静默结束后第一次有告警进出，自动补发")
    alerts.reset_for_tests()
    orig_thread = alerts._ensure_thread
    alerts._ensure_thread = lambda: None
    try:
        alerts.silence(minutes=30, reason="维护窗口")
        alerts.notify_event("service_down", username="watchdog", ip="10.0.0.8", detail="重启")
        ok("静默期记下 1 条", alerts.pending_resend_count() == 1)
        alerts.silence(minutes=0)
        r = alerts.notify_event("account_expiring", username="admin", ip="", detail="证书 10 天")
        ok("新一轮告警正常入队", r == "queued", r)
        ok("待补发表已被自动清空", alerts.pending_resend_count() == 0,
           alerts.pending_resend_count())
        ok("补发计数 +1", alerts.health().get("resent") == 1, alerts.health().get("resent"))
    finally:
        alerts._ensure_thread = orig_thread
        alerts.silence(minutes=0)
        _drain()
        alerts.reset_for_tests()


def case_flush_queue_full_keeps():
    print("\n[4] 补发时队列满：原样放回待发表，不静默丢失")

    def _raise_full(_item):
        raise queue.Full

    alerts.reset_for_tests()
    orig_thread = alerts._ensure_thread
    alerts._ensure_thread = lambda: None
    orig_put = alerts._queue.put_nowait
    try:
        alerts.silence(minutes=30, reason="维护窗口")
        alerts.notify_event("service_down", username="watchdog", ip="10.0.0.9", detail="重启")
        alerts.silence(minutes=0)
        alerts._queue.put_nowait = _raise_full
        ok("队列满时补发返回空", alerts.flush_pending() == [])
        ok("待发表仍有 1 条，没丢", alerts.pending_resend_count() == 1,
           alerts.pending_resend_count())
        alerts._queue.put_nowait = orig_put
        ok("队列恢复后补发成功", alerts.flush_pending() == ["service_down:10.0.0.9:重启"])
    finally:
        alerts._queue.put_nowait = orig_put
        alerts._ensure_thread = orig_thread
        alerts.silence(minutes=0)
        _drain()
        alerts.reset_for_tests()


def case_pending_not_recorded_when_bypass():
    print("\n[5] P1 绕过静默时不记待补发（本来就已经发出去了）")
    alerts.reset_for_tests()
    orig_thread = alerts._ensure_thread
    alerts._ensure_thread = lambda: None
    orig_bypass = alerts.p1_bypass_silence
    try:
        db.set_settings({"alert_p1_bypass_silence": "1"})
        alerts.silence(minutes=30, reason="维护窗口")
        r = alerts.notify_event("service_down", username="watchdog", ip="10.0.0.4", detail="重启")
        ok("P1 绕过静默直接 queued", r == "queued", r)
        ok("没有多余待补发条目", alerts.pending_resend_count() == 0,
           alerts.pending_resend_count())
    finally:
        alerts.p1_bypass_silence = orig_bypass
        db.set_settings({"alert_p1_bypass_silence": "0"})
        alerts._ensure_thread = orig_thread
        alerts.silence(minutes=0)
        _drain()
        alerts.reset_for_tests()


# ------------------------------------------------------- 2) watchdog coalesce


def _hold_rounds(n, cause="watchdog_host_fault", event="service_down",
                 status="queued", record=None):
    """连续跑 n 轮 _hold，返回 (record, 每轮返回的 alert_state 列表, 发出去的明细列表)。"""
    sent = []
    orig_notify = watchdog._notify_hold
    orig_write = heartbeat.write_watchdog

    def _fake_notify(ev, detail):
        sent.append((ev, detail))
        return status

    watchdog._notify_hold = _fake_notify
    heartbeat.write_watchdog = lambda _rec: None
    try:
        rec = record if record is not None else {}
        states = []
        state = {"state": "stopped", "age_sec": 90}
        verdict = {"evidence": {"pid": 0}}
        for _ in range(n):
            res = watchdog._hold(rec, state, verdict, cause, "进程连续无响应", event,
                                 int(rec.get("attempts") or 0))
            states.append(res.get("alert_state"))
        return rec, states, sent
    finally:
        watchdog._notify_hold = orig_notify
        heartbeat.write_watchdog = orig_write


def case_coalesce_rounds():
    print("\n[6] 同一 episode：首条立即发，之后每 6 轮一条汇总")
    rec, states, sent = _hold_rounds(1)
    ok("第 1 轮就发首条", len(sent) == 1, sent)
    ok("第 1 轮 alert_state=queued", states[0] == "queued", states)
    all_sent = list(sent)
    rec, states, sent = _hold_rounds(watchdog.COALESCE_ROUNDS - 1, record=rec)
    all_sent.extend(sent)
    ok("第 2~5 轮不发，标 coalesced", states == ["coalesced"] * (watchdog.COALESCE_ROUNDS - 1),
       states)
    ok("累计只发首条 1 次", len(all_sent) == 1, all_sent)
    rec, states, sent = _hold_rounds(1, record=rec)
    ok("第 6 轮发一条汇总", len(sent) == 1, sent)
    ok("汇总明细带持续时长和次数", "同一故障已持续" in sent[0][1] and "第 2 次汇总" in sent[0][1],
       sent[0][1])
    ok("汇总送达后轮次清零", int(rec["hold_episode"].get("rounds_since_alert") or 0) == 0,
       rec["hold_episode"].get("rounds_since_alert"))
    ok("alerts_sent 累到 2", int(rec["hold_episode"].get("alerts_sent") or 0) == 2,
       rec["hold_episode"].get("alerts_sent"))


def case_first_alert_dropped():
    print("\n[7] 首条没送达（dropped）：不推进轮次，下一轮按首条重试")
    rec, states, sent = _hold_rounds(1, status="dropped")
    ok("首轮 dropped 不记 alerts_sent", int(rec["hold_episode"].get("alerts_sent") or 0) == 0,
       rec["hold_episode"].get("alerts_sent"))
    ok("首轮不推进轮次", int(rec["hold_episode"].get("rounds_since_alert") or 0) == 0,
       rec["hold_episode"])
    rec, states, sent = _hold_rounds(1, status="queued", record=rec)
    ok("下一轮按首条重发", len(sent) == 1, sent)
    ok("送达后记 1 次", int(rec["hold_episode"].get("alerts_sent") or 0) == 1,
       rec["hold_episode"].get("alerts_sent"))


def case_coalesce_not_delivered():
    print("\n[8] 汇总没送达（dropped）：轮次保留，下一轮继续试")
    rec, _, sent = _hold_rounds(1)
    _hold_rounds(watchdog.COALESCE_ROUNDS - 1, record=rec)
    rec, states, sent = _hold_rounds(1, status="dropped", record=rec)
    ok("汇总被队列满吞掉也保持轮次", int(rec["hold_episode"].get("rounds_since_alert") or 0) ==
       watchdog.COALESCE_ROUNDS, rec["hold_episode"].get("rounds_since_alert"))
    ok("alerts_sent 仍是 1", int(rec["hold_episode"].get("alerts_sent") or 0) == 1,
       rec["hold_episode"].get("alerts_sent"))
    rec, states, sent = _hold_rounds(1, status="queued", record=rec)
    ok("下一轮补上汇总", len(sent) == 1, sent)


def case_summary_reads_silenced_as_delivered():
    print("\n[8b] 汇总撞上静默：记进待补发表，静默结束后补回（不再算没送达）")
    rec, _, sent = _hold_rounds(1)
    _hold_rounds(watchdog.COALESCE_ROUNDS - 1, record=rec)
    rec, states, sent = _hold_rounds(1, status="silenced", record=rec)
    ok("静默拦下的汇总算已处理（等补发）", int(rec["hold_episode"].get("alerts_sent") or 0) == 2,
       rec["hold_episode"].get("alerts_sent"))
    ok("轮次已清零", int(rec["hold_episode"].get("rounds_since_alert") or 0) == 0,
       rec["hold_episode"].get("rounds_since_alert"))


def case_cause_change_new_episode():
    print("\n[9] 换原因算新 episode：首条立刻发")
    rec, states, sent = _hold_rounds(1, cause="watchdog_host_fault")
    _hold_rounds(3, cause="watchdog_host_fault", record=rec)
    ok("同因只有首条 1 次", len(sent) == 1, sent)
    rec2, states2, sent2 = _hold_rounds(1, cause="watchdog_restart_limit",
                                        event="watchdog_restart_limit", record=rec)
    ok("换因立即发首条", len(sent2) == 1, sent2)
    ok("episode 记的是新 key", "watchdog_restart_limit" in
       (rec2["hold_episode"].get("key") or ""), rec2["hold_episode"].get("key"))


def main():
    case_silenced_remembered()
    case_flush_after_silence()
    case_next_notify_flushes()
    case_flush_queue_full_keeps()
    case_pending_not_recorded_when_bypass()
    case_coalesce_rounds()
    case_first_alert_dropped()
    case_coalesce_not_delivered()
    case_summary_reads_silenced_as_delivered()
    case_cause_change_new_episode()
    print("\n合计 %d 项，失败 %d 项" % (PASS + FAIL, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
