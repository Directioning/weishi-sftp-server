# -*- coding: utf-8 -*-
"""2.1.42 测试：webhook 审计脱敏 + 容量扫描健康口径。

覆盖：
1. 设置页审计卡里 URL 类配置只留 host + 末 4 位，path / query 不出现
   （Muse 2.1.35 尾巴 #3：钉钉 / 企业微信机器人的 key 就在 URL 上）；
2. 密钥类配置仍是「已配置（不显示明文）」，非 URL 值照原样显示；
3. 容量扫描记账：命中 / 重扫 / 未扫完 / 出错分别计数，命中率与退化提示算得对；
4. 健康日报把这个口径收进 capacity_scan，并把退化提示写进 warnings。
运行：python tests/test_2142_masking.py
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2142-mask-"))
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


from app import dailyreport, settings_meta, storage  # noqa: E402

# ------------------------------------------------------------------- [1]
print("\n[1] webhook 地址审计卡只留 host + 末 4 位")
URL = "https://oapi.dingtalk.com/robot/send?access_token=deadbeefcafe1234567890abcdef"
shown = settings_meta.url_display(URL)
check("显示里有 host", "oapi.dingtalk.com" in shown, shown)
check("不出现 path（robot/send）", "robot/send" not in shown, shown)
check("不出现 query 名 access_token", "access_token" not in shown, shown)
check("不出现 token 明文", "deadbeefcafe" not in shown, shown)
check("保留末尾 4 位（URL 结尾是 abcdef → cdef）",
      "末尾 4 位" in shown and shown.endswith("cdef）"), shown)
check("保留 https 协议头", shown.startswith("https://"), shown)
check("显示里说明了「路径与参数已隐去」", "隐去" in shown, shown)

shown2 = settings_meta.url_display("http://127.0.0.1:9000/hook/abc123")
check("自建接口同样只留 host:port", "127.0.0.1:9000" in shown2 and "hook" not in shown2, shown2)

check("空值仍是（空）", settings_meta._display("alert_webhook_url", "") == "（空）",
      settings_meta._display("alert_webhook_url", ""))
check("过短值（不足 4 位）不硬凑末 4 位",
      "末尾 4 位" not in settings_meta.url_display("abc")
      and "地址过短" in settings_meta.url_display("abc"), settings_meta.url_display("abc"))


# ------------------------------------------------------------------- [2]
print("\n[2] 密钥类与非 URL 值维持原口径")
check("签名密钥仍只说配没配",
      settings_meta._display("alert_webhook_secret", "s3cret-value")
      == "已配置（不显示明文，共 12 字符）",
      settings_meta._display("alert_webhook_secret", "s3cret-value"))
check("SMTP 主机这种非 URL 值照原样显示",
      settings_meta._display("alert_smtp_host", "smtp.exmail.qq.com") == "smtp.exmail.qq.com",
      settings_meta._display("alert_smtp_host", "smtp.exmail.qq.com"))

values = {"alert_webhook_url": URL, "alert_webhook_secret": "abcdefghij",
          "alert_smtp_host": "smtp.exmail.qq.com"}
rows = settings_meta.audit_rows(values, {"alert_webhook_url": URL})
row = [r for r in rows if r["key"] == "alert_webhook_url"][0]
check("审计卡的 current_text 也脱敏", "access_token" not in row["current_text"]
      and "oapi.dingtalk.com" in row["current_text"], row["current_text"])
check("审计卡里被改过的项照样标「已改（非默认）」", row["changed"] is True
      and row["source"] == "changed", row["source_text"])
secret_row = [r for r in rows if r["key"] == "alert_webhook_secret"][0]
check("密钥项在审计卡里也不出明文", "abcdefghij" not in secret_row["current_text"],
      secret_row["current_text"])


# ------------------------------------------------------------------- [3]
print("\n[3] 容量扫描记账：命中 / 重扫 / 未扫完 / 出错")
storage.reset_for_tests()
root = str(TMP / "scanroot")
os.makedirs(os.path.join(root, "sub"), exist_ok=True)
Path(root, "a.bin").write_bytes(b"x" * 100)
Path(root, "sub", "b.bin").write_bytes(b"y" * 200)

info = storage.usage(root)
check("第一次请求是重扫", storage.scan_stats()["requests"] == 1
      and storage.scan_stats()["misses"] == 1, str(storage.scan_stats()))
check("扫完给出完整字节数", info["bytes"] == 300 and info["complete"] is True, str(info))
stats_one = storage.scan_stats()
check("命中率 0%（1 次请求 0 次命中）", stats_one["hit_rate"] == 0.0, str(stats_one["hit_rate"]))

storage.usage(root)
stats_two = storage.scan_stats()
check("第二次落在 30 秒内算命中", stats_two["hits"] == 1 and stats_two["requests"] == 2,
      str(stats_two))
check("命中率按 requests 算（50.0%）", stats_two["hit_rate"] == 50.0, str(stats_two["hit_rate"]))
check("命中不必重扫（misses 仍是 1）", stats_two["misses"] == 1, str(stats_two["misses"]))
check("hit_text 写出次数与百分比", "2 次请求中 1 次命中缓存" in stats_two["hit_text"],
      stats_two["hit_text"])

storage.reset_scan_stats()
check("只清记账不动缓存：紧接着再取仍是命中",
      storage.usage(root)["bytes"] == 300 and storage.scan_stats()["hits"] == 1,
      str(storage.scan_stats()))

# 预算极小 → 扫不完，计 incomplete 并给退化提示
storage.reset_for_tests()
os.makedirs(os.path.join(root, "many"), exist_ok=True)
for i in range(600):
    Path(root, "many", "f%03d.bin" % i).write_bytes(b"z" * 10)
partial = storage.usage(root, budget=0.001)
check("预算极小必然 incomplete", partial["complete"] is False, str(partial))
check("incomplete 计入记账", storage.scan_stats()["incomplete"] >= 1,
      str(storage.scan_stats()))

# 4 次重扫里至少半数没扫完 → 退化
storage.reset_for_tests()
for _ in range(5):
    storage.usage(root, budget=0.001)
    storage.invalidate(root)
degraded = storage.scan_stats()
check("4 次以上重扫且多数未扫完 → degraded", degraded["degraded"] is True, str(degraded))
check("退化提示讲清后果与建议", "保守口径" in degraded["hint"] and "拆到不同账号组" in degraded["hint"],
      degraded["hint"])

# 出错路径
storage.reset_for_tests()
storage._scan_bump("errors")
with storage._scan_stats_lock:
    storage._last_scan_error["text"] = "OSError: 拒绝访问"
    storage._last_scan_error["at"] = 1.0
err = storage.scan_stats()
check("出错立刻算 degraded", err["degraded"] is True, str(err))
check("提示带最近一次错误原文", "拒绝访问" in err["hint"], err["hint"])
storage.reset_for_tests()
check("重置后回到干净状态", storage.scan_stats()["requests"] == 0
      and storage.scan_stats()["degraded"] is False, str(storage.scan_stats()))


# ------------------------------------------------------------------- [4]
print("\n[4] 健康日报收进 capacity_scan 并把退化写进 warnings")
scan = dailyreport._capacity_scan()
check("日报里的 capacity_scan 有 available", scan.get("available") is True, str(scan)[:120])
check("字段与 storage 口径一致", scan.get("requests") == storage.scan_stats()["requests"],
      "%s / %s" % (scan.get("requests"), storage.scan_stats()["requests"]))

storage.reset_for_tests()
storage._scan_bump("errors")
with storage._scan_stats_lock:
    storage._last_scan_error["text"] = "PermissionError: 目录被占用"
    storage._last_scan_error["at"] = 1.0
report = dailyreport.collect()
check("退化提示进了 warnings", any("容量扫描" in w for w in report["warnings"]),
      str(report["warnings"])[:160])
check("日报里 degraded 标记为真", report["capacity_scan"]["degraded"] is True,
      str(report["capacity_scan"])[:120])
check("退化时 ok 变 False", report["ok"] is False, str(report["ok"]))
storage.reset_for_tests()

print("\n---- 2.1.42 用例：%d 项通过 / %d 项失败 ----" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)
