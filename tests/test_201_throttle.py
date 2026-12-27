# -*- coding: utf-8 -*-
"""2.0.1：限速与并发治理。

覆盖：

1. 令牌桶 `app/sched.py`：速率、突发额度、票据排队公平性、统计口径；
2. 共享池：同账号 / 同组 / 同方向共用一个桶，改速、删桶；
3. 限速器工厂：组上限优先、账号级共享（多连接不再各拿一份）、未配限速时零开销；
4. 并发准入排队 `app/limits.py`：wait=0 行为与旧版一致、等到空位放行、超时拒绝并说明等待时长、统计计数；
5. 结构：`groups.max_kbps` 新库建表即有、老库迁移补列且幂等；
6. 界面与配置：账号组表单 / 设置页说明 / 总览卡片接线齐全。

全程只用内存与临时库，不连网、不碰生产库。
运行：python tests/test_201_throttle.py
"""
import os
import sqlite3
import sys
import tempfile
import threading
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sftp201-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import config as cfg_mod  # noqa: E402
from app import dbmigrate, limits, sched  # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, detail))


# ---------------------------------------------------------------- 1 令牌桶
def case_bucket():
    print("\n[1] 令牌桶")
    sched.reset()
    b = sched.TokenBucket(1000, name="t")
    check("初始速率为配置值", b.rate_kbps == 1000)
    check("突发额度 = 0.5 秒流量（字节）", b._burst() == 512000, b._burst())
    check("切块 = 速率/8 且受上限 64 KB 约束", b.quantum() == 65536, b.quantum())
    snap = b.snapshot()
    check("快照字段齐全",
          all(k in snap for k in ("name", "rate_kbps", "waiting", "peak_waiters",
                                  "throttle_hits", "granted_bytes", "wait_seconds")))

    # 大量小额请求：总放行量等于申请量，且耗时应接近「数据量 / 速率」
    b2 = sched.TokenBucket(2000, name="rate")
    started = time.monotonic()
    for _ in range(40):
        b2.acquire("t1", 100 * 1024)
    elapsed = time.monotonic() - started
    total_kb = 40 * 100                       # 4 MB，超出 1 MB 突发额度
    expect = (total_kb - 1024) / 2000.0       # 扣掉突发额度后的纯限速时间
    check("4 MB @2000KB/s 耗时接近（数据量-突发）/速率（±70%%）",
          expect * 0.3 <= elapsed <= expect * 1.7 + 0.2, round(elapsed, 3))
    check("放行字节数等于申请量", b2.snapshot()["granted_bytes"] == 40 * 100 * 1024,
          b2.snapshot()["granted_bytes"])
    check("有限速等待时记录生效次数与等待时间",
          b2.snapshot()["throttle_hits"] >= 1 and b2.snapshot()["wait_seconds"] > 0)

    b3 = sched.TokenBucket(1000, name="deadline")
    ok = b3.acquire("t", 2 * 1024 * 1024, deadline=time.monotonic() + 0.05)
    check("deadline 太短时返回 False（不硬等）", ok is False)

    b4 = sched.TokenBucket(1000, name="setrate")
    b4.set_rate(4000)
    check("set_rate 立即改速率", b4.rate_kbps == 4000, b4.rate_kbps)
    check("切块受上限约束，不会一次要整段", b4.quantum() <= 512 * 1024, b4.quantum())

    b5 = sched.TokenBucket(1000, name="zero")
    check("0 字节请求直接放行", b5.acquire("t", 0) is True)

    # 票据公平：两个票据并发申请，各自拿到的量不应相差一倍以上
    b6 = sched.TokenBucket(3000, name="fair")
    got = {"a": 0, "b": 0}
    lock = threading.Lock()

    def worker(ticket):
        for _ in range(20):
            if b6.acquire(ticket, 3000):
                with lock:
                    got[ticket] += 3000

    threads = [threading.Thread(target=worker, args=(t,)) for t in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ratio = max(got.values()) / max(1, min(got.values()))
    check("两张票据分到的量接近（比 ≤ 2）", ratio <= 2.0, got)
    check("票据排空后 waiting 归零", b6.snapshot()["waiting"] == 0)


# ---------------------------------------------------------------- 2 共享池
def case_pool():
    print("\n[2] 共享池")
    sched.reset()
    a1 = sched.pool("account", "alice", "download", 500)
    a2 = sched.pool("account", "alice", "download", 500)
    check("同 scope/key/方向返回同一个桶", a1 is a2)
    a3 = sched.pool("account", "alice", "upload", 500)
    check("上传与下载是两个桶", a3 is not a1)
    g1 = sched.pool("group", "3", "download", 2000)
    check("组桶与账号桶互不影响", g1 is not a1)

    a4 = sched.pool("account", "alice", "download", 800)
    check("重复取用时按新速率改桶", a4 is a1 and a1.rate_kbps == 800)

    sched.pool("group", "9", "upload", 100)
    sched.pool("group", "9", "download", 100)
    sched.drop_scope("group", "9")
    left = [i for i in sched.stats() if i["name"].startswith("group:9:")]
    check("drop_scope 清掉该组两个方向的桶", not left, left)

    check("summary 有池数与等待口径", {"pools", "waiting", "granted_mb"} <= set(sched.summary()))
    check("summary 的池明细不超过 12 条", len(sched.summary()["top"]) <= 12)


# ---------------------------------------------------------------- 3 限速器
def case_throttle():
    print("\n[3] 限速器工厂")
    sched.reset()
    th = sched.throttle("alice", 0, "upload", 300, 0)
    check("只配账号：速率取账号值", th.kbps == 300 and th.bucket.rate_kbps == 300)
    check("账号桶按用户名隔离", th.bucket.name == "account:alice:upload", th.bucket.name)

    th2 = sched.throttle("alice", 0, "upload", 300, 0)
    check("多连接共用同一账号桶（不再翻倍）", th2.bucket is th.bucket)

    thg = sched.throttle("alice", 7, "download", 300, 4096)
    check("组上限优先（取更严的组桶）", thg.bucket.rate_kbps == 4096 and thg.kbps == 4096)
    check("组桶名带组号", thg.bucket.name == "group:7:download", thg.bucket.name)
    check("组桶票据按账号区分", thg.ticket == "u:alice", thg.ticket)

    both = sched.throttle("bob", 7, "download", 300, 4096)
    check("同组不同账号共用组桶", both.bucket is thg.bucket)

    thz = sched.throttle("carol", 0, "upload", 0, 0)
    check("未配限速：速率 0", thz.kbps == 0)
    t0 = time.monotonic()
    thz.wait(10 * 1024 * 1024)
    check("未配限速的对象调用 wait 立即返回", time.monotonic() - t0 < 0.05)


# ---------------------------------------------------------------- 4 准入排队
def case_admission():
    print("\n[4] 并发准入排队")
    limits.clear()
    limits.reset_admission_stats()
    limits.register("s1", "sftp", "alice", 1)
    limits.register("s2", "sftp", "alice", 1)
    check("两个会话已登记", limits.counts("alice", 1)["user"] == 2)

    ok, why = limits.check_admission("alice", 1, user_limit=2)
    check("未超额直接放行", limits.check_admission("alice", 1, user_limit=3)[0] is True)
    check("刚好等于上限即视为已满", limits.check_admission("alice", 1, user_limit=2)[0] is False)

    ok, why = limits.check_admission("alice", 1, user_limit=2, wait_seconds=0)
    check("已超额且不等：立刻拒绝（旧版行为）", ok is False and "上限" in why, why)
    check("立刻拒绝不会记成排队拒绝", limits.admission_stats()["rejected"] == 0)

    started = time.monotonic()
    ok, why = limits.check_admission("alice", 1, user_limit=2, wait_seconds=0.3)
    waited = time.monotonic() - started
    check("等不到空位：超时拒绝", ok is False)
    check("拒绝原因里写明排队时长", "已排队" in why and "仍无空位" in why, why)
    check("确实等满了配置时长", waited >= 0.25, round(waited, 3))
    check("超时计入 rejected", limits.admission_stats()["rejected"] == 1)

    def free_slot():
        time.sleep(0.2)
        limits.unregister("s1")

    th = threading.Thread(target=free_slot)
    th.start()
    ok, why = limits.check_admission("alice", 1, user_limit=2, wait_seconds=2)
    th.join()
    check("有连接退出后排队成功", ok is True and why == "", why)
    check("成功计入 admitted", limits.admission_stats()["admitted"] == 1)
    check("记录最长等待时间", limits.admission_stats()["max_wait_ms"] >= 100,
          limits.admission_stats()["max_wait_ms"])
    check("排队结束后无残留等待计数", limits.admission_stats()["waiting"] == 0)
    check("等待峰值被记录", limits.admission_stats()["peak_waiting"] >= 1)

    ok, why = limits.check_admission("dave", 2, group_limit=1, wait_seconds=0)
    check("组级上限按组统计", ok is True)

    limits.register("s3", "ftp", "erin", 2)
    ok, why = limits.check_admission("frank", 2, group_limit=1, wait_seconds=0)
    check("跨协议共享组计数（FTP 占位也计入）", ok is False and "账号组" in why, why)

    registered = len(limits.snapshot())
    ok, why = limits.check_admission("frank", 0, global_limit=registered, wait_seconds=0)
    check("全站上限生效", ok is False and "全站" in why, why)
    limits.clear()
    limits.reset_admission_stats()


# ---------------------------------------------------------------- 5 结构
def case_schema():
    print("\n[5] groups.max_kbps 结构")
    con = sqlite3.connect(os.path.join(DATA, "schema_probe.sqlite3"))
    con.execute("CREATE TABLE groups (id INTEGER PRIMARY KEY, name TEXT, max_sessions INTEGER)")
    con.commit()
    done = dbmigrate._add_group_max_kbps(con)
    cols = [r[1] for r in con.execute("PRAGMA table_info(groups)").fetchall()]
    check("老库补列成功", done == ["groups.max_kbps"], done)
    check("列已存在且类型正确", "max_kbps" in cols)
    check("重复执行幂等", dbmigrate._add_group_max_kbps(con) == [])
    default = con.execute("PRAGMA table_info(groups)").fetchall()
    check("默认值为 0（不额外限速）",
          any(r[1] == "max_kbps" and str(r[4]) == "0" for r in default))
    con.close()

    check("结构版本已升到 3（2.0.9 batch_jobs）", dbmigrate.SCHEMA_VERSION == 3,
          dbmigrate.SCHEMA_VERSION)
    steps = {v: name for v, name, _fn in dbmigrate.STEPS}
    check("迁移步骤里登记了第 2 步", 2 in steps and "max_kbps" in steps[2], steps.get(2))
    check("迁移步骤里登记了第 3 步", 3 in steps and "batch_jobs" in steps[3], steps.get(3))

    # 新库（init_db 建的这份）直接带列
    fresh = sqlite3.connect(os.path.join(str(cfg_mod.DB_PATH)))
    fresh.row_factory = sqlite3.Row
    cols = [r[1] for r in fresh.execute("PRAGMA table_info(groups)").fetchall()]
    check("新库建表即含 max_kbps", "max_kbps" in cols, cols)
    fresh.close()

    root = os.path.join(DATA, "grp")
    os.makedirs(root, exist_ok=True)
    gid = db.create_group("带宽组", root, 7, 0, "", max_sessions=0, max_kbps=2048)
    g = db.get_group(gid)
    check("建组可写入组带宽", int(g["max_kbps"]) == 2048, g["max_kbps"])
    db.update_group(gid, max_kbps=0)
    check("改组带宽生效", int(db.get_group(gid)["max_kbps"]) == 0)
    check("改组带宽不影响其它字段", db.get_group(gid)["name"] == "带宽组")
    db.update_group(gid, max_kbps=512)
    check("可以再次改回来", int(db.get_group(gid)["max_kbps"]) == 512)


# ---------------------------------------------------------------- 6 接线
def case_wiring():
    print("\n[6] 界面与配置接线")
    tpl = os.path.join(BASE, "app", "templates")
    src = {
        "group_form": open(os.path.join(tpl, "group_form.html"), encoding="utf-8").read(),
        "dashboard": open(os.path.join(tpl, "dashboard.html"), encoding="utf-8").read(),
    }
    check("账号组表单有组带宽输入框", 'name="group_max_kbps"' in src["group_form"])
    check("组带宽有说明文字", "共享这一份带宽" in src["group_form"])

    check("总览有限速与队列卡片", 'id="throttle-info"' in src["dashboard"])
    check("卡片由 THROTTLE_INFO 控制显隐", "{% if THROTTLE_INFO %}" in src["dashboard"])
    check("卡片展示限速池与排队", "限速池" in src["dashboard"] and "并发排队" in src["dashboard"])

    factory = open(os.path.join(BASE, "app", "web", "factory.py"), encoding="utf-8").read()
    check("工厂注入 THROTTLE_INFO", "THROTTLE_INFO" in factory)
    check("只在总览页统计", 'request.endpoint == "dashboard"' in factory)
    check("工厂引入了 sched", "sched" in factory)

    keys = [i["key"] for i in __import__("app.settings_meta", fromlist=["ITEMS"]).ITEMS]
    check("设置页有排队等待项", "admission_wait_seconds" in keys)
    check("默认值为 5 秒", cfg_mod.DEFAULT_SETTINGS.get("admission_wait_seconds") == "5",
          cfg_mod.DEFAULT_SETTINGS.get("admission_wait_seconds"))

    sftp_app_src = open(os.path.join(BASE, "app", "sftp", "app.py"), encoding="utf-8").read()
    check("SFTP 登录走排队准入", "admission_wait_seconds" in sftp_app_src)
    ftp_src = open(os.path.join(BASE, "app", "ftp_server.py"), encoding="utf-8").read()
    check("FTP 登录走排队准入", "admission_wait_seconds" in ftp_src)
    check("FTP 会话带上组带宽", '"group_kbps"' in ftp_src)
    auth_src = open(os.path.join(BASE, "app", "sftp", "auth.py"), encoding="utf-8").read()
    check("SFTP 会话带上组带宽", '"group_kbps"' in auth_src)
    check("SFTP 传输使用共享限速器", "sched.throttle" in open(
        os.path.join(BASE, "app", "sftp", "handle.py"), encoding="utf-8").read())


def main():
    case_bucket()
    case_pool()
    case_throttle()
    case_admission()
    case_schema()
    case_wiring()
    print("\n2.0.1 限速与并发治理：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
