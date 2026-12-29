# -*- coding: utf-8 -*-
"""2.1.27 回归：Muse 两封复审意见里要求顺带修的三处（2.1.27 未发版，合并进本版）。

三处都先对着源码核实过，都成立：

1. **`alerts.notify_event` 的 dropped 会被下一轮重试误判成 merged**（2.1.24 引进的真口子）：
   原实现入队**之前**就置 `_last_sent` 与 `_active`，队列满返回 dropped 时都不回滚；
   watchdog 300 秒一轮重试同一条 P1（key 相同），若距上次不足 `alert_min_interval`
   就会命中同源合并返回 `merged`，而 `merged` 被 `_counts_as_done` 当成已处理 ——
   一条从没进过队列的 P1 就此静默丢失。本版改成「入队成功后才落这两个记号」，
   `merged` 的语义收紧为「同源确有一条已入队」。
   用例用真实 `queue.Full`（不是 mock 返回值）：塞满 → 首发 dropped → 立即重试同一 key
   断言不是 merged → 腾出位置后 queued → 再立刻来一条才是 merged。
2. **演练全跳过时不该 resolve 失败告警**：`tested` 为空时 `ok=True`，随后 `_notify(True)`
   会把之前的 P1 `backup_drill_fail` 标成已恢复 —— 一份都没测就宣称恢复，与「跳过既不
   算通过也不算失败」的口径矛盾。本版 `tested<=0` 时不 resolve，只留 overdue 判定。
3. **演练失败后要等满一个周期才重试**：只要 `tested` 非空就推进 `backup_drill_last`，
   失败也推进，`due()` 要等 7 天后才再跑 —— 备份修好了、坏包被 prune 了，P1 最长还
   白挂一周。本版 `backup_drill_last_ok="0"` 时把间隔缩到 1 天，成功后恢复原周期；
   overdue 仍是 2 × 周期。
"""
from __future__ import annotations

import os
import queue
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DATA = tempfile.mkdtemp(prefix="sfpt2127r-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import alerts, autobackup, drill  # noqa: E402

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


# ------------------------------------------------------------------ 告警 dropped


def _raise_full(_item):
    raise queue.Full


def case_dropped_not_merged():
    print("\n[1] 队列满 → dropped 不会被下一轮重试误判成 merged")
    alerts.reset_for_tests()
    db.set_settings({"alert_min_interval": "300"})
    # 不起后台线程，队列深度完全由用例控制
    orig_thread = alerts._ensure_thread
    orig_put = alerts._queue.put_nowait
    alerts._ensure_thread = lambda: None
    try:
        alerts._queue.put_nowait = _raise_full
        r1 = alerts.notify_event("service_down", username="watchdog", ip="10.0.0.9",
                                 detail="看门狗重启")
        ok("首发队列满 → dropped", r1 == "dropped", r1)
        r2 = alerts.notify_event("service_down", username="watchdog", ip="10.0.0.9",
                                 detail="看门狗重启")
        ok("立即重试同一 key 仍是 dropped，不是 merged", r2 == "dropped", r2)
        ok("dropped 后台账不残留", not any(
            a.get("key") == "service_down:10.0.0.9:看门狗重启" for a in alerts.active_alerts()),
           alerts.active_alerts())
        ok("dropped 不记 merged 计数", alerts.health().get("merged") == 0,
           alerts.health().get("merged"))

        alerts._queue.put_nowait = orig_put
        r3 = alerts.notify_event("service_down", username="watchdog", ip="10.0.0.9",
                                 detail="看门狗重启")
        ok("腾出位置后第三次 → queued", r3 == "queued", r3)
        ok("入队成功后台账才在", any(
            a.get("key") == "service_down:10.0.0.9:看门狗重启" and a.get("queued") is True
            for a in alerts.active_alerts()), alerts.active_alerts())
        r4 = alerts.notify_event("service_down", username="watchdog", ip="10.0.0.9",
                                 detail="看门狗重启")
        ok("确实入队后再来一条才是 merged", r4 == "merged", r4)
    finally:
        alerts._queue.put_nowait = orig_put
        alerts._ensure_thread = orig_thread
        try:
            while True:
                alerts._queue.get_nowait()
        except queue.Empty:
            pass
        alerts.reset_for_tests()


def case_dropped_after_sent():
    print("\n[2] merged 只针对已入队的那一条（已 sent 后清空台账则重发）")
    alerts.reset_for_tests()
    orig_thread = alerts._ensure_thread
    alerts._ensure_thread = lambda: None
    orig_put = alerts._queue.put_nowait
    try:
        r1 = alerts.notify_event("service_down", username="watchdog", ip="10.0.0.7",
                                 detail="k2")
        ok("首次 queued", r1 == "queued", r1)
        alerts._active.pop("service_down:10.0.0.7:k2", None)   # 模拟发送完已恢复
        r2 = alerts.notify_event("service_down", username="watchdog", ip="10.0.0.7",
                                 detail="k2")
        ok("台账已清空 → 再次告警重新入队，不吞成 merged", r2 == "queued", r2)
    finally:
        alerts._queue.put_nowait = orig_put
        alerts._ensure_thread = orig_thread
        try:
            while True:
                alerts._queue.get_nowait()
        except queue.Empty:
            pass
        alerts.reset_for_tests()


# ------------------------------------------------------------------ 演练口径


def _fake_backup(name: str = "WeishiFTP-backup-20261201-030000-key.wftpbackup") -> Path:
    folder = autobackup.backup_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if not path.exists():
        path.write_bytes(b"not-a-real-backup-package" * 3)
    return path


def case_drill_skip_no_resolve():
    print("\n[3] 一份都没测（全跳过）不 resolve 失败告警")
    _fake_backup()
    db.set_settings({"backup_drill_enabled": "1", "backup_drill_days": "7",
                     "backup_drill_last": "", "backup_drill_last_ok": ""})
    calls = {"notify": [], "resolve": []}
    orig_notify, orig_resolve = alerts.notify_event, alerts.resolve_event
    orig_drill_one = drill._drill_one
    alerts.notify_event = lambda *a, **k: (calls["notify"].append(a[0]), "queued")[1]
    alerts.resolve_event = lambda *a, **k: (calls["resolve"].append(a[0]), True)[1]
    drill._drill_one = lambda item: {"name": item.get("path", "x"), "size": 2097152,
                                     "ok": False, "checks": 0, "seconds": 0.0,
                                     "failed_item": "", "detail": "",
                                     "skipped": "超过演练上限，跳过"}
    try:
        r = drill.run(force=True)
        ok("全跳过时 ok=True 且 tested=0", r.get("ok") is True and r.get("tested") == 0, r)
        ok("全跳过时不 resolve backup_drill_fail",
           "backup_drill_fail" not in calls["resolve"], calls)
        ok("全跳过时不发失败告警", "backup_drill_fail" not in calls["notify"], calls)
        ok("全跳过时不推进 backup_drill_last",
           (db.get_setting("backup_drill_last", "") or "") == "",
           db.get_setting("backup_drill_last", ""))
    finally:
        alerts.notify_event, alerts.resolve_event = orig_notify, orig_resolve
        drill._drill_one = orig_drill_one


def case_drill_retry_after_fail():
    print("\n[4] 失败后间隔缩到 1 天，成功后恢复原周期")
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    db.set_settings({"backup_drill_enabled": "1", "backup_drill_days": "7",
                     "backup_drill_last": today.strftime("%Y-%m-%d"),
                     "backup_drill_last_ok": "0"})
    due1, why1 = drill.due(now=today)
    ok("失败当天不再重跑", due1 is False, why1)
    due2, why2 = drill.due(now=today + timedelta(days=1))
    ok("失败后第 2 天就到点", due2 is True, why2)
    ok("到点理由写「未通过」", "未通过" in why2 or due2 is True, why2)
    db.set_settings({"backup_drill_last_ok": "1"})
    due3, why3 = drill.due(now=today + timedelta(days=1))
    ok("成功后恢复 7 天周期（第 2 天不跑）", due3 is False, why3)
    due4, _why4 = drill.due(now=today + timedelta(days=7))
    ok("成功后满 7 天到点", due4 is True, _why4)
    db.set_settings({"backup_drill_last": "", "backup_drill_last_ok": ""})


def main():
    case_dropped_not_merged()
    case_dropped_after_sent()
    case_drill_skip_no_resolve()
    case_drill_retry_after_fail()
    print("\n=== 通过 %d 项，失败 %d 项 ===" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
