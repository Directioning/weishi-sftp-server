# -*- coding: utf-8 -*-
"""2.0.11 文档更新：CHANGELOG 追加条目、ROADMAP 标记完成并补五个新计划、README 加特性条目。

用法（仓库根目录）：
    python tools/_docs2011.py
"""
from __future__ import annotations

import io
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ENTRY = """## 2.0.11（2026-12-27）

**可观测性二期：阈值能配、指标到组、告警能找到当班的人**

2.0.6 把指标和告警分级做出来了，但阈值写死在代码里（改一个数要改代码重打包），
指标只到全站（某个账号组把带宽吃满、组内会话暴涨看不出来），告警永远发给一个固定收件人。

- **四个阈值都变成设置项**：「系统设置 → 安全告警」新增账号组磁盘剩余下限（MB）、
  审计未落账积压（条）、5 分钟认证失败次数、告警队列深度，保存即生效，填 0 表示该项不告警，
  越界值自动夹取到允许区间；磁盘余量是「低于门限告警」，其余三项是「高于门限告警」。
- **越线发告警、恢复发已恢复**：判定逻辑集中在 `app/thresholds.py`，被「可观测性」页的
  「立即按阈值检查」按钮和维护任务共用；同源告警仍走 2.0.6 的抑制与合并，不会刷屏。
- **指标细化到账号组**：新增 `wftp_group_sessions`、`wftp_group_throttle_hits_total`、
  `wftp_group_traffic_upload_bytes`、`wftp_group_traffic_download_bytes`，
  数据取自会话快照、令牌桶命中与当日流量行，页面「按账号组看资源占用」一并展示；
  另加 `wftp_threshold_limit` / `wftp_threshold_breached`，Grafana 上直接看哪条红了。
- **值班轮值收件人**：填一张轮值表（每行一个邮箱），按 ISO 周自动轮换，偏移量用来对齐实际排班；
  未启用或表为空时仍用原「告警收件人」，行为与 2.0.6 完全一致；可观测性页可一键切到下一位。
- **P1 绕过静默可配**：默认关闭（静默拦所有等级，与 2.0.6 一致），打开后维护窗口仍放行
  P1 紧急告警，绕过次数单列 `bypassed` 计数，不与「被静默」混在一起。
- **新增 `alert_backlog` 事件（P3）**：告警发送通道卡住、队列积压超阈值时提示自己。
- **测试**：新增 `tests/test_2011_observe2.py`（105 项）：阈值默认值与夹取、两项比较方向、
  越线 / 恢复两态与幂等、未知数字不误报、按组指标归属与标签、P1 绕过两种取值、
  轮值按周推进与回落、设置项与页面接线、两个新按钮的实际提交；
  路由快照同步为 110 条。全量套件 46 个脚本 / 2442 项，Python 3.8.10 与 3.12.10 双运行时全绿。

"""

ROADMAP_DONE = """## 2.0.11 — 可观测性二期（已发布 2026-12-27）

为什么做：2.0.6 把指标和分级做出来了，但阈值写死在代码里、告警只发给一个固定收件人，值班场景还不够用。

已完成：四个阈值（磁盘余量 / 审计积压 / 5 分钟认证失败 / 告警队列深度）变成设置项，
保存即生效、0 表示关闭、越界自动夹取，判定集中在 `app/thresholds.py` 并被页面按钮与维护任务共用；
按账号组新增会话数、限速命中、当日上下行四组指标并在页面出表；
值班轮值按 ISO 周轮换收件人（未启用回落原收件人），P1 绕过静默可配且绕过次数单列；
新增 `alert_backlog`（P3）事件；`tests/test_2011_observe2.py`（105 项），路由 108 → 110。

"""

ROADMAP_NEW = """
## 2.0.23 — 告警处置闭环：认领与备注

为什么做：现在告警只能「发出去」和「等它自己恢复」，谁在处理、处理到哪一步，页面上看不出来。

- 认领：未恢复告警可「我来处理」，记处理人与时间，其他人页面看到「已被谁认领」；
- 备注与结论：认领后可写处理备注，恢复时把备注带进「已恢复」通知与审计；
- 超时未认领：P1 超过 N 分钟无人认领时追加一条提醒（可关）；
- 验收：`tests/test_2023_alert_claim.py` 覆盖认领互斥、备注落库、超时提醒与页面接线。

## 2.0.24 — 账号组配额预警线

为什么做：配额只有「超了才拒」，管理员不知道哪个组下周就要满。

- 预警线：每个账号组可设用量预警百分比（如 80%），到线发 P3 提示，超线发 P2；
- 趋势提示：结合最近 7 天增量估算「大约还能用几天」，只在页面上提示，不写死预测；
- 验收：`tests/test_2024_quota_warn.py` 覆盖预警线触发、去重与页面展示。

## 2.0.25 — 审计检索保存视图

为什么做：2.0.3 的检索条件每次都要重填，值班最常用的几个查询没人记得住。

- 保存视图：把「事件 + 账号 + 时间范围 + 只看失败」存成命名视图，一键套用；
- 共享与权限：视图按管理员保存，只读审计员只能用自己的；
- 导出：当前视图条件可带进 CSV / 报表导出；
- 验收：`tests/test_2025_log_views.py` 覆盖视图增删改、条件回填与导出联动。

## 2.0.26 — 传输失败重试建议

为什么做：客户端传一半断了，用户只知道「失败了」，不知道该重试还是该找管理员。

- 失败归因：把常见失败（权限、配额、扩展名拦截、并发超限、限速等待超时、磁盘满）
  在会话结束页与审计里给同一套可读原因；
- 重试建议：每种原因给一句「能不能直接重试」的结论，例如配额与扩展名拦截不建议重试；
- 验收：`tests/test_2026_retry_hint.py` 覆盖原因映射、建议文案与页面展示。

## 2.0.27 — 回归基线快照与差异报告

为什么做：全量套件 46 个脚本，跑完只知道绿不绿，项数涨跌和慢脚本没人看。

- 基线快照：把每次全量的「脚本 / 项数 / 耗时」存成 `tests/data/baseline_<ver>.json`；
- 差异报告：跑完对比基线，列出新增 / 减少项数与耗时明显变长的脚本；
- 验收：`tests/test_2027_baseline.py` 覆盖快照写入、差异计算与缺失基线时的不报错。

"""

README_ENTRY = """- **可观测性二期**（2.0.11）：四个告警阈值（账号组磁盘余量、审计积压、5 分钟认证失败、告警队列深度）变成设置项，保存即生效、0 表示关闭、越界自动夹取；越线按等级发告警、恢复发「已恢复」，也可在「可观测性」页一键检查；指标细化到账号组（`wftp_group_sessions` / `wftp_group_throttle_hits_total` / `wftp_group_traffic_upload_bytes` / `wftp_group_traffic_download_bytes`）并加 `wftp_threshold_breached` 直接看哪条红了；邮件告警支持值班轮值（按 ISO 周轮换、偏移可调、未启用回落原收件人），P1 绕过静默可配且绕过次数单列
"""


def update_changelog() -> None:
    path = os.path.join(BASE, "CHANGELOG.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    if "## 2.0.11（" in text:
        print("CHANGELOG 已有 2.0.11 段，跳过")
        return
    marker = "## 2.0.10（"
    idx = text.index(marker)
    text = text[:idx] + CHANGELOG_ENTRY + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("CHANGELOG 已追加 2.0.11 条目")


def update_roadmap() -> None:
    path = os.path.join(BASE, "ROADMAP.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    start = text.index("## 2.0.11 — 可观测性二期")
    end = text.index("## 2.0.12 — 传输可靠性与断点续传二期")
    text = text[:start] + ROADMAP_DONE + text[end:]
    if "## 2.0.23 —" not in text:
        anchor = "## 2.1.0（候选方向，未排期）"
        idx = text.index(anchor)
        text = text[:idx] + ROADMAP_NEW.strip() + "\n\n" + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("ROADMAP 已标记 2.0.11 完成并补 2.0.23~2.0.27")


def update_readme() -> None:
    path = os.path.join(BASE, "README.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    if "**可观测性二期**（2.0.11）" in text:
        print("README 已有 2.0.11 条目，跳过")
        return
    marker = "- **安装与升级体验**（2.0.10）："
    idx = text.index(marker)
    text = text[:idx] + README_ENTRY + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("README 已插入 2.0.11 特性条目")


def main() -> int:
    update_changelog()
    update_roadmap()
    update_readme()
    return 0


if __name__ == "__main__":
    sys.exit(main())
