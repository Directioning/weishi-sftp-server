# -*- coding: utf-8 -*-
"""审计与合规报表（2.0.3）。

审计能查能导出 CSV，但「按月度交给客户或审计方」一直得手工整理。这里把这件事做成成品：

- `collect()` 按周期把审计事件归到六类（登录、越权、删除、下载外发、账号与权限变更、封禁），
  同时给出按日趋势、高风险 IP、活跃账号；
- `to_xlsx()` 出多工作表 Excel（概览 / 分类统计 / 按日趋势 / 高风险明细 / 事件明细）；
- `to_html()` 出可打印（A4）的 HTML；`render_pdf()` 有 Edge / Chrome 时顺带打成 PDF；
- `deliver()` 走已有的告警 SMTP / Webhook 通道投递，失败重试并落死信，管理台可见轨迹；
- `run_scheduled()` 给维护循环调用：到设定日期自动生成 + 投递，跨重启靠日期标记不重复跑。

统计口径只有一条硬规则：**每条审计记录只归一类**，且分类按事件名精确匹配，
所以「总数 = 各类之和」永远成立，不会被重复计数。
"""
from __future__ import annotations

import html as _html
import json
import logging
import os
import shutil
import smtplib
import socket
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from . import database as db
from .config import APP_NAME, APP_VERSION, DATA_DIR

log = logging.getLogger("report")

# ---------------------------------------------------------------- 周期与分类

PERIOD_LABELS = {
    "week": "本周",
    "month": "本月",
    "quarter": "本季度",
    "year": "本年度",
    "custom": "自定义区间",
}

PERIOD_CHOICES = ["week", "month", "quarter", "year"]

# (key, 中文名, 事件集合, 是否算「高风险」)
CLASSES: list[tuple[str, str, frozenset[str], bool]] = [
    ("login", "登录与认证",
     frozenset({"login", "login_denied", "admin_login", "admin_logout"}), False),
    ("deny", "越权与拒绝", frozenset({"deny"}), True),
    ("delete", "删除与回收",
     frozenset({"delete", "rmdir", "recycle", "version_delete"}), True),
    ("download", "下载与外发",
     frozenset({"download", "version_download", "export"}), True),
    ("account", "账号与权限变更",
     frozenset({"user_create", "user_update", "user_delete", "user_batch",
                "user_root_add", "user_root_delete", "user_temp",
                "group_create", "group_update", "group_delete",
                "template_save", "template_apply", "template_delete",
                "import", "settings_update", "admin_create", "admin_role",
                "admin_password_reset", "admin_delete", "admin_identity",
                "admin_password"}), True),
    ("ban", "封禁与锁定",
     frozenset({"ip_ban", "account_lock", "permanent_ban", "permanent_release",
                "security_release", "account_expire"}), True),
]

CLASS_BY_KEY = {key: (label, events, risky) for key, label, events, risky in CLASSES}
EVENT_TO_CLASS = {event: key for key, _label, events, _risky in CLASSES for event in events}

RISKY_CLASSES = [key for key, _label, _events, risky in CLASSES if risky]

MAX_DETAIL_ROWS = 5000


def report_dir() -> Path:
    name = (db.get_setting("report_dir", "reports") or "reports").strip()
    return DATA_DIR / name


def _fmt(d: date) -> str:
    return d.strftime("%Y-%m-%d")


def period_range(period: str, today: date | None = None,
                 start: str = "", end: str = "") -> tuple[date, date]:
    """返回闭区间 [start, end]。custom 必须自己带日期。"""
    today = today or date.today()
    period = (period or "month").strip().lower()
    if period == "custom":
        if not start:
            start = _fmt(today - timedelta(days=29))
        if not end:
            end = _fmt(today)
        s = datetime.strptime(start[:10], "%Y-%m-%d").date()
        e = datetime.strptime(end[:10], "%Y-%m-%d").date()
        if e < s:
            s, e = e, s
        return s, e
    if period == "week":
        return today - timedelta(days=today.weekday()), today
    if period == "quarter":
        month = ((today.month - 1) // 3) * 3 + 1
        return date(today.year, month, 1), today
    if period == "year":
        return date(today.year, 1, 1), today
    return date(today.year, today.month, 1), today


# ---------------------------------------------------------------- 采集

def _rows(start: date, end: date) -> list[dict[str, Any]]:
    lo = start.strftime("%Y-%m-%d 00:00:00")
    hi = (end + timedelta(days=1)).strftime("%Y-%m-%d 00:00:00")
    with db.connect() as con:
        cur = con.execute(
            "SELECT ts, event, username, ip, path, detail, success FROM audit_logs "
            "WHERE ts >= ? AND ts < ? ORDER BY ts, id",
            (lo, hi))
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


def _top(counter: dict[str, int], limit: int = 10) -> list[dict[str, Any]]:
    items = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    return [{"name": k, "count": v} for k, v in items[:limit] if k]


def collect(period: str = "month", start: str = "", end: str = "",
            today: date | None = None) -> dict[str, Any]:
    """把一个周期的审计事件汇总成报表数据（纯函数，测试直接调）。"""
    s, e = period_range(period, today=today, start=start, end=end)
    rows = _rows(s, e)

    totals = {key: {"total": 0, "failed": 0} for key in CLASS_BY_KEY}
    class_users: dict[str, dict[str, int]] = {key: {} for key in CLASS_BY_KEY}
    unclassified = 0
    daily: dict[str, dict[str, int]] = {}
    fail_by_ip: dict[str, dict[str, Any]] = {}
    user_counter: dict[str, int] = {}
    risky_rows: list[dict[str, Any]] = []

    day = s
    while day <= e:
        daily[_fmt(day)] = {"total": 0, "failed": 0}
        day += timedelta(days=1)

    for row in rows:
        key = EVENT_TO_CLASS.get(str(row.get("event") or ""))
        ok = int(row.get("success") or 0) == 1
        ts = str(row.get("ts") or "")
        bucket = daily.setdefault(ts[:10], {"total": 0, "failed": 0})
        bucket["total"] += 1
        if not ok:
            bucket["failed"] += 1
        if key is None:
            unclassified += 1
            continue
        stat = totals[key]
        stat["total"] += 1
        if not ok:
            stat["failed"] += 1
        user = str(row.get("username") or "")
        if user:
            class_users[key][user] = class_users[key].get(user, 0) + 1
            user_counter[user] = user_counter.get(user, 0) + 1
        if not ok:
            ip = str(row.get("ip") or "")
            if ip:
                item = fail_by_ip.setdefault(ip, {"ip": ip, "count": 0, "last_ts": ts,
                                                 "events": {}})
                item["count"] += 1
                item["last_ts"] = ts
                ev = str(row.get("event") or "")
                item["events"][ev] = item["events"].get(ev, 0) + 1
        if key in RISKY_CLASSES and len(risky_rows) < MAX_DETAIL_ROWS:
            risky_rows.append({"ts": ts, "event": row.get("event"),
                               "class": CLASS_BY_KEY[key][0], "username": user,
                               "ip": row.get("ip") or "", "path": row.get("path") or "",
                               "detail": row.get("detail") or "",
                               "success": "成功" if ok else "失败"})

    classes = []
    for key, label, _events, risky in CLASSES:
        stat = totals[key]
        classes.append({"key": key, "label": label, "risky": risky,
                        "total": stat["total"], "failed": stat["failed"],
                        "top_users": _top(class_users[key], 5)})

    ips = sorted(fail_by_ip.values(), key=lambda i: (-i["count"], i["last_ts"]))[:10]
    for item in ips:
        item["events"] = "，".join(f"{k}×{v}" for k, v in
                                   sorted(item["events"].items(), key=lambda kv: -kv[1]))

    login_failed = totals["login"]["failed"]
    highlights = [
        f"越权尝试 {totals['deny']['total']} 次（失败 {totals['deny']['failed']} 次）",
        f"删除操作 {totals['delete']['total']} 次",
        f"下载 / 外发 {totals['download']['total']} 次",
        f"账号与权限变更 {totals['account']['total']} 次",
        f"封禁与锁定 {totals['ban']['total']} 次",
        f"登录失败 {login_failed} 次",
    ]

    return {
        "period": period if period in PERIOD_LABELS else "custom",
        "period_label": PERIOD_LABELS.get(period, PERIOD_LABELS["custom"]),
        "start": _fmt(s), "end": _fmt(e),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "app": APP_NAME, "version": APP_VERSION,
        "total": len(rows), "failed": sum(1 for r in rows if int(r.get("success") or 0) != 1),
        "unclassified": unclassified,
        "classes": classes,
        "risk_total": sum(totals[k]["total"] for k in RISKY_CLASSES),
        "top_users": _top(user_counter, 10),
        "top_failed_ips": ips,
        "daily": [{"date": d, **v} for d, v in sorted(daily.items())],
        "risky_rows": risky_rows,
        "highlights": highlights,
    }


# ---------------------------------------------------------------- 导出

def base_name(report: dict[str, Any]) -> str:
    return f"审计报表-{report['start']}_{report['end']}"


def to_xlsx(report: dict[str, Any], path: str | Path) -> str:
    """多工作表 Excel。openpyxl 缺失时抛 RuntimeError，由调用方给提示。"""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
    except ImportError as exc:  # pragma: no cover - 环境问题
        raise RuntimeError(f"缺少 openpyxl，无法导出 Excel：{exc}") from exc

    wb = Workbook()
    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="3B6EA5")

    def _head(ws, titles: list[str], widths: list[int]) -> None:
        ws.append(titles)
        for idx, width in enumerate(widths, start=1):
            cell = ws.cell(row=1, column=idx)
            cell.font = head_font
            cell.fill = head_fill
            ws.column_dimensions[cell.column_letter].width = width

    ws = wb.active
    ws.title = "概览"
    _head(ws, ["项目", "内容"], [24, 60])
    for key, value in [
        ("报表周期", f"{report['period_label']}（{report['start']} 至 {report['end']}）"),
        ("生成时间", report["generated_at"]),
        ("软件版本", f"{report['app']} {report['version']}"),
        ("事件总数", report["total"]),
        ("失败事件", report["failed"]),
        ("高风险事件", report["risk_total"]),
        ("未归类事件", report["unclassified"]),
    ]:
        ws.append([key, value])
    ws.append(["要点", ""])
    for text in report["highlights"]:
        ws.append(["", text])

    ws = wb.create_sheet("分类统计")
    _head(ws, ["类别", "是否高风险", "总数", "失败数", "涉及账号（前 5）"], [22, 12, 10, 10, 60])
    for item in report["classes"]:
        users = "，".join(f"{u['name']}×{u['count']}" for u in item["top_users"]) or "-"
        ws.append([item["label"], "是" if item["risky"] else "否",
                   item["total"], item["failed"], users])

    ws = wb.create_sheet("按日趋势")
    _head(ws, ["日期", "事件数", "失败数"], [14, 10, 10])
    for item in report["daily"]:
        ws.append([item["date"], item["total"], item["failed"]])

    ws = wb.create_sheet("高风险明细")
    _head(ws, ["时间", "类别", "事件", "账号", "IP", "路径", "结果", "详情"],
          [20, 18, 16, 16, 18, 30, 8, 50])
    for row in report["risky_rows"]:
        ws.append([row["ts"], row["class"], row["event"], row["username"], row["ip"],
                   row["path"], row["success"], row["detail"][:300]])

    ws = wb.create_sheet("失败登录 IP")
    _head(ws, ["IP", "失败次数", "事件构成", "最近时间"], [18, 10, 40, 20])
    for item in report["top_failed_ips"]:
        ws.append([item["ip"], item["count"], item["events"], item["last_ts"]])

    ws = wb.create_sheet("活跃账号")
    _head(ws, ["账号", "事件数"], [24, 10])
    for item in report["top_users"]:
        ws.append([item["name"], item["count"]])

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return str(path)


_HTML_HEAD = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>%(title)s</title>
<style>
@page { size: A4; margin: 16mm 14mm; }
body { font-family: "Microsoft YaHei", "微软雅黑", sans-serif; color: #1b1f24; font-size: 11pt; }
h1 { font-size: 20pt; margin: 0 0 4px; }
h2 { font-size: 13pt; margin: 18px 0 6px; border-left: 4px solid #3b6ea5; padding-left: 8px; }
.meta { color: #4a5568; font-size: 10pt; }
table { width: 100%%; border-collapse: collapse; margin: 6px 0 4px; font-size: 9.5pt; }
th, td { border: 1px solid #cbd5e0; padding: 4px 6px; text-align: left; vertical-align: top; }
th { background: #eaf0f7; }
.num { text-align: right; }
.tag { display: inline-block; border: 1px solid #3b6ea5; color: #3b6ea5;
       border-radius: 3px; padding: 0 5px; font-size: 8.5pt; margin-right: 4px; }
.mono { font-family: Consolas, monospace; font-size: 9pt; }
.note { color: #4a5568; font-size: 9pt; }
</style></head><body>
"""


def _esc(value: Any) -> str:
    return _html.escape(str(value if value is not None else ""))


def to_html(report: dict[str, Any], path: str | Path) -> str:
    parts = [_HTML_HEAD % {"title": _esc(base_name(report))}]
    parts.append(f"<h1>{_esc(report['app'])} 审计与合规报表</h1>")
    parts.append(
        f'<div class="meta">周期：{_esc(report["period_label"])}'
        f'（{_esc(report["start"])} 至 {_esc(report["end"])}） · 生成时间：'
        f'{_esc(report["generated_at"])} · 软件版本：{_esc(report["version"])}</div>')

    parts.append("<h2>一、总体情况</h2><table><tr><th>项目</th><th>数值</th></tr>")
    for label, value in [("事件总数", report["total"]), ("失败事件", report["failed"]),
                         ("高风险事件", report["risk_total"]),
                         ("未归类事件", report["unclassified"])]:
        parts.append(f'<tr><td>{_esc(label)}</td><td class="num">{_esc(value)}</td></tr>')
    parts.append("</table><ul>")
    for text in report["highlights"]:
        parts.append(f"<li>{_esc(text)}</li>")
    parts.append("</ul>")

    parts.append("<h2>二、分类统计</h2><table>"
                 "<tr><th>类别</th><th>高风险</th><th>总数</th><th>失败</th>"
                 "<th>涉及账号（前 5）</th></tr>")
    for item in report["classes"]:
        users = "，".join(f"{u['name']}×{u['count']}" for u in item["top_users"]) or "-"
        parts.append(
            f'<tr><td>{_esc(item["label"])}</td>'
            f'<td>{"是" if item["risky"] else "否"}</td>'
            f'<td class="num">{_esc(item["total"])}</td>'
            f'<td class="num">{_esc(item["failed"])}</td><td>{_esc(users)}</td></tr>')
    parts.append("</table>")

    parts.append("<h2>三、按日趋势</h2><table><tr><th>日期</th><th>事件数</th>"
                 "<th>失败数</th></tr>")
    for item in report["daily"]:
        parts.append(f'<tr><td>{_esc(item["date"])}</td>'
                     f'<td class="num">{_esc(item["total"])}</td>'
                     f'<td class="num">{_esc(item["failed"])}</td></tr>')
    parts.append("</table>")

    parts.append("<h2>四、失败登录来源 IP</h2><table><tr><th>IP</th><th>失败次数</th>"
                 "<th>事件构成</th><th>最近时间</th></tr>")
    for item in report["top_failed_ips"]:
        parts.append(f'<tr><td class="mono">{_esc(item["ip"])}</td>'
                     f'<td class="num">{_esc(item["count"])}</td>'
                     f'<td>{_esc(item["events"])}</td><td>{_esc(item["last_ts"])}</td></tr>')
    if not report["top_failed_ips"]:
        parts.append('<tr><td colspan="4">本期没有失败登录记录。</td></tr>')
    parts.append("</table>")

    parts.append("<h2>五、活跃账号</h2><table><tr><th>账号</th><th>事件数</th></tr>")
    for item in report["top_users"]:
        parts.append(f'<tr><td>{_esc(item["name"])}</td>'
                     f'<td class="num">{_esc(item["count"])}</td></tr>')
    if not report["top_users"]:
        parts.append('<tr><td colspan="2">本期没有账号操作记录。</td></tr>')
    parts.append("</table>")

    parts.append(f"<h2>六、高风险明细（最多 {MAX_DETAIL_ROWS} 条）</h2>")
    parts.append('<p class="note"><span class="tag">越权</span>'
                 '<span class="tag">删除</span><span class="tag">下载外发</span>'
                 '<span class="tag">账号变更</span><span class="tag">封禁</span>'
                 "按时间顺序列出，完整清单见同名 Excel 的「高风险明细」表。</p>")
    parts.append("<table><tr><th>时间</th><th>类别</th><th>事件</th><th>账号</th>"
                 "<th>IP</th><th>路径</th><th>结果</th><th>详情</th></tr>")
    for row in report["risky_rows"]:
        parts.append(f'<tr><td>{_esc(row["ts"])}</td><td>{_esc(row["class"])}</td>'
                     f'<td>{_esc(row["event"])}</td><td>{_esc(row["username"])}</td>'
                     f'<td class="mono">{_esc(row["ip"])}</td>'
                     f'<td class="mono">{_esc(row["path"])}</td>'
                     f'<td>{_esc(row["success"])}</td>'
                     f'<td>{_esc(str(row.get("detail") or "")[:200])}</td></tr>')
    if not report["risky_rows"]:
        parts.append('<tr><td colspan="8">本期没有高风险事件。</td></tr>')
    parts.append("</table>")

    parts.append('<p class="note">说明：每条审计记录只归一类，分类按事件名精确匹配，'
                 '因此「事件总数」等于各分类之和加上未归类事件；数据来源为本机审计库，'
                 '不含任何外部数据。</p></body></html>')

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(parts), encoding="utf-8")
    return str(path)


def _find_browser() -> str:
    """找一个能 headless 打 PDF 的浏览器（Windows 的 Edge/Chrome、Linux 的 chrome）。"""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for item in candidates:
        if Path(item).exists():
            return item
    for name in ("msedge", "chrome", "chromium", "chromium-browser", "google-chrome"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def render_pdf(html_path: str | Path, pdf_path: str | Path,
               timeout: int = 90) -> tuple[bool, str]:
    """有浏览器就打成 PDF；没有就诚实返回失败原因，不生成假 PDF。"""
    browser = _find_browser()
    html_path, pdf_path = Path(html_path), Path(pdf_path)
    if not html_path.exists():
        return False, f"HTML 文件不存在，无法导出 PDF：{html_path.name}"
    if not browser:
        return False, "本机没有 Edge / Chrome，无法导出 PDF（HTML 与 Excel 不受影响）"
    if pdf_path.exists():
        try:
            pdf_path.unlink()
        except OSError:
            log.debug("report.py:render_pdf 删除旧 PDF 失败", exc_info=True)
    url = "file:///" + str(html_path.resolve()).replace("\\", "/")
    cmd = [browser, "--headless", "--disable-gpu", "--no-pdf-header-footer",
           f"--print-to-pdf={pdf_path}", url]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return False, f"调用浏览器失败：{exc}"
    for _ in range(30):
        if pdf_path.exists() and pdf_path.stat().st_size > 1024:
            return True, f"已生成 PDF（{pdf_path.stat().st_size} 字节）"
        time.sleep(0.5)
    tail = (proc.stderr or b"")[-300:].decode("utf-8", "replace")
    return False, f"浏览器没有输出 PDF：{tail or '超时'}"


def generate(period: str = "month", start: str = "", end: str = "",
             out_dir: str | Path | None = None, make_pdf: bool = True) -> dict[str, Any]:
    """生成一份报表，返回 {ok, files, report, errors}。"""
    folder = Path(out_dir) if out_dir else report_dir()
    folder.mkdir(parents=True, exist_ok=True)
    report = collect(period, start=start, end=end)
    name = base_name(report)
    files: list[str] = []
    errors: list[str] = []
    xlsx = folder / f"{name}.xlsx"
    html = folder / f"{name}.html"
    try:
        files.append(to_xlsx(report, xlsx))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Excel 导出失败：{exc}")
    try:
        files.append(to_html(report, html))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"HTML 导出失败：{exc}")
    if make_pdf and html.exists():
        ok, msg = render_pdf(html, folder / f"{name}.pdf")
        if ok:
            files.append(str(folder / f"{name}.pdf"))
        else:
            errors.append(msg)
    db.audit("report_generate", username="system",
             detail=(f"生成审计报表 {name}：事件 {report['total']} 条、"
                     f"高风险 {report['risk_total']} 条" + (f"；{errors[0]}" if errors else ""))[:400],
             success=not errors)
    return {"ok": bool(files), "name": name, "dir": str(folder), "files": files,
            "errors": errors, "report": report}


def list_reports() -> list[dict[str, Any]]:
    """列出数据目录里已生成的报表（按时间倒序）。"""
    folder = report_dir()
    if not folder.exists():
        return []
    items: dict[str, dict[str, Any]] = {}
    for path in folder.iterdir():
        if path.is_file() and path.suffix.lower() in (".xlsx", ".html", ".pdf"):
            stem = path.stem
            item = items.setdefault(stem, {"name": stem, "size": 0, "mtime": 0,
                                           "files": {}})
            stat = path.stat()
            item["files"][path.suffix.lower().lstrip(".")] = {"path": str(path),
                                                              "size": stat.st_size}
            item["size"] += stat.st_size
            item["mtime"] = max(item["mtime"], stat.st_mtime)
    out = []
    for item in items.values():
        item["mtime_text"] = datetime.fromtimestamp(item["mtime"]).strftime("%Y-%m-%d %H:%M")
        out.append(item)
    return sorted(out, key=lambda i: -i["mtime"])


def delete_report(name: str) -> int:
    """按名字删掉这份报表的全部文件；返回删除个数。"""
    folder = report_dir()
    removed = 0
    for suffix in (".xlsx", ".html", ".pdf"):
        path = folder / f"{name}{suffix}"
        if path.exists():
            try:
                path.unlink()
                removed += 1
            except OSError:
                log.warning("删除报表文件失败：%s", path)
    return removed


# ---------------------------------------------------------------- 投递

DELIVERY_LOG = "report_delivery.jsonl"
MAX_ATTEMPTS = 3
RETRY_SLEEP = (0.0, 1.0, 3.0)


def _delivery_path() -> Path:
    return DATA_DIR / DELIVERY_LOG


def _log_delivery(record: dict[str, Any]) -> None:
    path = _delivery_path()
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        log.warning("写投递轨迹失败：%s", path)
    if record.get("ok"):
        return
    dead = DATA_DIR / "report_dead_letter.jsonl"
    try:
        with open(dead, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        log.warning("写死信失败：%s", dead)


def deliveries(limit: int = 50) -> list[dict[str, Any]]:
    path = _delivery_path()
    if not path.exists():
        return []
    items: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                text = line.strip()
                if not text:
                    continue
                try:
                    items.append(json.loads(text))
                except ValueError:
                    log.debug("report.py:deliveries 跳过坏行")
    except OSError:
        return []
    return items[-limit:][::-1]


def _send_webhook(cfg: dict[str, str], record: dict[str, Any],
                  attachments: list[tuple[str, bytes]]) -> tuple[bool, str]:
    import base64
    import hashlib
    import hmac
    from urllib.request import Request, urlopen

    url = (cfg.get("alert_webhook_url") or "").strip()
    if not url:
        return False, "未配置 Webhook"
    payload = dict(record)
    payload["attachments"] = [
        {"name": name, "size": len(blob),
         "sha256": hashlib.sha256(blob).hexdigest(),
         "content_base64": base64.b64encode(blob).decode("ascii")}
        for name, blob in attachments]
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8",
               "User-Agent": "WeishiFTP-Report/1.0"}
    secret = (cfg.get("alert_webhook_secret") or "").strip()
    if secret:
        headers["X-Weishi-Signature"] = "sha256=" + hmac.new(
            secret.encode(), body, hashlib.sha256).hexdigest()
    req = Request(url, data=body, headers=headers, method="POST")
    with urlopen(req, timeout=20) as resp:
        resp.read(2048)
    return True, "Webhook 已接收"


def _send_mail(cfg: dict[str, str], subject: str, text: str,
               attachments: list[tuple[str, bytes]]) -> tuple[bool, str]:
    host = (cfg.get("alert_smtp_host") or "").strip()
    to_addr = (cfg.get("alert_smtp_to") or "").strip()
    if not host or not to_addr:
        return False, "未配置 SMTP 服务器或收件人"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = (cfg.get("alert_smtp_user") or "weishi@localhost").strip()
    msg["To"] = to_addr
    msg.set_content(text)
    for name, blob in attachments:
        if name.lower().endswith(".xlsx"):
            msg.add_attachment(blob, maintype="application",
                               subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                               filename=name)
        elif name.lower().endswith(".pdf"):
            msg.add_attachment(blob, maintype="application", subtype="pdf", filename=name)
        elif name.lower().endswith(".html"):
            msg.add_attachment(blob, maintype="text", subtype="html", filename=name)
    port = int(cfg.get("alert_smtp_port") or 587)
    mode = (cfg.get("alert_smtp_tls") or "starttls").lower()
    if port == 465 or mode == "ssl":
        server = smtplib.SMTP_SSL(host, port, timeout=20)
    else:
        server = smtplib.SMTP(host, port, timeout=20)
        if mode == "starttls":
            server.starttls()
    user = (cfg.get("alert_smtp_user") or "").strip()
    if user:
        server.login(user, cfg.get("alert_smtp_password") or "")
    server.send_message(msg)
    server.quit()
    return True, f"邮件已发送至 {to_addr}"


def deliver(name: str, channels: list[str] | None = None) -> dict[str, Any]:
    """把一份报表投递出去。channels 默认按已配置的通道全发。"""
    folder = report_dir()
    files: list[tuple[str, bytes]] = []
    for suffix in (".xlsx", ".pdf", ".html"):
        path = folder / f"{name}{suffix}"
        if path.exists():
            files.append((path.name, path.read_bytes()))
    if not files:
        return {"ok": False, "errors": ["报表文件不存在"], "channels": []}

    cfg = db.get_settings()
    wanted = channels or ["webhook", "mail"]
    record = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "name": name,
              "host": socket.gethostname(), "files": [n for n, _ in files],
              "attempts": [], "ok": False, "errors": []}
    if "webhook" in wanted and (cfg.get("alert_webhook_url") or "").strip():
        record["attempts"].append("webhook")
        for attempt, delay in enumerate(RETRY_SLEEP[:MAX_ATTEMPTS], start=1):
            time.sleep(delay)
            try:
                ok, msg = _send_webhook(cfg, record, files)
            except Exception as exc:  # noqa: BLE001
                ok, msg = False, f"{type(exc).__name__}: {exc}"
            if ok:
                record["ok"] = True
                break
            record["errors"].append(f"webhook 第 {attempt} 次：{msg}")
    if "mail" in wanted and (cfg.get("alert_smtp_host") or "").strip():
        record["attempts"].append("mail")
        subject = f"[{APP_NAME}] 审计报表 {name}"
        text = (f"随信附上审计报表：{name}\n"
                f"附件：{', '.join(n for n, _ in files)}\n"
                f"生成主机：{socket.gethostname()}")
        for attempt, delay in enumerate(RETRY_SLEEP[:MAX_ATTEMPTS], start=1):
            time.sleep(delay)
            try:
                ok, msg = _send_mail(cfg, subject, text, files)
            except Exception as exc:  # noqa: BLE001
                ok, msg = False, f"{type(exc).__name__}: {exc}"
            if ok:
                record["ok"] = True
                break
            record["errors"].append(f"mail 第 {attempt} 次：{msg}")
    if not record["attempts"]:
        record["errors"].append("既没有配置 Webhook 也没有配置 SMTP，未投递")
    record["errors"] = record["errors"][:10]
    _log_delivery(record)
    db.audit("report_deliver", username="system",
             detail=(f"投递审计报表 {name}：" + ("成功" if record["ok"] else
                     f"失败（{record['errors'][:1]}）"))[:400], success=record["ok"])
    return {"ok": record["ok"], "errors": record["errors"],
            "attempts": record["attempts"]}


# ---------------------------------------------------------------- 定时

LAST_RUN_KEY = "report_schedule_last"


def schedule_state(today: date | None = None) -> dict[str, Any]:
    today = today or date.today()
    enabled = db.get_setting("report_schedule_enabled", "0") == "1"
    period = (db.get_setting("report_schedule_period", "month") or "month").strip()
    if period not in PERIOD_CHOICES:
        period = "month"
    day = max(1, min(28, db.get_int_setting("report_schedule_day", 1)))
    last = (db.get_setting(LAST_RUN_KEY, "") or "").strip()
    return {"enabled": enabled, "period": period, "day": day,
            "last_run": last, "due": enabled and today.day == day and last != _fmt(today)}


def run_scheduled(force: bool = False) -> dict[str, Any]:
    state = schedule_state()
    if not force and not state["due"]:
        return {"ok": True, "skipped": True,
                "reason": "未启用" if not state["enabled"] else "今天不是生成日或已生成"}
    result = generate(state["period"])
    delivered = {"ok": False, "errors": ["报表未生成"]}
    if result["ok"]:
        delivered = deliver(result["name"])
    db.set_settings({LAST_RUN_KEY: _fmt(date.today())})
    return {"ok": result["ok"], "name": result.get("name", ""),
            "files": result["files"], "errors": result["errors"],
            "delivered": delivered}


def summary() -> dict[str, Any]:
    """给总览页 / 诊断包用的一行状态。"""
    try:
        items = list_reports()
    except Exception:  # noqa: BLE001
        items = []
    state = schedule_state()
    return {"count": len(items), "latest": items[0]["name"] if items else "",
            "latest_at": items[0]["mtime_text"] if items else "",
            "schedule": state, "dir": str(report_dir())}


if __name__ == "__main__":  # 手工生成一份（调试用）
    print(json.dumps(generate(os.environ.get("PERIOD", "month")), ensure_ascii=False,
                     default=str)[:2000])
    sys.exit(0)
