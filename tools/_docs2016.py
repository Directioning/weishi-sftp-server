# -*- coding: utf-8 -*-
"""2.0.16 文档更新：CHANGELOG、ROADMAP、README。"""
from __future__ import annotations

import io
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ENTRY = """## 2.0.16（2026-11-24 之后的 2026-12-27 版本批次）

**存储与保留策略：到期进回收站、空间分档预警、先预演再动手**

空间只增不减是这类系统的通病。客户问「能不能只留 90 天的东西」时，过去只能手工删；
账号组用量到了临界也没有分级提示，等写满才发现。

- **按账号组的文件保留天数**：`groups.retention_days`（0 表示继承全局），
  全局默认 `retention_default_days`（默认 0 = 不启用，升级后不会自动删任何文件）；
- **到期先入回收站**：超过保留天数的文件移入回收站（原因写「保留策略到期」），
  再按回收站自己的保留天数真删——中间这一层就是可还原的窗口；
- **预演与执行分离**：页面先给「会动多少文件、能腾多少字节」的预览，确认后才真办；
- **空间分档**：账号组用量到 80% / 90% / 100% 分别发 P3 / P2 / P1 告警（`storage_band`），
  回落自动「已恢复」，不再只有一条笼统的磁盘告警；
- **安全边界**：回收站关闭时保留策略<strong>不直接删文件</strong>，只报告「被回收站策略拦下」；
  只处理普通文件，跳过隐藏文件与 `.__` 开头的探针；目录读不到只记一条 debug 不影响其它组；
- **维护任务 13 → 14 项**：新增 `retention_sweep`，每轮按各账号组天数跑一次并检查分档；
- **结构版本 5 → 6**：groups 表新增 `retention_days`，升级自动迁移并先备份；
- **测试**：新增 `tests/test_2016_retention.py`（73 项）：天数解析（全局 / 组级覆盖 / 0 不启用 / 越界夹取）、
  到期判定（按 mtime、跳过隐藏、limit、坏目录）、预演不动文件、执行后回收站新增条目与审计、
  回收站关闭时拦下、四档边界（79.9 / 80 / 90 / 100 / 130）、用量行、summary 不含文件清单、
  页面与设置接线、组级天数保存、维护任务 14 项、告警事件与 P2 等级、设置元数据说明；
  同步更新 `test_1910_health.py`、`test_206_metrics.py`、`test_stability_196.py`、`test_201_throttle.py`、
  `test_209_batch.py`、`test_2014_lifecycle.py`、`test_2010_upgrade.py`、`test_1918_web_split.py`。
  全量套件 51 个脚本 / 2735 项，3.8.10 与 3.12.10 双运行时全绿。

"""

ROADMAP_DONE = """## 2.0.16 — 存储与保留策略（已发布 2026-12-27）

为什么做：空间只增不减，客户问「能不能只留 90 天的东西」时只能手工删；用量临界也没有分级提示。

已完成：新增 `app/retention.py` 与「存储与保留」页——按账号组设文件保留天数（组级 0 继承全局，
全局默认 0 不启用）；到期文件先移入回收站（原因「保留策略到期」），再按回收站保留期真删；
预演与执行分离，先看「会动多少文件、能腾多少字节」；账号组用量 80/90/100% 分档发 P3/P2/P1
告警（`storage_band`），回落自动恢复；回收站关闭时不直接删文件、只报告拦下；
维护任务 13 → 14 项（`retention_sweep`）；结构版本 5 → 6（`groups.retention_days`）。
`tests/test_2016_retention.py`（73 项）。

"""

ROADMAP_NEW = """
## 2.0.48 — 保留策略的按路径例外

为什么做：同一个账号组里，合同扫描件必须留 10 年，中间产物 7 天就该清，一个组一个天数不够用。

- 路径例外：账号组内可对子目录单独设保留天数（或「永不清理」）；
- 优先级明确：子目录 > 账号组 > 全局，页面直接标出每个目录最终用哪个值；
- 冲突提示：同一路径既在例外里又在排除名单里时给出明确提示，不静默取其一；
- 验收：`tests/test_2048_retention_paths.py` 覆盖三级优先级、永不清理标记与冲突提示。

## 2.0.49 — 回收站的按组视图与批量还原

为什么做：2.0.16 之后回收站里会混着多个账号组的东西，管理员分不清哪条属于谁。

- 按组归属：回收站条目补记账号组，列表可按组筛；
- 批量还原：勾选后批量还原到原路径，同名冲突给「重命名 / 覆盖 / 跳过」三选；
- 到期提醒：快被回收站保留期清掉的条目单独高亮；
- 验收：`tests/test_2049_recycle_group.py` 覆盖归属筛选、三种冲突处理与到期高亮。

## 2.0.50 — 空间趋势与会话级写入速率

为什么做：分档告警只回答「现在多少」，不回答「照这个速度还能撑几天」。

- 趋势采样：每天记一次各账号组用量，页面画最近 30 天曲线；
- 剩余天数：按最近 7 天日均增量估算「还能撑几天」，不足 30 天标黄；
- 速率来源：同时给出最近 24 小时写入速率最高的账号，便于定位是谁在涨；
- 验收：`tests/test_2050_space_trend.py` 覆盖采样、剩余天数估算与速率排行。

## 2.0.51 — 自动归档到外部存储

为什么做：客户要「冷数据挪到 NAS」，现在只能手工拷。

- 归档动作：超期文件可配置为「复制到目标路径并校验，再移入回收站」而不是直接清；
- 校验与回滚：逐文件比对大小与 SHA-256，任何不一致就整批回滚并报错；
- 归档台账：每次归档记一份清单（源路径、目标路径、字节、哈希、时间）；
- 验收：`tests/test_2051_archive.py` 覆盖复制校验、失败回滚与台账字段。

## 2.0.52 — 配额与保留的联动预演

为什么做：有人把保留天数设得很短，结果一执行就把正在用的项目文件清走了。

- 联动预演：调整保留天数时立即给出「这次改动会让多少个文件进入到期名单」；
- 使用中保护：最近 N 天（可配）被下载或上传过的文件不进到期名单；
- 二次确认：一次会移动超过阈值（文件数或字节）时必须输入确认词才执行；
- 验收：`tests/test_2052_retention_guard.py` 覆盖联动预演、使用中保护与阈值确认。

"""

README_ENTRY = """- **存储与保留策略**（2.0.16）：按账号组设文件保留天数（组级 0 继承全局，全局默认 0 不启用），到期文件先移入回收站（原因「保留策略到期」）再按回收站保留期真删，预演与执行分离；账号组用量 80% / 90% / 100% 分档发 P3 / P2 / P1 告警（`storage_band`）并自动恢复；回收站关闭时只报告拦下、不直接删文件；维护任务增至 14 项（`retention_sweep`），结构版本升到 6
"""


def update_changelog() -> None:
    path = os.path.join(BASE, "CHANGELOG.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    if "## 2.0.16（" in text:
        print("CHANGELOG 已有 2.0.16 段，跳过")
        return
    idx = text.index("## 2.0.15（")
    text = text[:idx] + CHANGELOG_ENTRY + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("CHANGELOG 已追加 2.0.16 条目")


def update_roadmap() -> None:
    path = os.path.join(BASE, "ROADMAP.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    start = text.index("## 2.0.16 — 存储与保留策略")
    end = text.index("## 2.0.17 — 发布与回归工程化收尾")
    text = text[:start] + ROADMAP_DONE + text[end:]
    if "## 2.0.48 —" not in text:
        idx = text.index("## 2.1.0（候选方向，未排期）")
        text = text[:idx] + ROADMAP_NEW.strip() + "\n\n" + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("ROADMAP 已标记 2.0.16 完成并补 2.0.48~2.0.52")


def update_readme() -> None:
    path = os.path.join(BASE, "README.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    if "**存储与保留策略**（2.0.16）" in text:
        print("README 已有 2.0.16 条目，跳过")
        return
    idx = text.index("- **传输诊断与客户端兼容**（2.0.15）：")
    text = text[:idx] + README_ENTRY + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("README 已插入 2.0.16 特性条目")


def main() -> int:
    update_changelog()
    update_roadmap()
    update_readme()
    return 0


if __name__ == "__main__":
    sys.exit(main())
