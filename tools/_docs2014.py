# -*- coding: utf-8 -*-
"""2.0.14 文档更新：CHANGELOG 追加条目、ROADMAP 标记完成并补五个新计划、README 加特性条目。

用法（仓库根目录）：
    python tools/_docs2014.py
"""
from __future__ import annotations

import io
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ENTRY = """## 2.0.14（2026-12-27）

**账号生命周期自动化：到期提醒、到期停用、空置盘点、可恢复**

以前账号到期、离职、临时项目账号没人管：到期了还能登，空置半年也没人知道，
只能靠管理员定期翻账号列表手工清理，漏一个就是一个长开的门。

- **到期前提醒**：`expire_warn_days`（默认 7 天，1~90 可配）内即将到期的账号自动进入
  「即将到期」列表，维护任务每天扫一次，站内提醒 + 告警事件 `account_expiring`（P3），
  同一账号只提醒一次（`expire_warned_at` 打标），不会天天骚扰。
- **到期自动停用**：到期当天把账号 `enabled` 置 0，写 `disabled_reason = 到期`，
  数据一个字节都不删，管理员在页面上点「恢复」即可重新启用（清提醒标记 + 清停用原因，全程写审计）。
- **空置账号盘点**：`idle_days`（默认 90 天，7~3650 可配）依据「审计日志最近活动 + 最近登录」，
  从未登录过的按创建时间算；列出账号、所属组、最后活动时间、空置天数。
- **一键批量停用**：支持「只看不办」的 dry-run 与真停用两条路径；只有打开
  `lifecycle_auto_disable_idle` 开关，维护任务才会自动停用空置账号，默认关闭——避免把长期只读账号误杀。
- **生命周期审计**：`account_disable` / `account_restore` / `account_expiring` 三类事件都带触发原因
  （到期 / 空置 / 手动），谁在什么时候因为什么停用了谁，审计里查得到。
- **结构版本 4 → 5**：users 表新增 `expire_warned_at`、`disabled_reason` 两列，
  新增 `idx_users_expires`、`idx_users_enabled` 两条索引，升级时自动迁移并做迁移前备份。
- **维护任务 11 → 13 项**：新增 `warn_expiring`（到期提醒）与 `idle_watch`（空置盘点）。
- **测试**：新增 `tests/test_2014_lifecycle.py`（71 项）：到期计算边界（当天不进、已过期不进、永久不进、
  3 天进 6 天进 30 天不进）、提醒只发一次、到点停用带原因、空置判定（从未登录 / 有审计无登录 /
  已停用不重复 / 自定义天数）、dry-run 不落库、恢复三清、概览统计、页面元素、设置越界回落、
  维护任务 13 项；同步更新 `test_1910_health.py`、`test_206_metrics.py`、`test_stability_196.py`、
  `test_201_throttle.py`、`test_2013_audit_query.py`、`test_209_batch.py`、`test_1918_web_split.py`
  的既有断言。全量套件 49 个脚本 / 2605 项，Python 3.8.10 与 3.12.10 双运行时全绿。

"""

ROADMAP_DONE = """## 2.0.14 — 账号生命周期自动化（已发布 2026-12-27）

为什么做：账号到期只能靠人工清理，离职、临时项目账号忘记停用是真实风险。

已完成：到期前 N 天（默认 7，可配 1~90）自动提醒，站内 + 告警事件 `account_expiring`（P3），
同一账号只提醒一次；到期当天自动停用并写 `disabled_reason = 到期`，数据不删、可一键恢复；
按「审计最近活动 + 最近登录」识别空置账号（默认 90 天，可配 7~3650），支持 dry-run 与一键批量停用，
自动停用空置受 `lifecycle_auto_disable_idle` 开关控制（默认关闭）；停用 / 恢复 / 提醒三类事件全部写审计
并带触发原因；users 表新增两列两索引，结构版本 4 → 5 自动迁移；维护任务 11 → 13 项。
`tests/test_2014_lifecycle.py`（71 项）。

"""

ROADMAP_NEW = """
## 2.0.38 — 账号生命周期通知与外发

为什么做：2.0.14 的到期提醒只有站内提示和告警事件，人不在管理台就看不到；
客户要求「快到期提前一周发邮件给本人」。

- 邮件通知：把 `account_expiring` 接进现有邮件通道，收件人取账号备注邮箱，模板含到期日与剩余天数；
- 通知记录：谁在什么时候因为哪条提醒收到了什么，可查可重发；
- 抑制规则：同一账号同一到期周期只发一次，重发需管理员显式操作；
- 验收：`tests/test_2038_lifecycle_notify.py` 覆盖模板渲染、发送去重、重发与失败重试。

## 2.0.39 — 生命周期策略按账号组差异化

为什么做：外包组 30 天就该停，内部长期项目组 365 天也正常，全局一个阈值必然误伤一头。

- 组级覆盖：账号组可单独设 `expire_warn_days` / `idle_days`，未设则继承全局；
- 生效说明：页面上直接标出「当前用全局值 / 组级覆盖值」，避免管理员靠猜；
- 批量调整：按组一次性改阈值，改前给影响面预览（会新增多少即将到期、多少空置）；
- 验收：`tests/test_2039_lifecycle_group.py` 覆盖继承与覆盖优先级、影响面预览与批量改。

## 2.0.40 — 停用账号的会话与传输兜底

为什么做：账号被停用的那一刻，已经建立的 SFTP 会话和正在传的文件不会自动断，
「停用了却还能传」是现场核实过的尴尬。

- 会话踢出：停用 / 到期后立即标记该账号已有会话，下一次读写返回明确错误并触发断开；
- 在传任务：正在传输的任务允许传完当前文件再断（可配「立即断」），并在会话详情标注原因；
- 审计补全：踢出与中断都写一条事件，带账号、会话 ID、触发来源（到期 / 空置 / 手动）；
- 验收：`tests/test_2040_session_kick.py` 覆盖即时断开、传完再断、原因留痕。

## 2.0.41 — 生命周期页面的批量操作与导出

为什么做：几百个账号时要一个个点恢复/停用不现实，审计要一份「当前停用名单」也得自己截图。

- 批量选择：即将到期 / 空置 / 已停用三张表都支持勾选后批量停用 / 恢复 / 延长到期；
- 延长到期：批量把到期日往后推 N 天，写审计并清提醒标记；
- 名单导出：当前停用名单与空置名单可导 CSV（含停用原因、停用时间、最后活动）；
- 验收：`tests/test_2041_lifecycle_batch.py` 覆盖三类批量操作、延长计算与导出字段。

## 2.0.42 — 生命周期概览与趋势

为什么做：管理员想知道「这个季度停用了多少、空置是否在变多」，现在只能看当下快照。

- 趋势图：按月统计新增 / 到期停用 / 空置停用 / 手动停用 / 恢复数量；
- 关键指标：当前启用数、即将到期数、空置数、停用数，附环比变化；
- 数据来源：全部取自审计事件，不新增表，历史数据可回溯；
- 验收：`tests/test_2042_lifecycle_trend.py` 覆盖分月聚合、环比计算与概览渲染。

"""

README_ENTRY = """- **账号生命周期自动化**（2.0.14）：到期前 N 天（默认 7，可配 1~90）自动提醒，站内提示 + 告警事件 `account_expiring`（P3），同一账号只提醒一次；到期当天自动停用并记录原因 `到期`，数据不删、可一键恢复；按「审计最近活动 + 最近登录」识别空置账号（默认 90 天，可配 7~3650），支持只看不办的 dry-run 与一键批量停用，自动停用空置由开关控制、默认关闭；停用 / 恢复 / 提醒三类事件全部写审计并带触发原因；users 表新增 `expire_warned_at`、`disabled_reason` 两列与两条索引，结构版本升到 5 自动迁移；维护任务增至 13 项
"""


def update_changelog() -> None:
    path = os.path.join(BASE, "CHANGELOG.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    if "## 2.0.14（" in text:
        print("CHANGELOG 已有 2.0.14 段，跳过")
        return
    marker = "## 2.0.13（"
    idx = text.index(marker)
    text = text[:idx] + CHANGELOG_ENTRY + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("CHANGELOG 已追加 2.0.14 条目")


def update_roadmap() -> None:
    path = os.path.join(BASE, "ROADMAP.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    start = text.index("## 2.0.14 — 账号生命周期自动化")
    end = text.index("## 2.0.15 — 传输诊断与客户端兼容")
    text = text[:start] + ROADMAP_DONE + text[end:]
    if "## 2.0.38 —" not in text:
        anchor = "## 2.1.0（候选方向，未排期）"
        idx = text.index(anchor)
        text = text[:idx] + ROADMAP_NEW.strip() + "\n\n" + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("ROADMAP 已标记 2.0.14 完成并补 2.0.38~2.0.42")


def update_readme() -> None:
    path = os.path.join(BASE, "README.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    if "**账号生命周期自动化**（2.0.14）" in text:
        print("README 已有 2.0.14 条目，跳过")
        return
    marker = "- **审计检索与留痕增强**（2.0.13）："
    idx = text.index(marker)
    text = text[:idx] + README_ENTRY + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("README 已插入 2.0.14 特性条目")


def main() -> int:
    update_changelog()
    update_roadmap()
    update_readme()
    return 0


if __name__ == "__main__":
    sys.exit(main())
