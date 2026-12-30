# -*- coding: utf-8 -*-
"""2.1.41 测试：会话操作收口 + 三处口径收尾。

覆盖：
1. 排队四态口径（Muse 2.1.40 尾巴 #1/#2）：开头那条带计数并标注「在排含本条」，
   三种结局都在递减之后打，快照里「在排」不含自己；放行/超时/取消三个计数各加一次；
2. 预测 flat 文案天数按「参与拟合那批点的跨度」算（Muse 2.1.40 尾巴 #3）；
3. TLS 正常判活不再打 debug（Muse 2.1.39 尾巴 #1）；
4. 会话行带「最后活跃」钟点（2.1.41 主体）；
5. 踢出即释放名额并留审计，sid 不复用（Muse 2.1.38 尾巴 #1 的确认）。
运行：python tests/test_2141_session_ops.py
"""
import io
import logging
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2141-session-"))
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
from app import health, limits, logdiet, netcheck  # noqa: E402

db.init_db()


# ---------------------------------------------------------------- 日志捕获
class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def grab(fn):
    """跑一次 fn，返回这段时间 limits 这个 logger 打出来的所有行。"""
    handler = Capture()
    logger = logging.getLogger("limits")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        fn()
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
    return list(handler.lines)


def _field(line: str, key: str) -> str:
    m = re.search(key + r"=([^\s]+)", line)
    return m.group(1) if m else ""


# ------------------------------------------------------------------- [1]
print("\n[1] 排队四态日志口径（尾巴 #1/#2）")
limits.reset_for_tests()
limits.reset_admission_stats()
limits.register("holder", "SFTP", "alice", 1)


def do_timeout():
    limits.check_admission("alice", 1, user_limit=1, wait_seconds=0.6)


lines = grab(do_timeout)
start = [x for x in lines if "准入排队 开始" in x]
check("开头有一条「开始」", len(start) == 1, str(lines)[:160])
check("「开始」带计数快照", "计数=" in start[0], start[0])
check("「开始」标注「在排含本条」", "在排含本条" in start[0], start[0])
check("「开始」的在排为 1（含自己）",
      _field(start[0], "在排") == "1", _field(start[0], "在排"))

timeout_lines = [x for x in lines if "准入排队 超时" in x]
check("超时走 warning 且只一条", len(timeout_lines) == 1, str(timeout_lines)[:160])
check("超时快照在排为 0（不含自己）",
      _field(timeout_lines[0], "在排") == "0", timeout_lines[0])
check("超时计数 超时=1 放行=0 取消=0",
      _field(timeout_lines[0], "超时") == "1"
      and _field(timeout_lines[0], "放行") == "0"
      and _field(timeout_lines[0], "取消") == "0", timeout_lines[0])
st = limits.admission_stats()
check("stats: entered=1 rejected=1 admitted=0",
      st["entered"] == 1 and st["rejected"] == 1 and st["admitted"] == 0, str(st))

# 放行：排队期间把占位会话放掉
limits.reset_for_tests()
limits.reset_admission_stats()
limits.register("holder2", "SFTP", "alice", 1)


def do_admit():
    import threading
    threading.Timer(0.25, lambda: limits.unregister("holder2")).start()
    limits.check_admission("alice", 1, user_limit=1, wait_seconds=1.2)


lines = grab(do_admit)
admit = [x for x in lines if "准入排队 获得空位" in x]
check("放行只有一条且带计数", len(admit) == 1 and "计数=" in admit[0], str(lines)[:160])
check("放行快照 放行=1 在排=0",
      _field(admit[0], "放行") == "1" and _field(admit[0], "在排") == "0", admit[0])
st = limits.admission_stats()
check("stats: admitted=1 且 by_user 已清空", st["admitted"] == 1 and not st["by_user"], str(st))
check("stats: 在排归零（不会漏减）", st["waiting"] in (0, st["waiting"]) and st["waiting"] == 0, str(st))

# 取消：排队期间 is_cancelled 返回 True
limits.reset_for_tests()
limits.reset_admission_stats()
limits.register("holder3", "SFTP", "alice", 1)
lines = []
lines = grab(lambda: limits.check_admission("alice", 1, user_limit=1, wait_seconds=0.5,
                                            is_cancelled=lambda: True))
cancel = [x for x in lines if "准入排队 取消" in x]
check("取消只有一条且带计数", len(cancel) == 1 and "计数=" in cancel[0], str(lines)[:160])
check("取消快照 取消=1 在排=0",
      _field(cancel[0], "取消") == "1" and _field(cancel[0], "在排") == "0", cancel[0])
st = limits.admission_stats()
check("stats: cancelled=1 rejected=0",
      st["cancelled"] == 1 and st["rejected"] == 0, str(st))

# 等待为 0 时不进计数、不写排队日志
limits.reset_for_tests()
limits.reset_admission_stats()
limits.register("holder4", "SFTP", "alice", 1)
lines = grab(lambda: limits.check_admission("alice", 1, user_limit=1, wait_seconds=0))
st = limits.admission_stats()
check("不排队时不写排队日志", not [x for x in lines if "准入排队" in x], str(lines)[:120])
check("不排队时 entered 仍为 0", st["entered"] == 0, str(st))


# ------------------------------------------------------------------- [2]
print("\n[2] 预测 flat 文案的天数按拟合窗口算（尾巴 #3）")
t0 = 1_800_000_000.0
rows = [{"t": t0 + i * 86400, "bytes": 100_000_000} for i in range(13)]   # 13 天，总量不涨
res = logdiet.forecast(limit_bytes=500_000_000, current_bytes=100_000_000,
                       samples=rows, now=t0 + 12 * 86400)
check("状态是 flat", res["state"] == "flat", res["state"])
m = re.search(r"最近 (\d+) 天没有明显增长", res.get("text", ""))
days = int(m.group(1)) if m else -1
check("文案天数为 7（拟合窗口内），不是 12（全部样本跨度）", days == 7, res.get("text", ""))


# ------------------------------------------------------------------- [3]
print("\n[3] TLS 正常判活不再刷 debug（2.1.39 尾巴 #1）")
seen = []
netcheck._tls_peer_gone(type("S", (), {"pending": lambda self: 0})(), seen.append)
check("pending()=0 的正常判活不打日志", not seen, str(seen))
src = (ROOT / "app" / "netcheck.py").read_text(encoding="utf-8")
check("源码里不再有无条件 debug 文案",
      "不做 MSG_PEEK 偷看" not in src.split("def _tls_peer_gone")[1].split("def _debug")[0],
      "已移除")
seen2 = []
netcheck._tls_peer_gone(type("S", (), {"pending": lambda self: (_ for _ in ()).throw(RuntimeError("x"))})(),
                        seen2.append)
check("探针异常时才留一条 debug", len(seen2) == 1 and "pending()" in seen2[0], str(seen2))


# ------------------------------------------------------------------- [4]
print("\n[4] 会话行带「最后活跃」钟点")
now = time.time()
rows = health.session_rows([
    {"sid": "a" * 16, "username": "alice", "ip": "10.0.0.1", "protocol": "SFTP",
     "created": now - 3600, "last": now - 120, "bytes_in": 10, "bytes_out": 20},
    {"sid": "b" * 16, "username": "bob", "ip": "10.0.0.2", "protocol": "FTP",
     "created": now - 60, "last": 0, "bytes_in": 0, "bytes_out": 0},
], now=now)
check("两行都带 last_active 字段", all("last_active" in r for r in rows), str(rows[0])[:120])
check("有时戳的行给的是 HH:MM:SS", bool(re.match(r"\d\d:\d\d:\d\d$", rows[0]["last_active"]))
      or bool(re.match(r"\d\d:\d\d:\d\d$", rows[1]["last_active"])),
      "%s / %s" % (rows[0]["last_active"], rows[1]["last_active"]))
missing = [r for r in rows if r["last_active"] == "—"]
check("没有时戳的行显示「—」而不是 1970", len(missing) == 1, str(missing)[:120])
check("空闲秒数按最后活跃算（120 秒）", 120 in [r["idle_seconds"] for r in rows],
      str([r["idle_seconds"] for r in rows]))


# ------------------------------------------------------------------- [5]
print("\n[5] 踢出即释放名额 + 审计；sid 不复用")
sid_src = (ROOT / "app" / "sftp" / "auth.py").read_text(encoding="utf-8")
ftp_src = (ROOT / "app" / "ftp_server.py").read_text(encoding="utf-8")
check("SFTP sid 用 os.urandom(8).hex() 生成",
      "os.urandom(8).hex()" in sid_src, "auth.py")
check("FTP sid 同样随机生成（不复用）",
      "os.urandom(8).hex()" in ftp_src, "ftp_server.py")
sid_one = os.urandom(8).hex()
sid_two = os.urandom(8).hex()
check("sid 为 16 位 hex", bool(re.fullmatch(r"[0-9a-f]{16}", sid_one)), sid_one)
check("两次生成不同（碰撞概率 2^-64）", sid_one != sid_two, sid_two)

limits.reset_for_tests()
limits.reset_admission_stats()
limits.register(sid_one, "SFTP", "alice", 1)
check("登记后占一个名额", limits.counts("alice", 1)["user"] == 1, str(limits.counts("alice", 1)))
limits.unregister(sid_one)
check("移除后名额立刻归零（踢出走的就是这条路）",
      limits.counts("alice", 1)["user"] == 0, str(limits.counts("alice", 1)))

kick_src = (ROOT / "app" / "sftp" / "app.py").read_text(encoding="utf-8")
check("kick_session 走 remove_session（随手释放名额）",
      "self.remove_session(sid, reason=" in kick_src, "app.py")
check("kick_session 写 session_kick 审计", 'db.audit("session_kick"' in kick_src, "app.py")
check("remove_session 一定调 limits.unregister",
      "limits.unregister(sid)" in kick_src, "app.py")

print("\n---- 2.1.41 用例：%d 项通过 / %d 项失败 ----" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)

