# -*- coding: utf-8 -*-
"""2.1.3 文档更新：CHANGELOG / ROADMAP / README。"""
from __future__ import annotations

import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ANCHOR = "## 2.1.2（2026-12-28）"

CHANGELOG_SECTION = """## 2.1.3（2026-12-28）

**一张纸看懂今天：可用性 / 传输 / 流量 / 容量 / 异常 / 备份 / 完整性压成一份日报**

2.1.0 会备份、2.1.1 会自己起来、2.1.2 会体检，但「今天到底好不好」还要翻五六个页面。
这一版把每天该看的东西压成一份按天存档的 JSON，总览页一张卡片直接看，历史保留 90 天。

- **新增 `app/dailyreport.py`**：七个采集函数各管一块，全部只读，不改数据、不发告警；
- **可用性**：本次启动时间与启动原因、心跳状态与新鲜度、连续崩溃次数、看门狗累计拉起；
- **传输**：当天 `upload` / `download` / `delete` 的成功与失败次数；
- **流量**：`traffic_daily` 的当天上行 / 下行字节与账号数，字节自动带单位；
- **容量**：`storage_samples` 各盘最近一次采样的总量、剩余与使用率（只给现状，不给预测）；
- **异常**：当天失败审计里出现次数最多的 5 类事件，直接标 P1/P2/P3 分级；
  `probe` 这类主动探针不计入；
- **备份与完整性**：直接取 2.1.0 备份台账的最新验真结论与 2.1.2 体检的最近结论，
  不再另算一套，避免两个页面两个说法；
- **结论先行**：报告带 `ok` 与 `warnings`——只读降级、连续崩溃、备份未验真或过期、
  完整性体检没跑过 / 没通过 / 有对账偏差、当天出现 P1 异常，都会写进提示；
- **生成时机**：维护任务新增 `daily_report`（维护任务由 16 项增至 17 项），每小时醒一次，
  到设定小时且当天还没有文件才生成，跨重启不会重复生成；已有当天文件不覆盖；
- **保留 90 天**：每次生成后顺手清掉超过 90 天的旧日报（按文件时间判定）；
- **总览页新增「健康日报」卡片**：今天结论徽标、生成时间、上传/下载次数与失败数、
  流量、备份验真状态、提示清单，以及最近 7 天的小表格；
- **设置**：新增「健康日报」分组——「每天生成健康日报」（默认开）、「生成时刻（0-23 点）」
  （默认 7 点，越界自动钳制）；
- **测试**：新增 `tests/test_213_daily_report.py`（69 项）覆盖采集口径、异常 Top5 排除探针、
  未到点 / 未启用 / 当天去重、force 重算、90 天保留、维护任务接线、设置保存与页面可及性；
- 路由未新增（卡片复用总览页），`urlmap` 基线保持 124 条。

"""

ROADMAP_TABLE_ANCHOR = "| 2.1.2 | 开着车也能体检：数据库体检 + 审计链复核 + 三方对账 + 隔离清理 | 已发布 |"
ROADMAP_TABLE_ROW = "| 2.1.3 | 一张纸看懂今天：健康日报（可用性/传输/流量/容量/异常/备份/完整性） | 已发布 |"

ROADMAP_DONE_HEADING = "## 2.1.3 — 一张纸看懂今天（健康日报）"
ROADMAP_DONE_BODY = """## 2.1.3 — 一张纸看懂今天（已发布 2026-12-28）

已落地（详细说明见 CHANGELOG）：

- `app/dailyreport.py`：可用性 / 传输 / 流量 / 容量 / 异常 Top5 / 备份 / 完整性七块采集，全程只读；
- 报告带 `ok` 与 `warnings`（只读降级、连续崩溃、备份未验真或过期、体检缺失或偏差、当天 P1 异常）；
- 文件存 `data/daily_reports/YYYY-MM-DD.json`，保留 90 天，临时文件 + 原子替换写入；生成写审计 `daily_report`；
- 维护任务加 `daily_report`（17 项），每小时醒一次、到点且当天没有才生成，跨重启不重复；
- 总览页新增「健康日报」卡片（今天结论 + 最近 7 天）；设置页新增「健康日报」分组（开关 + 生成时刻 0-23）；
- 验收：`tests/test_213_daily_report.py`（69 项）全绿，双运行时 57 脚本 / 3186 项 / 0 失败。
"""

NEW_218_SECTION = """## 2.1.8 — 一张纸交出去就能看懂（日报与体检结论合并导出）

为什么做：2.1.3 的日报只在本机页面和 JSON 里，2.1.7 的导出还停在计划里。
真正需要「给别人看」的时候，最省事的是把日报与体检结论合成一份可打印的单页。

- 单页 PDF / Markdown：最近 7 天日报结论 + 最近一次体检结论 + 最近一次备份验真，一页排完；
- 脱敏默认开启：不含账号名、文件名与内网路径，只留计数与结论；
- 断点续打：导出失败保留中间态，重试不会生成半份文件；
- 验收：`tests/test_218_export_sheet.py` 覆盖合并口径、脱敏与失败重试。
"""

README_ANCHOR = "- **开着车也能体检**（2.1.2）："


def _read(path: str) -> str:
    with io.open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path: str, text: str) -> None:
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def update_changelog() -> str:
    path = os.path.join(ROOT, "CHANGELOG.md")
    text = _read(path)
    if "## 2.1.3（2026-12-28）" in text:
        return "CHANGELOG 已是 2.1.3，跳过"
    if CHANGELOG_ANCHOR not in text:
        raise SystemExit("CHANGELOG 锚点未找到")
    text = text.replace(CHANGELOG_ANCHOR, CHANGELOG_SECTION + CHANGELOG_ANCHOR, 1)
    _write(path, text)
    return "CHANGELOG 已插入 2.1.3 段落"


def update_roadmap() -> str:
    path = os.path.join(ROOT, "ROADMAP.md")
    text = _read(path)
    notes = []
    if ROADMAP_TABLE_ROW not in text:
        if ROADMAP_TABLE_ANCHOR not in text:
            raise SystemExit("ROADMAP 表格锚点未找到")
        text = text.replace(ROADMAP_TABLE_ANCHOR, ROADMAP_TABLE_ANCHOR + "\n" + ROADMAP_TABLE_ROW, 1)
        notes.append("已完成表加 2.1.3 行")
    if ROADMAP_DONE_HEADING + "（健康日报）\n" in text:
        start = text.index(ROADMAP_DONE_HEADING + "（健康日报）\n")
        end = text.index("## 2.1.4 —", start)
        text = text[:start] + ROADMAP_DONE_BODY + "\n" + text[end:]
        notes.append("2.1.3 段落标记为已发布")
    if "## 2.1.8 —" not in text:
        anchor = "## 2.1.0（候选方向，未排期）"
        if anchor not in text:
            raise SystemExit("候选方向锚点未找到")
        text = text.replace(anchor, NEW_218_SECTION + "\n" + anchor, 1)
        notes.append("新增 2.1.8 计划")
    _write(path, text)
    return "ROADMAP：" + ("；".join(notes) if notes else "无需改动")


def update_readme() -> str:
    path = os.path.join(ROOT, "README.md")
    text = _read(path)
    if "**一张纸看懂今天**（2.1.3）" in text:
        return "README 已有 2.1.3 条目"
    if README_ANCHOR not in text:
        raise SystemExit("README 锚点未找到")
    bullet = (
        "- **一张纸看懂今天**（2.1.3）：每天固定时刻生成一份健康日报，把可用性（启动原因、心跳、"
        "连续崩溃、看门狗拉起）、传输成功/失败、流量上下行、各盘容量、当天异常 Top5（带 P1/P2/P3 "
        "分级，探针不计）、备份验真与完整性结论压成一份 `data/daily_reports/YYYY-MM-DD.json`。"
        "结论先行：只读降级、连续崩溃、备份未验真或过期、体检缺失或偏差、当天 P1 异常都会写进提示。"
        "总览页「健康日报」卡片直接看今天结论与最近 7 天；日报只读、不发告警，保留 90 天；"
        "维护线程每小时醒一次，到点且当天没有才生成，跨重启不会重复（维护任务增至 17 项）\n"
    )
    text = text.replace(README_ANCHOR, bullet + README_ANCHOR, 1)
    _write(path, text)
    return "README 已加 2.1.3 特性条目"


def main() -> int:
    for step in (update_changelog, update_roadmap, update_readme):
        print(step())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
