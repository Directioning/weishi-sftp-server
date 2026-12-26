"""来源地域过滤与连接日志降噪测试（独立数据目录，不触碰生产库）。"""
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEST_ROOT = ROOT / "tests" / "_tmp_geo"
if TEST_ROOT.exists():
    shutil.rmtree(TEST_ROOT, ignore_errors=True)
TEST_ROOT.mkdir(parents=True)
os.environ["SFTP_DATA_DIR"] = str(TEST_ROOT)

sys.path.insert(0, str(ROOT))

from app import database as db  # noqa: E402
from app import geo, netlog, policy  # noqa: E402

RESULTS = []


def check(name, expected, actual):
    ok = expected == actual
    RESULTS.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name} :: 期望={expected!r} 实际={actual!r}")


db.init_db()

# ---------------------------------------------------------------- 地域判定
gf = geo.get_filter()
gf.reload(force=True)
info = gf.describe()
check("内置列表已加载", True, info["cn_ranges"] > 5000)
check("列表无加载错误", "", info["error"])

check("中国大陆来源放行", (True, ""), gf.allowed("1.0.1.1"))
check("中国大陆来源放行（电信段）", True, gf.allowed("115.192.221.62")[0])
check("境外来源拒绝（保加利亚）", False, gf.allowed("79.124.40.174")[0])
check("境外来源拒绝（Google DNS）", False, gf.allowed("8.8.8.8")[0])
check("境外来源拒绝（法国 Linode）", False, gf.allowed("172.239.4.105")[0])
check("拒绝时给出原因", "来源不在允许地域（非中国大陆）", gf.allowed("8.8.8.8")[1])
check("私网永远放行", True, gf.allowed("192.168.0.10")[0])
check("回环永远放行", True, gf.allowed("127.0.0.1")[0])
check("非法 IP 不阻断", True, gf.allowed("not-an-ip")[0])

# 额外放行文件：数据目录 geo_allow.txt
extra = Path(TEST_ROOT) / "geo_allow.txt"
extra.write_text("# 海外分支\n79.124.40.0/24\n115.192.221.62/32\n", encoding="utf-8")
gf.reload(force=True)
check("额外放行文件生效", True, gf.allowed("79.124.40.174")[0])
check("额外放行不影响其他境外段", False, gf.allowed("8.8.8.8")[0])
extra.unlink()
gf.reload(force=True)
check("移除额外文件后恢复拒绝", False, gf.allowed("79.124.40.174")[0])

# ---------------------------------------------------------------- 白名单模式
extra.write_text("79.124.40.0/24\n115.192.221.62/32\n", encoding="utf-8")
gf.reload(force=True)
check("白名单模式放行列出的网段", True, gf.allowed("79.124.40.174", "ip")[0])
check("白名单模式放行单个 IP", True, gf.allowed("115.192.221.62", "ip")[0])
check("白名单模式拒绝国内但未列出的来源", False, gf.allowed("1.0.1.1", "ip")[0])
check("白名单模式拒绝境外未列出来源", False, gf.allowed("8.8.8.8", "ip")[0])
check("白名单模式原因可读", True, "来源不在白名单 geo_allow.txt 内" in gf.allowed("8.8.8.8", "ip")[1])
check("白名单模式私网仍放行", True, gf.allowed("192.168.0.10", "ip")[0])
check("不限制模式忽略列表", True, gf.allowed("8.8.8.8", "off")[0])
extra.unlink()
gf.reload(force=True)
check("白名单为空时公网全部拒绝", False, gf.allowed("1.0.1.1", "ip")[0])
check("白名单为空时私网仍可用", True, gf.allowed("192.168.0.10", "ip")[0])

# ---------------------------------------------------------------- 策略快照
defaults = policy.net()
check("默认不启用地域限制", "off", defaults["geo_mode"])
check("默认连接记录为汇总", "summary", defaults["log_connect"])
check("默认地域拒绝记录为汇总", "summary", defaults["geo_log_policy"])

db.set_settings({"geo_mode": "cn", "log_connect": "off", "geo_log_policy": "all"})
policy.reset()
now = policy.net()
check("设置后可读到 cn", "cn", now["geo_mode"])
check("设置后可读到 off", "off", now["log_connect"])
check("设置后可读到 all", "all", now["geo_log_policy"])

db.set_settings({"geo_mode": "bogus", "log_connect": "bogus"})
policy.reset()
guarded = policy.net()
check("非法值回落 off", "off", guarded["geo_mode"])
check("非法值回落 summary", "summary", guarded["log_connect"])

# ---------------------------------------------------------------- 连接降噪
db.clear_audit_logs()
netlog.reset()

netlog.note("connect", "8.8.8.8", "off", "FTP 连接建立")
db.flush_audit()
check("策略 off 不记录", 0, db.list_logs(page=1, per_page=50)[1])

netlog.note("connect", "8.8.8.8", "all", "FTP 连接建立")
db.flush_audit()
check("策略 all 逐条记录", 1, db.list_logs(page=1, per_page=50)[1])

db.clear_audit_logs()
netlog.reset()
for _ in range(3):
    netlog.note("connect", "8.8.8.8", "summary", "FTP 连接建立")
db.flush_audit()
items, total = db.list_logs(page=1, per_page=50)
check("汇总模式同一窗口只留原始记录", 1, total)
check("原始记录事件为 connect", "connect", items[0]["event"])

# 模拟窗口翻页：把桶时间往前拨一小时
with netlog._lock:
    netlog._buckets[("connect", "8.8.8.8")]["start"] -= netlog.WINDOW_SEC + 1
netlog.note("connect", "8.8.8.8", "summary", "FTP 连接建立")
db.flush_audit()
items, total = db.list_logs(page=1, per_page=50)
events = [row["event"] for row in items]
check("翻页后写入汇总记录", True, "connect_summary" in events)
summary = next(row for row in items if row["event"] == "connect_summary")
check("汇总里包含次数", True, "3 次" in summary["detail"])

# flush_all 结算未翻页的桶
db.clear_audit_logs()
netlog.reset()
netlog.note("geo_block", "8.8.8.8", "summary", "来源地域限制")
netlog.note("geo_block", "8.8.8.8", "summary", "来源地域限制")
netlog.flush_all()
db.flush_audit()
items, total = db.list_logs(page=1, per_page=50)
check("flush 后写入地域拒绝汇总", True, any(r["event"] == "geo_block_summary" for r in items))

# 地域拒绝走 netlog 时详情可带端口信息
db.clear_audit_logs()
netlog.reset()
netlog.note("geo_block", "1.2.3.4", "all", "来源地域限制：非中国大陆（FTP）")
db.flush_audit()
items, _ = db.list_logs(page=1, per_page=10)
check("地域拒绝详情保留上下文", True, "（FTP）" in items[0]["detail"])

print()
passed = sum(1 for r in RESULTS if r)
print(f"地域与降噪测试完成：{passed} 通过 / {len(RESULTS) - passed} 失败 / 共 {len(RESULTS)} 项")
sys.exit(0 if passed == len(RESULTS) else 1)
