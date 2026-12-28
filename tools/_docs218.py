# -*- coding: utf-8 -*-
"""2.1.8 文档更新：CHANGELOG / ROADMAP / README。"""
from __future__ import annotations

import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ANCHOR = "## 2.1.7（2026-12-28）"

CHANGELOG_SECTION = """## 2.1.8（2026-12-28）

**一张纸交出去就能看懂：日报与体检结论合并单页导出**

2.1.7 的「交出证据」是给审阅用的多页材料；真正要打印贴墙、或随手发给同事的时候，
一页就够：最近 7 天日报 + 最近一次体检 + 最近一次备份验真，排完一屏。

- **新增 `app/onepager.py`**：`build()` 把三块结论并成一页数据，`render_markdown()` 出
  一屏 Markdown，`render_html()` 出带 A4 打印样式的单页 HTML——浏览器 Ctrl+P 就能存成
  单页 PDF，不用另装排版工具；
- **三档结论仍是同一套口径**：体检未通过或备份验真失败 → 需要人看；日报有注意 / 异常天
  → 有隐患；三者都干净 → 稳。判断顺序固定，先看硬失败，再看趋势；
- **缺数据不装作正常**：没跑过日报写「最近 7 天没有生成过日报」，没体检写「体检还没跑过」，
  没备份写「还没有备份」，并且不会因此判成「稳」；
- **默认脱敏**：只留日期、计数与结论；备份文件名、库路径、账号名一律不进页面
  （备份结论先过 `selfreport.scrub()`，其余只取计数与时间）；
- **断点续打**：先写 `onepager-<日期>.<fmt>.tmp` 再 `os.replace` 原子替换，写盘失败会把
  中间态与失败阶段记进 `data/reports/onepager-state.json`，页面直接显示「上次导出失败（write，html）：
  …；重试会沿用中间态收尾」，重试接着写完，**不会留半份最终文件**；
- **留存与审计**：Markdown / HTML 各保留最近 10 份；每次导出写审计 `onepager_export`；
- **页面**：「运行体检」页新增「一张纸交出去就能看懂」卡片，两个按钮（打印成 PDF / Markdown），
  卡片下方显示上次导出状态；
- **测试**：新增 `tests/test_218_export_sheet.py`（48 项）覆盖合并口径、三档结论、空数据文案、
  脱敏、A4 打印样式、导出与审计、替换失败保留中间态与重试收尾、留存 10 份；路由基线改 130。

"""

ROADMAP_TABLE_ANCHOR = "| 2.1.7 | 一条命令交出证据：自检报告一键导出（Markdown + 附件包，脱敏，7/30/90 天） | 已发布 |"
ROADMAP_TABLE_ROW = "| 2.1.8 | 日报与体检结论合并单页导出（单页 HTML 可打印 + Markdown，断点续打） | 已发布 |"

ROADMAP_DONE_HEADING = "## 2.1.8 — "
ROADMAP_DONE_BODY = """## 2.1.8 — 一张纸交出去就能看懂（已发布 2026-12-28）

已落地（详细说明见 CHANGELOG）：

- `app/onepager.py`：`build()` 合并最近 7 天日报 + 最近一次体检 + 最近一次备份验真；
- 三档结论同一口径：硬失败优先（体检未通过 / 备份验真失败 → 需要人看），再看日报趋势；
- 缺数据写清楚（没有日报 / 没跑过体检 / 还没有备份），且不会被判成「稳」；
- 默认脱敏：只留日期、计数与结论，不含备份文件名、库路径与账号名；
- 断点续打：`.tmp` + 原子替换，失败留中间态与阶段记录，重试接着写完；
- Markdown / HTML 各留 10 份；`POST /onepager/export`（路由 129→130），导出写审计 `onepager_export`；
- 验收：`tests/test_218_export_sheet.py`（48 项）全绿。
"""

README_ANCHOR = "- **一条命令交出证据**（2.1.7）："


def _read(path: str) -> str:
    with io.open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path: str, text: str) -> None:
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def update_changelog() -> str:
    path = os.path.join(ROOT, "CHANGELOG.md")
    text = _read(path)
    if "## 2.1.8（2026-12-28）" in text:
        return "CHANGELOG 已是 2.1.8，跳过"
    if CHANGELOG_ANCHOR not in text:
        raise SystemExit("CHANGELOG 锚点未找到")
    text = text.replace(CHANGELOG_ANCHOR, CHANGELOG_SECTION + CHANGELOG_ANCHOR, 1)
    _write(path, text)
    return "CHANGELOG 已插入 2.1.8 段落"


def update_roadmap() -> str:
    path = os.path.join(ROOT, "ROADMAP.md")
    text = _read(path)
    notes = []
    if ROADMAP_TABLE_ROW not in text:
        if ROADMAP_TABLE_ANCHOR not in text:
            raise SystemExit("ROADMAP 表格锚点未找到")
        text = text.replace(ROADMAP_TABLE_ANCHOR, ROADMAP_TABLE_ANCHOR + "\n" + ROADMAP_TABLE_ROW, 1)
        notes.append("已完成表加 2.1.8 行")
    target = ROADMAP_DONE_HEADING + "一"
    if target in text:
        start = text.index(target)
        end = text.index("## 2.1.9 —", start)
        text = text[:start] + ROADMAP_DONE_BODY + "\n" + text[end:]
        notes.append("2.1.8 段落标记为已发布")
    _write(path, text)
    return "ROADMAP：" + ("；".join(notes) if notes else "无需改动")


def update_readme() -> str:
    path = os.path.join(ROOT, "README.md")
    text = _read(path)
    if "**一张纸交出去就能看懂**（2.1.8）" in text:
        return "README 已有 2.1.8 条目"
    if README_ANCHOR not in text:
        raise SystemExit("README 锚点未找到")
    bullet = (
        "- **一张纸交出去就能看懂**（2.1.8）：最近 7 天日报 + 最近一次体检 + 最近一次备份验真，"
        "合并成一页——Markdown 一屏排完，HTML 带 A4 打印样式，浏览器里 Ctrl+P 直接存成单页 PDF。"
        "三档结论与体检同一口径（硬失败优先），缺数据写「没有日报 / 体检还没跑过 / 还没有备份」"
        "而不假装正常；默认<b>脱敏</b>（只留日期、计数与结论）。导出走 `.tmp` + 原子替换，"
        "失败保留中间态、重试接着写完，不会留半份文件；各格式保留 10 份，导出写审计 `onepager_export`\n"
    )
    text = text.replace(README_ANCHOR, bullet + README_ANCHOR, 1)
    _write(path, text)
    return "README 已加 2.1.8 特性条目"


def main() -> int:
    for step in (update_changelog, update_roadmap, update_readme):
        print(step())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
