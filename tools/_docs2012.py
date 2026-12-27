# -*- coding: utf-8 -*-
"""2.0.12 文档更新：CHANGELOG 追加条目、ROADMAP 标记完成并补五个新计划、README 加特性条目。

用法（仓库根目录）：
    python tools/_docs2012.py
"""
from __future__ import annotations

import io
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ENTRY = """## 2.0.12（2026-12-27）

**传输可靠性与断点续传二期：续传有自己的账，同一文件不再互相覆盖，流量不重复计**

1.9.16 只解决了「续传写入半截文件时不做版本快照」，续传这件事本身在服务端没有记录：
SFTP 与 FTP 各自看「有没有未完成记录」，保留期按天算，两个客户端传同一文件谁最后写谁赢，
整文件重传还会把已经计过账的流量再算一遍。

- **服务端统一续传登记**：新增 `app/resume.py`，FTP 与 SFTP 的上传开始与结束都走
  `begin() / end()`，会话（账号、协议、虚拟路径、真实路径、已写字节）落在 `pending_uploads`，
  不新增表、不升结构版本；`begin()` 顺带算出「这次能从哪个偏移接」= 磁盘上已落盘大小。
- **同一文件并发互斥**：同一真实路径已有上传在跑时，后到的上传直接拒绝并提示
  「该文件已有上传会话在进行，请稍后重试或换文件名」（SFTP 侧同时写审计），
  不再出现两个客户端互相覆盖同一份文件。
- **流量只计一次**：续传 / 整文件重传时开头已计过账的字节通过 `credits()` 扣掉，
  续传 4 GB 不会在流量报表里变成 8 GB。
- **小时级 TTL 与对账**：新增设置项「续传会话保留小时数」（1~720，默认 72），
  维护任务每小时按小时对账一次，管理台「未完成上传」页可手动「立即对账」并看到
  可续传会话数、可续传字节、进行中会话、TTL 与最近对账时间；对账默认只清记录，
  是否连残片一起删仍由「到期连残留文件一起清理」决定（默认关）。
- **写前判定统一**：`fileservice.before_overwrite` 的续传分支改为问 `resume.decide()`，
  `busy` 明确拒绝、`resume` 跳过版本快照、其余仍走原快照逻辑，两协议行为一致。
- **测试**：新增 `tests/test_2012_resume.py`（62 项）：TTL 默认值与上下限夹取、
  登记与偏移、并发互斥、进度回写、正常结束删行 / 失败保留、`credits` 三种取值、
  空残片不计可续、过期会话不可续、对账两种模式（只清记录 / 连文件删）、
  写前判定三态、两协议接线与页面渲染；
  同步更新 `test_1918_web_split.py`（路由 111 条）、`test_1910_health.py` /
  `test_206_metrics.py` / `test_stability_196.py`（维护任务 11 项）。
  全量套件 47 个脚本 / 2504 项，Python 3.8.10 与 3.12.10 双运行时全绿。

"""

ROADMAP_DONE = """## 2.0.12 — 传输可靠性与断点续传二期（已发布 2026-12-27）

为什么做：续传在服务端一直没有自己的账——保留期按天算，同一文件两个客户端谁最后写谁赢，
整文件重传还把已计过账的流量再算一遍。

已完成：新增 `app/resume.py` 统一登记（账号 / 协议 / 虚拟路径 / 真实路径 / 已写字节，
复用 `pending_uploads`，不加表不加结构版本），FTP 与 SFTP 上传起止都走 `begin()` / `end()`；
同一真实路径并发上传时后到者明确拒绝「已有上传会话」；续传与整文件重传用 `credits()`
扣掉已计过账字节，流量只算一次；新增设置项「续传会话保留小时数」（1~720，默认 72），
维护任务每小时对账、管理台未完成上传页可手动对账并看可续传会话 / 字节 / 进行中 / TTL / 最近对账；
写前判定统一问 `resume.decide()`（busy 拒绝、resume 跳过快照）。
`tests/test_2012_resume.py`（62 项），路由 110 → 111，维护任务 10 → 11 项。

"""

ROADMAP_NEW = """
## 2.0.28 — 续传客户端指引与诊断

为什么做：续传能力有了，但客户端怎么接（FTPS 用 REST、SFTP 用偏移读写）只在代码里，
现场用户仍然靠猜。

- 指引页：管理台出一页「怎么续传」，按协议给命令示例（curl `-C -`、lftp `-c`、
  WinSCP / FileZilla 勾选项），并说明服务端只接受「从已落盘偏移开始」的写入；
- 失败自检：给出三条最常见的续传失败原因（路径变了、账号组目录迁移、TTL 过期）与对应检查点；
- 验收：`tests/test_2028_resume_guide.py` 覆盖指引页渲染、命令示例、原因条目与页面接线。

## 2.0.29 — 会话级带宽与断点提示

为什么做：2.0.1 的限速是账号级的，单个大文件把账号带宽吃满时，页面上看不出「正在被谁拖慢」。

- 会话明细：实时传输页按会话列出当前速率、已传字节、是否在限速等待；
- 断点提示：会话断掉后在同一行显示「可作为续传接续（剩余 N 字节）」，点进去直达未完成上传记录；
- 验收：`tests/test_2029_session_rate.py` 覆盖速率取样、限速标记、断点续接入口。

## 2.0.30 — 存储分层与冷数据提示

为什么做：账号组目录越堆越大，管理员不知道该清理哪一层的旧文件。

- 分层视图：按最后访问时间把每个账号组目录分成热 / 温 / 冷三档并统计占用；
- 冷数据提示：冷档超过配置比例时给一条 P3 提示（默认关），附「建议归档」的目录清单；
- 验收：`tests/test_2030_storage_tier.py` 覆盖分档阈值、占比计算、提示开关与页面展示。

## 2.0.31 — 账号批量导入的差异预演

为什么做：CSV 批量导入现在是「直接写」，导入前看不到会新增谁、改谁、删谁。

- 预演：上传 CSV 后先出差异表（新增 / 修改字段 / 无变化 / 计划删除），确认后才落库；
- 撤销窗口：导入成功后 N 分钟内可一键回滚到导入前快照（复用 2.0.4 备份快照）；
- 验收：`tests/test_2031_import_preview.py` 覆盖差异计算、字段级对比、确认落库与撤销。

## 2.0.32 — 管理台操作审计可视化

为什么做：管理台自己改了什么都进审计，但页面上只有一张平表，看不出「谁在什么时候改了什么」。

- 时间线：按管理员分组的操作时间线（登录、设置变更、账号增删、清理动作）；
- 变更对照：设置项变更显示「旧值 → 新值」，敏感项只显示「已修改」；
- 验收：`tests/test_2032_admin_timeline.py` 覆盖时间线聚合、值对照脱敏与页面接线。

"""

README_ENTRY = """- **传输可靠性与断点续传二期**（2.0.12）：服务端统一登记续传会话（账号 / 协议 / 虚拟路径 / 真实路径 / 已写字节，复用 `pending_uploads`，不加表不加结构版本），FTP 与 SFTP 上传起止同一套 `begin()` / `end()`；同一文件并发上传时后到者直接拒绝「已有上传会话」，不再互相覆盖；续传与整文件重传用 `credits()` 扣掉已计过账字节，流量只计一次；新增设置项「续传会话保留小时数」（1~720，默认 72），维护任务每小时对账，未完成上传页可手动对账并查看可续传会话 / 字节 / 进行中 / TTL / 最近对账
"""


def update_changelog() -> None:
    path = os.path.join(BASE, "CHANGELOG.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    if "## 2.0.12（" in text:
        print("CHANGELOG 已有 2.0.12 段，跳过")
        return
    marker = "## 2.0.11（"
    idx = text.index(marker)
    text = text[:idx] + CHANGELOG_ENTRY + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("CHANGELOG 已追加 2.0.12 条目")


def update_roadmap() -> None:
    path = os.path.join(BASE, "ROADMAP.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    start = text.index("## 2.0.12 — 传输可靠性与断点续传二期")
    end = text.index("## 2.0.13 — 审计检索与留痕")
    text = text[:start] + ROADMAP_DONE + text[end:]
    if "## 2.0.28 —" not in text:
        anchor = "## 2.1.0（候选方向，未排期）"
        idx = text.index(anchor)
        text = text[:idx] + ROADMAP_NEW.strip() + "\n\n" + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("ROADMAP 已标记 2.0.12 完成并补 2.0.28~2.0.32")


def update_readme() -> None:
    path = os.path.join(BASE, "README.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    if "**传输可靠性与断点续传二期**（2.0.12）" in text:
        print("README 已有 2.0.12 条目，跳过")
        return
    marker = "- **可观测性二期**（2.0.11）："
    idx = text.index(marker)
    text = text[:idx] + README_ENTRY + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("README 已插入 2.0.12 特性条目")


def main() -> int:
    update_changelog()
    update_roadmap()
    update_readme()
    return 0


if __name__ == "__main__":
    sys.exit(main())
