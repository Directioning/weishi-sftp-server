# -*- coding: utf-8 -*-
"""2.1.43 测试：Muse 2.1.41 / 2.1.42 复审尾巴收口。

覆盖：
1. URL 审计卡不再带 userinfo（https://user:密码@host 会把账号密码露出来）；
2. 同步扫描撞上 OSError 也记进 errors + 最近错误，不再只算一次 misses；
3. 命中率判据的分母剔掉 waiting，waiting 占大头时归因换成「在等上一次补全」；
4. 无最后活跃时戳时 idle_seconds 给 None，不和「刚刚动过」同值；
5. forecast 退回首末两点兜底时，flat 文案说明「整段采样」；
6. kick_session 真调用一遍：断连接、释放名额、落 session_kick 审计（行为钉子）。

运行：python tests/test_2143_tails.py
"""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2143-tails-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail="") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s :: %s" % (name, detail))
    else:
        FAIL += 1
        print("[FAIL] %s :: %s" % (name, detail))


from app import database as db  # noqa: E402
from app import health, limits, logdiet, settings_meta, storage  # noqa: E402

db.init_db()

# ------------------------------------------------------------------- [1]
print("\n[1] URL 审计卡不带 userinfo（Muse 2.1.42 尾巴 #1）")
shown = settings_meta.url_display("https://bot:s3cr3tpass@hooks.example.com/api/webhooks/9988/tok")
check("显示里没有账号", "bot:" not in shown and "bot" not in shown, shown)
check("显示里没有密码", "s3cr3tpass" not in shown, shown)
check("host 仍在（认得出发到哪个域）", "hooks.example.com" in shown, shown)
check("不出现 path（api/webhooks）", "api/webhooks" not in shown, shown)
check("末 4 位照旧给（tok → 3 位，这里说明过短由用例 5 覆盖）",
      "末尾 4 位" in shown or "地址过短" in shown, shown)

shown2 = settings_meta.url_display("https://user@host.example.org:8443/hook/abcdef")
check("带端口时留 host:port", "host.example.org:8443" in shown2, shown2)
check("带端口时也不带 userinfo", "user@" not in shown2, shown2)

shown3 = settings_meta.url_display("http://127.0.0.1:9000/hook/abc123")
check("自建接口仍只留 host:port", "127.0.0.1:9000" in shown3 and "hook" not in shown3, shown3)

# ------------------------------------------------------------------- [2]
print("\n[2] 同步扫描出错也记账（Muse 2.1.42 尾巴 #3）")
storage.reset_for_tests()
storage.reset_scan_stats()
real_walk = os.walk
walk_calls = []          # 2.1.47（Codex 交叉审查）：记调用次数与调用线程，断言补全线程真进过
main_thread = threading.current_thread().name


def boom(*_a, **_k):
    walk_calls.append(threading.current_thread().name)
    raise OSError("模拟：目录读不动（权限/拔出）")


os.walk = boom
try:
    got = storage.usage(str(TMP), budget=1.0)
    # 2.1.45（Muse 2.1.43 尾巴 #2）：这一步会 spawn 后台补全线程，用例原来立刻恢复
    # os.walk，补全线程可能恢复前再撞一次 boom（errors 记 2 笔）或恢复后扫完覆盖缓存，
    # 结果不确定。改成「等它跑完再恢复」，两次都撞 boom、记账确定。
    for _ in range(50):
        with storage._lock:
            running = str(TMP) in storage._scanning
        if not running:
            break
        time.sleep(0.1)
finally:
    os.walk = real_walk
with storage._lock:
    running_after = str(TMP) in storage._scanning
stats = storage.scan_stats()
check("同步扫描异常时 errors 不再为 0", int(stats.get("errors") or 0) >= 1, str(stats))
check("补全线程确实进过（一次同步 + 一次后台，且后台那次不在主线程）",
      len(walk_calls) == 2 and main_thread in walk_calls
      and any(name != main_thread for name in walk_calls), str(walk_calls))
check("补全线程已收口（errors 恰好 2 笔，不是 1 笔蒙过去）",
      int(stats.get("errors") or 0) == 2 and not running_after,
      "%s / running=%s" % (stats.get("errors"), running_after))
check("最近错误原文被记下", "目录读不动" in str(stats.get("last_error") or ""),
      str(stats.get("last_error"))[:60])
check("出错时页面给的是「容量扫描出错」提示",
      stats.get("degraded") and "出错" in stats.get("hint", ""), str(stats.get("hint"))[:80])
check("本次仍按未扫完处理（保守口径）", got.get("complete") is False, str(got))

# ------------------------------------------------------------------- [3]
print("\n[3] 命中率判据的分母剔掉 waiting（Muse 2.1.42 尾巴 #2）")
storage.reset_scan_stats()
# 3 次命中 + 9 次在等补全：waiting 占大头，不该归因「缓存被清」
for _ in range(3):
    storage._scan_bump("requests")
    storage._scan_bump("hits")
for _ in range(9):
    storage._scan_bump("requests")
    storage._scan_bump("waiting")
stats2 = storage.scan_stats()
check("等补全多时不判退化", stats2.get("degraded") is False, str(stats2.get("hint")))
check("hit_text 仍如实报总请求与等待次数",
      "12 次请求" in stats2.get("hit_text", "") and "3 次命中" in stats2.get("hit_text", ""),
      stats2.get("hit_text"))

storage.reset_scan_stats()
for _ in range(2):
    storage._scan_bump("requests")
    storage._scan_bump("hits")
for _ in range(6):
    storage._scan_bump("requests")
    storage._scan_bump("misses")
storage._scan_bump("requests")
storage._scan_bump("waiting")
stats3 = storage.scan_stats()
check("真重扫多、命中低时仍判退化", stats3.get("degraded") is True, str(stats3.get("hint"))[:60])
check("此时归因是「等补全 + 缓存被清」都要看",
      "缓存命中率偏低" in stats3.get("hint", ""), str(stats3.get("hint"))[:80])

# ------------------------------------------------------------------- [4]
print("\n[4] 没有最后活跃时戳时 idle_seconds 给 None（Muse 2.1.41 尾巴 #1）")
now = time.time()
rows = health.session_rows([
    {"sid": "a" * 16, "username": "alice", "ip": "10.0.0.1", "protocol": "SFTP",
     "created": now - 3600, "last": now - 120},
    {"sid": "b" * 16, "username": "bob", "ip": "10.0.0.2", "protocol": "FTP",
     "created": now - 60, "last": 0},
], now=now)
check("有时戳的行给秒数", 120 in [r["idle_seconds"] for r in rows],
      str([r["idle_seconds"] for r in rows]))
check("无时戳的行给 None，不是 0", None in [r["idle_seconds"] for r in rows],
      str([r["idle_seconds"] for r in rows]))
check("页面上仍显示「—」", any(r["last_active"] == "—" for r in rows),
      str([r["last_active"] for r in rows]))

# ------------------------------------------------------------------- [5]
print("\n[5] forecast 兜底分支文案对齐（Muse 2.1.41 尾巴 #2）")
now2 = time.time()
# 只留两条采样、且都落在拟合窗口外：窗口内 0 点 → 退回首末两点
rows_s = [{"t": now2 - 20 * 86400, "bytes": 1000},
          {"t": now2 - 1800, "bytes": 1000}]
res = logdiet.forecast(limit_bytes=100 * 1024 * 1024, current_bytes=1000,
                       samples=rows_s, now=now2)
check("走的是拟合路径", res.get("method") == "fit", str(res.get("method")))
check("标记为兜底", bool(res.get("fit_fallback")) is True, str(res.get("fit_fallback")))
check("flat 文案说明「整段采样」", "整段采样" in res.get("text", ""), res.get("text"))
check("文案里的天数和整段跨度对得上（20 天）", "20 天" in res.get("text", ""), res.get("text"))

rows_n = [{"t": now2 - 6 * 86400, "bytes": 1000}, {"t": now2 - 2 * 86400, "bytes": 1000},
          {"t": now2 - 3600, "bytes": 1000}]
res2 = logdiet.forecast(limit_bytes=100 * 1024 * 1024, current_bytes=1000,
                        samples=rows_n, now=now2)
check("窗口内点够时不打兜底标记", bool(res2.get("fit_fallback")) is False, str(res2.get("fit_fallback")))
check("正常分支文案不带「整段采样」", "整段采样" not in res2.get("text", ""), res2.get("text"))

# ------------------------------------------------------------------- [6]
print("\n[6] kick_session 真调用：断连接 + 释放名额 + 落审计（Muse 2.1.41 尾巴 #3）")
from app.sftp.app import SFTPServerApp  # noqa: E402

app_obj = SFTPServerApp.__new__(SFTPServerApp)
app_obj._lock = threading.Lock()
app_obj.sessions = {}
app_obj.guard = None


class FakeTransport:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeSess:
    def __init__(self, sid):
        self.sid = sid
        self.username = "alice"
        self.ip = "10.0.0.9"
        self.transport = FakeTransport()


sid = os.urandom(8).hex()
sess = FakeSess(sid)
app_obj.sessions[sid] = sess
limits.reset_for_tests()
limits.register(sid, "SFTP", "alice", 1)
check("踢出前占一个名额", limits.counts("alice", 1)["user"] == 1, str(limits.counts("alice", 1)))

with db.connect() as con:
    before = con.execute("SELECT COUNT(*) FROM audit_logs WHERE event='session_kick'").fetchone()[0]

ok = app_obj.kick_session(sid)
check("kick_session 返回 True", ok is True, str(ok))
check("transport 被关掉", sess.transport.closed is True, str(sess.transport.closed))
check("会话从在线列表移除", sid not in app_obj.sessions, str(list(app_obj.sessions)))
check("名额立刻释放", limits.counts("alice", 1)["user"] == 0, str(limits.counts("alice", 1)))

with db.connect() as con:
    after = con.execute("SELECT COUNT(*) FROM audit_logs WHERE event='session_kick'").fetchone()[0]
    last = con.execute("SELECT detail FROM audit_logs WHERE event='session_kick' "
                       "ORDER BY id DESC LIMIT 1").fetchone()[0]
check("审计表多了一条 session_kick", after >= before + 1, "%d → %d" % (before, after))
check("审计 detail 记了 sid 与「强制下线」", sid in str(last) and "强制下线" in str(last), str(last)[:80])

check("踢不存在的会话返回 False", app_obj.kick_session("0" * 16) is False, "空 sid")

print("\n---- 2.1.43 用例：%d 项通过 / %d 项失败 ----" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)

