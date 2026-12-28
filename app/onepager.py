# -*- coding: utf-8 -*-
"""2.1.8 一张纸交出去就能看懂（日报与体检结论合并导出）。

2.1.3 的日报只在本机页面和 JSON 里，2.1.7 导出的是「这段时间稳不稳」的多页证据。
真正需要「打印出来贴墙上 / 发给同事」的时候，最省事的是一页：最近 7 天日报结论 +
最近一次体检 + 最近一次备份验真，一屏排完。

三件事：

1. **一页排完**：Markdown 版控制在一屏；HTML 版带 A4 打印样式，浏览器「打印成 PDF」即得单页；
2. **默认脱敏**：只留日期、计数、结论，不含账号名、文件名与内网路径；
3. **断点续打**：先写 `.tmp` 再原子替换。导出中途失败会留下中间态（`onepager-state.json`），
   重试沿用同一份临时文件收尾，**不会留下半份最终文件**。
"""
from __future__ import annotations

import html as _html
import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import backupwatch, dailyreport, integrity
from . import database as db
from .config import APP_VERSION, DATA_DIR
from .selfreport import scrub

log = logging.getLogger("onepager")

OK = "ok"
WARN = "warn"
BAD = "bad"
VERDICT_TEXT = {OK: "稳", WARN: "有隐患", BAD: "需要人看"}
DAYS = 7
KEEP_FILES = 10

STATE_NAME = "onepager-state.json"


def export_dir() -> Path:
    path = Path(DATA_DIR) / "reports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def state_path() -> Path:
    return export_dir() / STATE_NAME


def _now_text(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d %H:%M:%S")


def _today_text() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _load_state() -> dict[str, Any]:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.debug("单页导出状态读不到（视为无中间态）")
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(data: dict[str, Any]) -> None:
    path = state_path()
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except OSError:
        log.debug("单页导出状态写入失败", exc_info=True)


def _sum_daily(days: int = DAYS) -> dict[str, Any]:
    try:
        rows = dailyreport.list_reports(limit=days)
    except Exception:  # noqa: BLE001 - 日报读不到不能整页没有
        log.debug("日报读取失败", exc_info=True)
        rows = []
    warn_days = len([r for r in rows if int(r.get("warnings") or 0)])
    bad_days = len([r for r in rows if not r.get("ok", True)])
    return {"total": len(rows), "rows": rows, "warn_days": warn_days, "bad_days": bad_days,
            "empty_text": "" if rows else "最近 %d 天没有生成过日报" % days}


def _sum_integrity() -> dict[str, Any]:
    info = integrity.summary()
    if not info.get("available"):
        return {"available": False, "ok": None, "at": "",
                "empty_text": "体检还没跑过", "drift": 0, "audit_ok": None, "db_ok": None}
    drift = info.get("drift") or {}
    return {"available": True, "ok": bool(info.get("ok")), "at": str(info.get("at") or ""),
            "db_ok": bool((info.get("db") or {}).get("ok")),
            "audit_ok": bool((info.get("audit") or {}).get("ok")),
            "audit_checked": int((info.get("audit") or {}).get("checked") or 0),
            "drift": int(drift.get("total") or 0), "trigger": str(info.get("trigger") or ""),
            "empty_text": ""}


def _sum_backup() -> dict[str, Any]:
    try:
        info = backupwatch.summary()
    except Exception:  # noqa: BLE001
        log.debug("备份台账读取失败", exc_info=True)
        return {"available": False, "level": "unknown", "headline": "备份台账读不到",
                "verified_at": "", "empty_text": "备份台账读不到"}
    latest = info.get("latest") or {}
    return {"available": True, "level": str(info.get("level") or ""),
            "headline": scrub(info.get("headline")), "verified_at": str(latest.get("verified_at") or ""),
            "status": str(latest.get("status") or ""), "stale": bool(info.get("stale")),
            "empty_text": "" if info.get("total") else "还没有备份"}


def _verdict(daily: dict[str, Any], integ: dict[str, Any], backup: dict[str, Any]) -> tuple[str, str]:
    if backup.get("level") == "bad" or integ.get("ok") is False:
        return BAD, "有失败项：体检未通过或备份验真没通过，先处理再看别的"
    if daily["bad_days"] or daily["warn_days"]:
        return WARN, "最近 %d 天里有 %d 天日报带注意 / 异常，值得翻一眼" \
               % (daily["total"] or DAYS, max(daily["bad_days"], daily["warn_days"]))
    if not daily["total"]:
        return WARN, "最近没有日报可看，结论只能基于体检与备份"
    if not integ.get("available"):
        return WARN, "体检还没跑过，结论不完整"
    if backup.get("level") in ("warn", "off"):
        return WARN, "备份缺失或过期，先补一份"
    return OK, "最近 %d 天日报干净、体检通过、备份已验真" % daily["total"]


def build(days: int = DAYS) -> dict[str, Any]:
    """汇总成一页的数据结构（不落盘）。"""
    daily = _sum_daily(days)
    integ = _sum_integrity()
    backup = _sum_backup()
    level, headline = _verdict(daily, integ, backup)
    return {"version": APP_VERSION, "generated_at": time.time(),
            "generated_at_text": _now_text(), "day": _today_text(), "days": days,
            "level": level, "level_text": VERDICT_TEXT[level], "headline": headline,
            "daily": daily, "integrity": integ, "backup": backup}


# ------------------------------------------------------------------ 渲染
def render_markdown(report: dict[str, Any]) -> str:
    daily, integ, backup = report["daily"], report["integrity"], report["backup"]
    lines = ["# 唯识科技SFTP 一页纸（%s）" % report["day"], "",
             "**结论：%s** —— %s" % (report["level_text"], report["headline"]), "",
             "软件版本 %s · 生成于 %s · 只含计数与结论，不含账号名、文件名与内网路径"
             % (report["version"], report["generated_at_text"]), ""]
    lines.append("## 一、最近 %d 天日报" % report["days"])
    lines.append("")
    if daily.get("empty_text"):
        lines.append(daily["empty_text"])
    else:
        lines.append("| 日期 | 结论 | 注意项 | 上行 | 下行 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for row in daily["rows"]:
            lines.append("| %s | %s | %d | %s | %s |"
                         % (row.get("day", ""), "正常" if row.get("ok") else "有异常",
                            int(row.get("warnings") or 0), row.get("up", "0 B"), row.get("down", "0 B")))
    lines.append("")
    lines.append("## 二、最近一次体检")
    lines.append("")
    if not integ.get("available"):
        lines.append(integ.get("empty_text") or "体检还没跑过")
    else:
        lines.append("| 项目 | 值 |")
        lines.append("| --- | --- |")
        lines.append("| 时间 | %s（触发 %s） |" % (integ.get("at") or "—", integ.get("trigger") or "—"))
        lines.append("| 数据库 | %s |" % ("正常" if integ.get("db_ok") else "异常"))
        lines.append("| 审计链 | %s（复核 %d 行）"
                     % ("完整" if integ.get("audit_ok") else "断开", integ.get("audit_checked") or 0))
        lines.append("| 对账偏差 | %d 处 |" % (integ.get("drift") or 0))
    lines.append("")
    lines.append("## 三、最近一次备份验真")
    lines.append("")
    if not backup.get("available"):
        lines.append(backup.get("empty_text") or "备份台账读不到")
    else:
        lines.append("| 项目 | 值 |")
        lines.append("| --- | --- |")
        lines.append("| 结论 | %s |" % (backup.get("headline") or "—"))
        lines.append("| 验真时间 | %s |" % (backup.get("verified_at") or "—"))
        lines.append("| 是否过期 | %s |" % ("是" if backup.get("stale") else "否"))
    lines.append("")
    lines.append("> 需要更长的证据（7 / 30 / 90 天）用「交出证据」导出；这一页只回答「今天这台机器怎么样」。")
    lines.append("")
    return "\n".join(lines)


_PAGE_CSS = """
@page { size: A4; margin: 14mm; }
body { font-family: "Microsoft YaHei", "PingFang SC", system-ui, sans-serif;
       color: #1f2328; font-size: 11.5pt; line-height: 1.5; margin: 0; }
h1 { font-size: 17pt; margin: 0 0 4pt; }
.sub { color: #606a75; font-size: 9.5pt; margin-bottom: 10pt; }
.verdict { border: 1px solid #d8dee4; border-radius: 6px; padding: 8pt 10pt; margin: 8pt 0 12pt; }
.verdict strong { font-size: 14pt; }
h2 { font-size: 12.5pt; margin: 14pt 0 6pt; border-left: 3px solid #0969da; padding-left: 6pt; }
table { width: 100%; border-collapse: collapse; font-size: 10pt; }
th, td { border: 1px solid #d8dee4; padding: 3pt 5pt; text-align: left; }
th { background: #f6f8fa; }
.muted { color: #606a75; font-size: 9pt; }
.foot { margin-top: 12pt; color: #606a75; font-size: 9pt; border-top: 1px solid #d8dee4; padding-top: 6pt; }
@media print { .verdict, table, h2 { break-inside: avoid; } }
"""


def render_html(report: dict[str, Any]) -> str:
    """自带 A4 打印样式的单页 HTML：浏览器「打印成 PDF」即得一页。"""
    esc = _html.escape
    daily, integ, backup = report["daily"], report["integrity"], report["backup"]
    parts = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN"><head><meta charset="utf-8">',
        "<title>唯识科技SFTP 一页纸 %s</title>" % esc(report["day"]),
        "<style>%s</style></head><body>" % _PAGE_CSS,
        "<h1>唯识科技SFTP 一页纸</h1>",
        '<div class="sub">%s · 软件版本 %s · 生成于 %s · 只含计数与结论，不含账号名、文件名与内网路径</div>'
        % (esc(report["day"]), esc(report["version"]), esc(report["generated_at_text"])),
        '<div class="verdict"><strong>结论：%s</strong><br>%s</div>'
        % (esc(report["level_text"]), esc(report["headline"])),
        "<h2>一、最近 %d 天日报</h2>" % report["days"],
    ]
    if daily.get("empty_text"):
        parts.append('<p class="muted">%s</p>' % esc(daily["empty_text"]))
    else:
        parts.append("<table><tr><th>日期</th><th>结论</th><th>注意项</th><th>上行</th><th>下行</th></tr>")
        for row in daily["rows"]:
            parts.append("<tr><td>%s</td><td>%s</td><td>%d</td><td>%s</td><td>%s</td></tr>"
                         % (esc(row.get("day", "")), "正常" if row.get("ok") else "有异常",
                            int(row.get("warnings") or 0), esc(row.get("up", "0 B")),
                            esc(row.get("down", "0 B"))))
        parts.append("</table>")
    parts.append("<h2>二、最近一次体检</h2>")
    if not integ.get("available"):
        parts.append('<p class="muted">%s</p>' % esc(integ.get("empty_text") or "体检还没跑过"))
    else:
        parts.append("<table>")
        parts.append("<tr><th>时间</th><td>%s（触发 %s）</td></tr>"
                     % (esc(integ.get("at") or "—"), esc(integ.get("trigger") or "—")))
        parts.append("<tr><th>数据库</th><td>%s</td></tr>" % ("正常" if integ.get("db_ok") else "异常"))
        parts.append("<tr><th>审计链</th><td>%s（复核 %d 行）</td></tr>"
                     % ("完整" if integ.get("audit_ok") else "断开", integ.get("audit_checked") or 0))
        parts.append("<tr><th>对账偏差</th><td>%d 处</td></tr>" % (integ.get("drift") or 0))
        parts.append("</table>")
    parts.append("<h2>三、最近一次备份验真</h2>")
    if not backup.get("available"):
        parts.append('<p class="muted">%s</p>' % esc(backup.get("empty_text") or "备份台账读不到"))
    else:
        parts.append("<table>")
        parts.append("<tr><th>结论</th><td>%s</td></tr>" % esc(backup.get("headline") or "—"))
        parts.append("<tr><th>验真时间</th><td>%s</td></tr>" % esc(backup.get("verified_at") or "—"))
        parts.append("<tr><th>是否过期</th><td>%s</td></tr>" % ("是" if backup.get("stale") else "否"))
        parts.append("</table>")
    parts.append('<div class="foot">需要更长的证据（7 / 30 / 90 天）用「交出证据」导出；'
                 '这一页只回答「今天这台机器怎么样」。打印设置选 A4、缩放 100%，一页排得下。</div>')
    parts.append("</body></html>")
    return "\n".join(parts)


# ------------------------------------------------------------------ 导出（断点续打）
def _targets(day: str, fmt: str) -> tuple[Path, Path]:
    directory = export_dir()
    name = "onepager-%s.%s" % (day, fmt)
    return directory / name, directory / (name + ".tmp")


def _prune() -> int:
    directory = export_dir()
    removed = 0
    for suffix in ("md", "html"):
        files = sorted([p for p in directory.glob("onepager-*.%s" % suffix)],
                       key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        for old in files[KEEP_FILES:]:
            try:
                old.unlink()
                removed += 1
            except OSError:
                log.debug("清理旧单页失败：%s", old)
    return removed


def export(fmt: str = "html") -> dict[str, Any]:
    """导出单页；`fmt` 取 html（可打印成 PDF）或 md。失败保留中间态，重试可续。"""
    fmt = "md" if str(fmt).lower() == "md" else "html"
    day = _today_text()
    report = build(DAYS)
    try:
        text = render_markdown(report) if fmt == "md" else render_html(report)
    except Exception as exc:  # noqa: BLE001
        log.exception("单页渲染失败")
        _save_state({"status": "failed", "stage": "render", "fmt": fmt, "day": day,
                     "at_text": _now_text(), "error": "%s: %s" % (type(exc).__name__, exc)})
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    final, tmp = _targets(day, fmt)
    try:
        tmp.write_bytes(text.encode("utf-8"))
        os.replace(str(tmp), str(final))
    except Exception as exc:  # noqa: BLE001 - 写盘失败要说清楚，并留中间态
        log.exception("单页写入失败")
        _save_state({"status": "failed", "stage": "write", "fmt": fmt, "day": day,
                     "at_text": _now_text(), "error": "%s: %s" % (type(exc).__name__, exc),
                     "partial": str(tmp)})
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc),
                "resumable": tmp.exists()}
    _prune()
    _save_state({"status": "ok", "fmt": fmt, "day": day, "at_text": _now_text(),
                 "file": final.name})
    size = final.stat().st_size
    result = {"ok": True, "name": final.name, "path": str(final), "bytes": size,
              "size_text": "%.1f KB" % (size / 1024.0), "fmt": fmt,
              "level": report["level"], "level_text": report["level_text"],
              "headline": report["headline"]}
    try:
        db.audit("onepager_export", username="system",
                 detail="单页导出：%s，%s，%s 字节" % (fmt, report["level_text"], size))
    except Exception:  # noqa: BLE001
        log.debug("写单页导出审计失败", exc_info=True)
    return result


def state() -> dict[str, Any]:
    """给页面看：上次导出成败、是否有可续的中间态。"""
    data = _load_state()
    if not data:
        return {"available": False, "text": "还没导出过"}
    if data.get("status") == "failed":
        return {"available": True, "failed": True,
                "text": "上次导出失败（%s，%s）：%s；重试会沿用中间态收尾"
                        % (data.get("stage"), data.get("fmt"), data.get("error"))}
    return {"available": True, "failed": False,
            "text": "上次导出成功：%s（%s）" % (data.get("file"), data.get("at_text"))}


def summary() -> dict[str, Any]:
    return {"state": state(), "keep": KEEP_FILES, "days": DAYS}


def reset_for_tests() -> None:
    directory = Path(DATA_DIR) / "reports"
    if not directory.exists():
        return
    for pattern in ("onepager-*", STATE_NAME, STATE_NAME + ".tmp"):
        for path in directory.glob(pattern):
            try:
                path.unlink()
            except OSError:
                log.debug("reset_for_tests：删除失败 %s", path)
