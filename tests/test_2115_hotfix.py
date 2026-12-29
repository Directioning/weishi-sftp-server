# -*- coding: utf-8 -*-
"""2.1.15 回归：管理台侧栏可达性 + 看门狗告警收敛与未知原因重启上限。

背景：
- 作者在 2.1.14 实测发现左侧导航到「未完成上传」以下被窗口底边截断，且没有滚动条，
  下面的菜单点不到（矮窗口 / 125% 缩放更容易撞上）。修法：导航区自己滚动，
  品牌与页脚固定；不依赖窗口高度。
- Muse 复审指出两处：整机故障期间 P1 每轮重发（约 5 分钟一条），P1 失去分量；
  未知原因无限重启会掩盖现场。修法：停手类告警按 episode 只发首条；
  未知原因 1 小时内最多自动拉起 UNKNOWN_RESTART_MAX 次，超限停手 + P1。
- 重启前现场要能还原：ledger 的证据里补心跳最后时间与年龄。

运行：python tests/test_2115_hotfix.py
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import time
from pathlib import Path

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t2115_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = Path(DATA)
config.ensure_dirs()

from app import alerts, heartbeat, watchdog  # noqa: E402

PASS = 0
FAIL = 0
SENT = []


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def css_rule(text: str, selector: str, nth: int = 1) -> str:
    """取第 nth 个 selector 的规则体（{...} 之间的内容），找不到返回空串。"""
    found = 0
    for match in re.finditer(re.escape(selector) + r"\s*\{([^}]*)\}", text):
        found += 1
        if found == nth:
            return re.sub(r"\s+", " ", match.group(1))
    return ""


def make_stale(pid: int) -> None:
    """写一份 pid 指定、但已经过期 10 分钟的心跳。"""
    heartbeat.reset_for_tests()
    heartbeat.write_heartbeat(pid=pid)
    path = heartbeat.path_of(heartbeat.HEARTBEAT_NAME)
    beat = heartbeat._read_json(path)
    beat["beat_ts"] = time.time() - 600
    heartbeat._write_json(path, beat)


def capture_alerts() -> None:
    """把告警出口换成记录器，避免真的发 webhook/邮件。"""
    SENT.clear()

    def fake_notify(event, username="", ip="", detail="", success=True, **kwargs):
        SENT.append({"event": event, "detail": detail})
        return True

    alerts.notify_event = fake_notify


def counts_of(event: str) -> int:
    return len([item for item in SENT if item["event"] == event])


def main():
    # ------------------------------------------------------ 一、侧栏可达性（CSS）
    css = (Path(BASE) / "app" / "static" / "style.css").read_text(encoding="utf-8")
    nav_rule = css_rule(css, ".nav")
    sidebar_rule = css_rule(css, ".sidebar")
    ok("侧栏导航区可滚动（overflow-y:auto）", "overflow-y:auto" in nav_rule, nav_rule[:160])
    ok("导航区能压缩到可用高度（flex:1 1 auto + min-height:0）",
       "flex:1 1 auto" in nav_rule and "min-height:0" in nav_rule, nav_rule[:160])
    ok("侧栏自己不再溢出（overflow:hidden + 固定 100vh）",
       "overflow:hidden" in sidebar_rule and "height:100vh" in sidebar_rule,
       sidebar_rule[:160])
    ok("滚动条细样式与深色主题匹配", "scrollbar-width:thin" in css and ".nav::-webkit-scrollbar-thumb" in css)
    drawer_rule = ""
    for match in re.finditer(r"\.sidebar \.nav\s*\{([^}]*)\}", css):
        drawer_rule = re.sub(r"\s+", " ", match.group(1))
    ok("抽屉模式（窄屏）导航也能滚", "overflow-y:auto" in drawer_rule
       and "overflow:visible" not in drawer_rule, drawer_rule)
    ok("窄屏横向导航仍保留横向滚动",
       re.search(r"\.nav\{[^}]*flex-direction:row[^}]*overflow-x:auto", css) is not None
       or re.search(r"\.nav\{[^}]*overflow-x:auto", css) is not None,
       "")

    # -------------------------------------------- 二、整机故障：P1 只发首条
    capture_alerts()
    heartbeat.reset_for_tests()
    heartbeat.write_watchdog({})
    make_stale(os.getpid())
    old_min = watchdog.MIN_FREE_MB
    watchdog.MIN_FREE_MB = 10 ** 9
    calls = []

    def fake_restart(mode, service, exe, pid):
        calls.append((mode, service, exe, pid))
        return True, "fake ok"

    try:
        first = watchdog.run_once(stale_seconds=60, restart_fn=fake_restart, mode="portable")
        second = watchdog.run_once(stale_seconds=60, restart_fn=fake_restart, mode="portable")
    finally:
        watchdog.MIN_FREE_MB = old_min
    ok("整机故障持续时两轮都停手",
       first["action"] == "hold" and second["action"] == "hold",
       (first.get("action"), second.get("action")))
    ok("整机故障不调用任何重启动作", calls == [], calls)
    ok("P1 同一 episode 只发一条（第二轮不发）", counts_of("watchdog_host_fault") == 1, SENT)
    ok("首轮标记已告警、次轮标记抑制",
       first.get("alert") is True and second.get("alert") is False,
       (first.get("alert"), second.get("alert")))
    ledger = heartbeat.read_watchdog().get("ledger") or []
    ok("台账里写明这次有没有告警",
       ledger and ledger[-1].get("alert") in ("suppressed", "coalesced"),
       ledger[-1] if ledger else None)

    # 心跳恢复 → episode 归零，下次故障重新计一条
    heartbeat.write_heartbeat(pid=os.getpid())
    watchdog.run_once(stale_seconds=60, restart_fn=fake_restart, mode="portable")
    ok("恢复后 episode 清零", not (heartbeat.read_watchdog().get("hold_episode") or {}))
    make_stale(os.getpid())
    watchdog.MIN_FREE_MB = 10 ** 9
    try:
        third = watchdog.run_once(stale_seconds=60, restart_fn=fake_restart, mode="portable")
    finally:
        watchdog.MIN_FREE_MB = old_min
    ok("恢复后再故障算新 episode，重新发一条",
       third["action"] == "hold" and counts_of("watchdog_host_fault") == 2, SENT)

    # ------------------------------------ 三、未知原因：1 小时内拉起次数有上限
    capture_alerts()
    heartbeat.reset_for_tests()
    heartbeat.write_watchdog({})
    make_stale(999999)
    calls.clear()
    results = []
    for _ in range(watchdog.UNKNOWN_RESTART_MAX):
        results.append(watchdog.run_once(stale_seconds=60, restart_fn=fake_restart,
                                         mode="portable", probe=False))
    ok("未知原因前 %d 轮仍按老行为重启" % watchdog.UNKNOWN_RESTART_MAX,
       all(item["action"] in ("restart", "start") for item in results) and len(calls) ==
       watchdog.UNKNOWN_RESTART_MAX, [item["action"] for item in results])
    ok("未知原因拉起次数被记账", len(heartbeat.read_watchdog().get("unknown_restart_ts") or []) >=
       watchdog.UNKNOWN_RESTART_MAX, heartbeat.read_watchdog().get("unknown_restart_ts"))

    calls.clear()
    capped = watchdog.run_once(stale_seconds=60, restart_fn=fake_restart,
                               mode="portable", probe=False)
    ok("撞上限后停手，不再盲拉", capped["action"] == "hold" and calls == [],
       (capped.get("action"), calls))
    ok("撞上限发 P1 watchdog_restart_limit 一次", counts_of("watchdog_restart_limit") == 1, SENT)
    ok("停手说明写清拉了几次",
       "已经自动拉起" in (capped.get("note") or "") or "已自动拉起" in (capped.get("note") or ""),
       capped.get("note"))
    again = watchdog.run_once(stale_seconds=60, restart_fn=fake_restart,
                              mode="portable", probe=False)
    ok("同一 episode 第二轮不再重发 P1",
       again["action"] == "hold" and counts_of("watchdog_restart_limit") == 1, SENT)

    # 窗口滑动：把旧时间戳推出 1 小时，护栏自然解除
    record = heartbeat.read_watchdog()
    record["unknown_restart_ts"] = [time.time() - watchdog.UNKNOWN_WINDOW_SEC - 60] * 3
    heartbeat.write_watchdog(record)
    calls.clear()
    revived = watchdog.run_once(stale_seconds=60, restart_fn=fake_restart,
                                mode="portable", probe=False)
    ok("超出 1 小时窗口后允许再次尝试", revived["action"] in ("restart", "start"), revived)

    # -------------------------------- 四、重启前现场：证据里带心跳时间与年龄
    make_stale(999999)
    verdict = watchdog.diagnose(heartbeat.status(60), mode="portable")
    ev = verdict.get("evidence") or {}
    ok("证据里有心跳最后时间", "hb_at" in ev, sorted(ev.keys()))
    ok("证据里有心跳年龄", isinstance(ev.get("hb_age_sec"), int) and ev["hb_age_sec"] >= 500,
       ev.get("hb_age_sec"))
    ok("证据里保留 pid 存活与端口探测", "pid_alive" in ev and "ports_open" in ev, sorted(ev.keys()))

    # ------------------------------------------------ 五、告警事件登记齐全
    ok("新事件已登记到告警目录", "watchdog_restart_limit" in alerts.ALERT_EVENTS)
    ok("新事件等级为 P1", alerts.SEVERITY.get("watchdog_restart_limit") == "P1",
       alerts.SEVERITY.get("watchdog_restart_limit"))

    print("\n== 2.1.15 热修复批次：通过 %d 项，失败 %d 项 ==" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
