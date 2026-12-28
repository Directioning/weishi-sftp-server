# -*- coding: utf-8 -*-
"""2.1.7 文档更新：CHANGELOG / ROADMAP / README。"""
from __future__ import annotations

import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ANCHOR = "## 2.1.6（2026-12-28）"

CHANGELOG_SECTION = """## 2.1.7（2026-12-28）

**一条命令交出证据：自检报告一键导出（Markdown + 附件包）**

前面六版把结论都算出来了，但都躺在页面和各自的 JSON 里。要把「这台机器这两个月到底稳不稳」
给别人（或半年后的自己）看，只能截图、翻日志。

- **新增 `app/selfreport.py`**：把最近 N 天的自检、体检、对账、备份验真、启动记账、日报与告警
  压成一份自包含报告；
- **时间窗可选 7 / 30 / 90 天**，非法值回落 30；缺数据的项明确写「该期间无记录」，不留空；
- **结论先行**：第一屏给三档总评（稳 / 有隐患 / 需要人看）与三条最主要证据，
  证据永远凑满三条（不够就用启动原因、日报天数、告警数这类中性事实补）；
- **默认脱敏**：盘符路径与 IP 正则抹成 `<路径>` / `<地址>`；附件包里的每份 JSON 都按白名单
  重新生成（只留计数、结论、时间），**绝不整份拷贝原始记录**——账号名、文件名、内网路径、
  文件内容都不会出现在导出物里；
- **导出物**：`data/reports/selfreport-<时间戳>-<N>d.zip`，内含一份 Markdown、`report.json`
  机器可读版本、7 份脱敏附件与一份 `README.txt`；保留最近 20 份，旧的自动清；
- **页面**：「运行体检」页新增「交出证据」卡片，三个按钮分别是 7 / 30 / 90 天，点完直接下载 zip；
  卡片下方列出最近 5 份导出；
- **审计**：每次导出写 `selfreport_export`（成功写窗口、档位与字节数，失败写异常类型与信息）；
- **测试**：新增 `tests/test_217_selfreport.py`（59 项）覆盖时间窗、汇总口径、三档总评、
  脱敏、zip 结构、留存 20 份与审计；`tests/test_1918_web_split.py` 路由基线改 129。

"""

ROADMAP_TABLE_ANCHOR = "| 2.1.6 | 断电也能对上账：崩溃后两类偏差对账 + 只报告 + 两种可选修复 | 已发布 |"
ROADMAP_TABLE_ROW = "| 2.1.7 | 一条命令交出证据：自检报告一键导出（Markdown + 附件包，脱敏，7/30/90 天） | 已发布 |"

ROADMAP_DONE_HEADING = "## 2.1.7 — 一条命令交出证据（自检报告一键导出）"
ROADMAP_DONE_BODY = """## 2.1.7 — 一条命令交出证据（已发布 2026-12-28）

已落地（详细说明见 CHANGELOG）：

- `app/selfreport.py`：汇总自检 / 体检 / 对账 / 备份 / 启动记账 / 日报 / 告警，7 / 30 / 90 天窗；
- 结论先行：三档总评 + 始终三条证据；缺数据写「该期间无记录」；
- 默认脱敏：路径与 IP 抹掉，附件按白名单重建，不含账号名 / 文件名 / 内网路径 / 文件内容；
- 导出 `selfreport-<戳>-<N>d.zip`（Markdown + report.json + 7 份脱敏附件 + README），保留 20 份；
- `POST /selfcheck/export`（路由 128→129），体检页「交出证据」卡片三个窗口按钮 + 最近导出列表；
- 验收：`tests/test_217_selfreport.py`（59 项）全绿。
"""

README_ANCHOR = "- **断电也能对上账**（2.1.6）："


def _read(path: str) -> str:
    with io.open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path: str, text: str) -> None:
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def update_changelog() -> str:
    path = os.path.join(ROOT, "CHANGELOG.md")
    text = _read(path)
    if "## 2.1.7（2026-12-28）" in text:
        return "CHANGELOG 已是 2.1.7，跳过"
    if CHANGELOG_ANCHOR not in text:
        raise SystemExit("CHANGELOG 锚点未找到")
    text = text.replace(CHANGELOG_ANCHOR, CHANGELOG_SECTION + CHANGELOG_ANCHOR, 1)
    _write(path, text)
    return "CHANGELOG 已插入 2.1.7 段落"


def update_roadmap() -> str:
    path = os.path.join(ROOT, "ROADMAP.md")
    text = _read(path)
    notes = []
    if ROADMAP_TABLE_ROW not in text:
        if ROADMAP_TABLE_ANCHOR not in text:
            raise SystemExit("ROADMAP 表格锚点未找到")
        text = text.replace(ROADMAP_TABLE_ANCHOR, ROADMAP_TABLE_ANCHOR + "\n" + ROADMAP_TABLE_ROW, 1)
        notes.append("已完成表加 2.1.7 行")
    target = ROADMAP_DONE_HEADING + "\n"
    if target in text:
        start = text.index(target)
        end = text.index("## 2.1.8 —", start)
        text = text[:start] + ROADMAP_DONE_BODY + "\n" + text[end:]
        notes.append("2.1.7 段落标记为已发布")
    _write(path, text)
    return "ROADMAP：" + ("；".join(notes) if notes else "无需改动")


def update_readme() -> str:
    path = os.path.join(ROOT, "README.md")
    text = _read(path)
    if "**一条命令交出证据**（2.1.7）" in text:
        return "README 已有 2.1.7 条目"
    if README_ANCHOR not in text:
        raise SystemExit("README 锚点未找到")
    bullet = (
        "- **一条命令交出证据**（2.1.7）：把最近 7 / 30 / 90 天的自检、体检、对账、备份验真、"
        "启动记账、日报与告警压成一份自包含报告——下载一个 zip，里面是 Markdown（第一屏三档总评 + "
        "三条最主要证据）+ `report.json` + 7 份脱敏附件。默认<b>脱敏</b>：路径与 IP 抹掉、"
        "附件按白名单重建，不含账号名、文件名、内网路径与文件内容；缺数据的项写「该期间无记录」。"
        "导出物存 `data/reports/` 保留 20 份，每次导出写审计 `selfreport_export`\n"
    )
    text = text.replace(README_ANCHOR, bullet + README_ANCHOR, 1)
    _write(path, text)
    return "README 已加 2.1.7 特性条目"


def main() -> int:
    for step in (update_changelog, update_roadmap, update_readme):
        print(step())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
