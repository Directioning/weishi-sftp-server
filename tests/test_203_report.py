# -*- coding: utf-8 -*-
"""2.0.3 审计与合规报表的用例。

覆盖四件事：
[1] 周期口径（周 / 月 / 季 / 年 / 自定义的起止日期，跨年与大小月边界）
[2] 统计口径（每条记录只归一类、总数 = 各类之和 + 未归类、失败数与按日趋势、
    高风险 IP 排序与事件构成）
[3] 导出与渲染（Excel 工作表齐全、HTML 内容与转义、PDF 缺浏览器时诚实失败）
[4] 投递与定时（无通道时明确报错、失败落死信、定时开关与日期去重、投递轨迹可读）
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="wft203_")
os.environ.setdefault("SFTP_DATA_DIR", _TMP)

from app import database as db  # noqa: E402
from app import report  # noqa: E402
from app.config import DATA_DIR, DEFAULT_SETTINGS  # noqa: E402

PASSED = 0
FAILED = 0


def check(name, cond, detail=""):
    global PASSED, FAILED
    if cond:
        PASSED += 1
        print(f"  [ok] {name}")
    else:
        FAILED += 1
        print(f"  [FAIL] {name}{('  ' + str(detail)) if detail else ''}")


def setup_db():
    db.init_db()


def wipe_audit():
    with db.connect() as con:
        con.execute("DELETE FROM audit_logs")
        con.commit()


def _insert(ts, event, username="u1", ip="10.0.0.1", path="/a.txt",
            detail="d", success=True):
    with db.connect() as con:
        con.execute(
            "INSERT INTO audit_logs (ts, event, username, ip, path, detail, success,"
            " prev_hash, row_hash, event_uid) VALUES (?,?,?,?,?,?,?,'','','')",
            (ts, event, username, ip, path, detail, 1 if success else 0))
        con.commit()


# ---------------------------------------------------------------- [1] 周期口径
print("\n[1] 周期口径")
today = date(2026, 12, 27)  # 周日
check("本周 = 周一→今天", report.period_range("week", today=today) == (date(2026, 12, 21), today),
      report.period_range("week", today=today))
check("本月 = 1 号→今天", report.period_range("month", today=today) == (date(2026, 12, 1), today))
check("本季度 = 10/1→今天",
      report.period_range("quarter", today=today) == (date(2026, 10, 1), today))
check("本年度 = 1/1→今天", report.period_range("year", today=today) == (date(2026, 1, 1), today))
check("季度边界（2 月属于 Q1）",
      report.period_range("quarter", today=date(2026, 2, 3)) == (date(2026, 1, 1), date(2026, 2, 3)))
check("季度边界（11 月属于 Q4）",
      report.period_range("quarter", today=date(2026, 11, 30)) == (date(2026, 10, 1), date(2026, 11, 30)))
check("自定义区间被识别",
      report.period_range("custom", start="2026-01-05", end="2026-01-09") ==
      (date(2026, 1, 5), date(2026, 1, 9)))
check("自定义区间起止颠倒会纠正",
      report.period_range("custom", start="2026-01-09", end="2026-01-05") ==
      (date(2026, 1, 5), date(2026, 1, 9)))
check("未知周期按本月处理",
      report.period_range("nonsense", today=today) == (date(2026, 12, 1), today))
check("周期中文名齐全", all(k in report.PERIOD_LABELS for k in
                            ["week", "month", "quarter", "year", "custom"]))

# ---------------------------------------------------------------- [2] 统计口径
print("\n[2] 统计口径")
setup_db()
wipe_audit()
d1, d2 = "2026-12-01 09:00:00", "2026-12-02 09:00:00"
_insert(d1, "login", "alice", "10.0.0.5", "/", "登录成功", True)
_insert(d1, "login_denied", "bob", "203.0.113.9", "/", "密码错误", False)
_insert(d1, "login_denied", "bob", "203.0.113.9", "/", "密码错误", False)
_insert(d1, "login_denied", "carol", "203.0.113.9", "/", "白名单外", False)
_insert(d1, "deny", "alice", "10.0.0.5", "/etc", "无写权限", False)
_insert(d1, "delete", "alice", "10.0.0.5", "/a.txt", "删除文件", True)
_insert(d1, "delete", "alice", "10.0.0.5", "/b.txt", "删除文件", True)
_insert(d1, "rmdir", "alice", "10.0.0.5", "/dir", "删除目录", True)
_insert(d2, "download", "dave", "10.0.0.8", "/big.iso", "下载 100 字节", True)
_insert(d2, "version_download", "admin", "127.0.0.1", "/v.txt", "下载历史版本", True)
_insert(d2, "user_create", "admin", "127.0.0.1", "/", "新建账号 eve", True)
_insert(d2, "user_batch", "admin", "127.0.0.1", "/", "批量改 3 个账号", True)
_insert(d2, "ip_ban", "system", "203.0.113.9", "/", "封禁 10 分钟", False)
_insert(d2, "permanent_ban", "admin", "203.0.113.9", "/", "加入永久封禁池", False)
_insert(d2, "server_start", "system", "", "/", "服务启动", True)   # 未归类

rep = report.collect("custom", start="2026-12-01", end="2026-12-02")
sizes = {c["key"]: c["total"] for c in rep["classes"]}
check("事件总数 = 15", rep["total"] == 15, rep["total"])
check("登录类 = 4", sizes["login"] == 4, sizes)
check("越权类 = 1", sizes["deny"] == 1)
check("删除类 = 3", sizes["delete"] == 3)
check("下载外发 = 2", sizes["download"] == 2)
check("账号变更 = 2", sizes["account"] == 2)
check("封禁类 = 2", sizes["ban"] == 2)
check("未归类 = 1（server_start）", rep["unclassified"] == 1, rep["unclassified"])
check("总数守恒：各类之和 + 未归类 = 总数",
      sum(sizes.values()) + rep["unclassified"] == rep["total"])
check("失败事件数 = 6", rep["failed"] == 6, rep["failed"])
check("高风险总数 = 10（越权1+删除3+下载2+账号2+封禁2）", rep["risk_total"] == 10, rep["risk_total"])
check("按日趋势 2 天", len(rep["daily"]) == 2, rep["daily"])
check("D1 事件数 = 8", rep["daily"][0]["total"] == 8, rep["daily"][0])
check("D2 事件数 = 7", rep["daily"][1]["total"] == 7, rep["daily"][1])
check("D1 失败数 = 4", rep["daily"][0]["failed"] == 4, rep["daily"][0])
top_ip = rep["top_failed_ips"][0]
check("失败 IP 第一名次数 = 5", top_ip["count"] == 5, top_ip)
check("失败 IP 第一名是 203.0.113.9", top_ip["ip"] == "203.0.113.9", top_ip)
check("失败 IP 事件构成含 login_denied 与 ip_ban",
      "login_denied" in top_ip["events"] and "ip_ban" in top_ip["events"], top_ip["events"])
check("失败 IP 只统计失败事件（10.0.0.8 不在内）",
      all(i["ip"] != "10.0.0.8" for i in rep["top_failed_ips"]))
check("活跃账号第一名 alice（5 次）",
      rep["top_users"][0]["name"] == "alice" and rep["top_users"][0]["count"] == 5,
      rep["top_users"][:2])
check("分类里带 top_users", any(c["top_users"] for c in rep["classes"]))
check("要点里含越权与登录失败",
      any("越权" in t for t in rep["highlights"]) and
      any("登录失败" in t for t in rep["highlights"]), rep["highlights"])
check("高风险明细只收高风险类",
      all(r["event"] not in ("login", "server_start") for r in rep["risky_rows"]), rep["risky_rows"][:3])
check("高风险明细按时间升序",
      [r["ts"] for r in rep["risky_rows"]] == sorted(r["ts"] for r in rep["risky_rows"]))
check("区间外事件不计入",
      report.collect("custom", start="2026-12-05", end="2026-12-06")["total"] == 0)
check("空区间也能给出 0 值分类",
      all(c["total"] == 0 for c in
          report.collect("custom", start="2026-12-05", end="2026-12-06")["classes"]))

# ---------------------------------------------------------------- [3] 导出与渲染
print("\n[3] 导出与渲染")
out = Path(_TMP) / "reports_t"
xlsx = report.to_xlsx(rep, out / "r.xlsx")
check("Excel 已生成", Path(xlsx).exists() and Path(xlsx).stat().st_size > 2000)
try:
    from openpyxl import load_workbook
    wb = load_workbook(xlsx)
    names = wb.sheetnames
    check("工作表齐全",
          all(n in names for n in
              ["概览", "分类统计", "按日趋势", "高风险明细", "失败登录 IP", "活跃账号"]), names)
    ws = wb["分类统计"]
    check("分类统计行数 = 1 表头 + 6 类", ws.max_row == 7, ws.max_row)
    overview = wb["概览"]
    check("概览页记录了事件总数 15",
          any(str(c.value) == "15" for row in overview.iter_rows() for c in row))
except ImportError:
    check("openpyxl 可用（Excel 断言跳过）", False, "openpyxl 未安装")

html_path = report.to_html(rep, out / "r.html")
html_text = Path(html_path).read_text(encoding="utf-8")
check("HTML 含标题与周期", "审计与合规报表" in html_text and "2026-12-01" in html_text)
check("HTML 含六类名称", all(c["label"] in html_text for c in rep["classes"]))
check("HTML 含失败 IP", "203.0.113.9" in html_text)
check("HTML 是可打印 A4", "@page" in html_text and "A4" in html_text)
check("HTML 不含未转义脚本", "<script" not in html_text.lower())
_insert("2026-12-02 10:00:00", "deny", "<x>", "1.1.1.1", "/p", "<script>alert(1)</script>", False)
esc_rep = report.collect("custom", start="2026-12-02", end="2026-12-02")
esc_html = Path(report.to_html(esc_rep, out / "esc.html")).read_text(encoding="utf-8")
check("详情里的尖括号被转义", "&lt;script&gt;" in esc_html and "<script>alert" not in esc_html)

ok_pdf, msg_pdf = report.render_pdf(out / "does-not-exist.html", out / "x.pdf")
check("HTML 缺失或没有浏览器时 PDF 优雅失败",
      ok_pdf is False and len(msg_pdf) > 8
      and any(k in msg_pdf for k in ("不存在", "Edge", "Chrome", "失败")), msg_pdf)

gen = report.generate("custom", start="2026-12-01", end="2026-12-02", out_dir=out)
check("generate 返回 ok", gen["ok"] is True, gen.get("errors"))
check("generate 至少产出 Excel 与 HTML",
      any(f.endswith(".xlsx") for f in gen["files"]) and
      any(f.endswith(".html") for f in gen["files"]), gen["files"])
check("generate 生成的报表名含区间", gen["name"] == "审计报表-2026-12-01_2026-12-02", gen["name"])
with db.connect() as _con:
    _events = [row[0] for row in _con.execute("SELECT event FROM audit_logs").fetchall()]
check("生成动作写了审计 report_generate", "report_generate" in _events, _events[-3:])

# ---------------------------------------------------------------- [4] 投递与定时
print("\n[4] 投递与定时")
db.set_settings({"alert_webhook_url": "", "alert_smtp_host": "", "alert_smtp_to": ""})
# 投递与列表都按「数据目录下的报表目录」工作，所以这里生成到默认位置
gen_dir = report.generate("custom", start="2026-12-01", end="2026-12-02",
                          out_dir=report.report_dir(), make_pdf=False)
check("默认目录也生成成功", gen_dir["ok"] is True, gen_dir.get("errors"))
sent = report.deliver(gen_dir["name"])
check("没有通道时投递失败", sent["ok"] is False, sent)
check("失败原因写明未配置通道",
      any("未投递" in e or "未配置" in e for e in sent["errors"]), sent["errors"])
_dead = Path(DATA_DIR) / "report_dead_letter.jsonl"
check("失败写进死信", _dead.exists(), str(_dead))
trail = report.deliveries(5)
check("投递轨迹可读且最新在前", bool(trail) and trail[0]["name"] == gen_dir["name"], trail[:1])
check("轨迹里 ok 为假", trail[0]["ok"] is False)

listed = report.list_reports()
check("list_reports 能找到刚生成的报表",
      any(i["name"] == gen_dir["name"] for i in listed), [i["name"] for i in listed])
check("list 项里有 xlsx 与 html",
      any(set(i["files"]) >= {"xlsx", "html"} for i in listed if i["name"] == gen_dir["name"]))
check("delete_report 删除文件", report.delete_report(gen_dir["name"]) >= 2)
check("删除后列表里消失",
      all(i["name"] != gen_dir["name"] for i in report.list_reports()))

db.set_settings({"report_schedule_enabled": "1", "report_schedule_period": "month",
                 "report_schedule_day": "27", "report_schedule_last": ""})
state = report.schedule_state(today=date(2026, 12, 27))
check("定时开关与生成日生效", state["enabled"] and state["day"] == 27 and state["due"], state)
check("非生成日不 due",
      report.schedule_state(today=date(2026, 12, 26))["due"] is False)
db.set_settings({"report_schedule_last": "2026-12-27"})
check("同一天已生成则不再 due",
      report.schedule_state(today=date(2026, 12, 27))["due"] is False)
db.set_settings({"report_schedule_enabled": "0", "report_schedule_last": ""})
check("关闭后 due 为假", report.schedule_state(today=date(2026, 12, 27))["due"] is False)
skipped = report.run_scheduled()
check("未启用时 run_scheduled 跳过", skipped.get("skipped") is True, skipped)
forced = report.run_scheduled(force=True)
check("force 能强制生成", forced.get("ok") is True, forced.get("errors"))
check("强制生成后记下日期标记",
      db.get_setting("report_schedule_last", "") == date.today().strftime("%Y-%m-%d"))

summary = report.summary()
check("summary 结构齐全",
      {"count", "latest", "latest_at", "schedule", "dir"} <= set(summary), summary.keys())
check("summary.schedule 带 due 字段", "due" in summary["schedule"])

# 配置项与模板字段
check("DEFAULT_SETTINGS 含报表配置",
      all(k in DEFAULT_SETTINGS for k in
          ["report_dir", "report_schedule_enabled", "report_schedule_period",
           "report_schedule_day"]))
settings_html = (ROOT / "app" / "templates" / "settings.html").read_text(encoding="utf-8")
for key in ["report_dir", "report_schedule_enabled", "report_schedule_period",
            "report_schedule_day"]:
    check(f"设置页有 {key} 字段", f'name="{key}"' in settings_html)
reports_html = (ROOT / "app" / "templates" / "reports.html").read_text(encoding="utf-8")
check("报表页有生成 / 下载 / 投递 / 删除入口",
      "reports_generate" in reports_html and "reports_download" in reports_html
      and "reports_deliver" in reports_html and "reports_delete" in reports_html)
base_html = (ROOT / "app" / "templates" / "base.html").read_text(encoding="utf-8")
check("导航有审计报表入口", "reports_page" in base_html)
routes_init = (ROOT / "app" / "web" / "routes" / "__init__.py").read_text(encoding="utf-8")
check("路由模块已登记 reports", "reports" in routes_init)
runtime_src = (ROOT / "app" / "runtime.py").read_text(encoding="utf-8")
check("维护循环含 scheduled_report", "scheduled_report" in runtime_src)
run_src = (ROOT / "run.py").read_text(encoding="utf-8")
check("命令行有 --report", '"--report"' in run_src and "--report-deliver" in run_src)
ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
check("CI 登记 2.0.3 用例", "test_203_report.py" in ci)

print(f"\n2.0.3 审计与合规报表：通过 {PASSED} 项，失败 {FAILED} 项")
sys.exit(0 if FAILED == 0 else 1)
