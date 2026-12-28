# -*- coding: utf-8 -*-
"""2.1.0 文档更新：CHANGELOG、ROADMAP（含方向调整）、README。"""
from __future__ import annotations

import io
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ENTRY = """## 2.1.0（2026-12-28）

**备份能真还原：从「有备份」到「备份被验证过」**

方向调整（与使用场景一起改）：这个产品最终是自用的，稳定性的权重远高于功能数量。
自用时你既是用户也是维护者，一次数据丢失或一次起不来，损失不可逆。所以 2.1.x 只做一件事：
让它变成「装上去不用管、坏了自己修、修不了自己退回昨天」。这一版先补第一根柱子——备份可信。

原来只有手动点一次「恢复演练」，没人点就等于从来没验证过；备份文件在不在、能不能恢复，
两件事混在一起。这一版把它们分开：

- **备份台账**：新增 `app/backupwatch.py`，把每份备份的结论记进 `data/backup_verify.json`
  （文件名、大小、生成时间、验真时间、耗时、检查项数、结论、第一个失败项），
  坏了重建即可，不参与恢复、不影响还原；
- **自动验真**：每次自动备份之后，默认对新备份真跑一次恢复演练（解包到临时目录、核对核心表、
  结构版本、条数、主机密钥可加载、审计链密钥存在），全程不动生产数据；
  已验真且文件未变的不会被重复跑（按文件 mtime 判定）；
- **时效告警**：最新备份超过设定小时数（默认 36）没更新 → P2 告警 `backup_stale`；
  最新备份验真未通过 → P1 告警 `backup_verify_fail`（自用时这是最高优先级：手里可能已经没有可用备份）；
  条件恢复后自动发「已恢复」，同事件多条活动告警会按原 key 逐条收回，不会留一条挂在那儿；
- **页面**：「数据备份」新增「备份台账」卡片，一屏看清每份备份是「已验真 / 未验真 / 未通过」，
  按份显示耗时与失败项；每行可「验真」「演练」「恢复」，不必先下载再上传（新增
  `/backup/verify`、`/backup/drill-local`、`/backup/restore-local`，均为 owner 权限 + CSRF，
  文件名只接受纯文件名，拒绝路径穿越；本地恢复仍需输入 RESTORE 确认）；
- **设置**：「磁盘保护与自动备份」新增「备份后自动验真」（默认勾选）与「备份过期阈值（小时）」
  （默认 36，夹在 1~720）；
- **维护任务**：新增 `backup_verify`，紧跟 `auto_backup`，维护任务 14 → 15 项；
- **测试**：新增 `tests/test_210_backup_verify.py`（94 项）：空台账结论、自动备份→验真→台账落盘、
  重复验真幂等、损坏备份判未通过并触发 P1、修好后自动「已恢复」、过期触发 P2、阈值上下限夹取、
  台账随文件消失收缩、开关关闭后跳过、维护任务 15 项、页面六个入口与四类拒绝、模板可及性 0 问题；
  全量 54 个脚本 / 2940 项，3.8.10 与 3.12.10 双运行时全绿。

"""

ROADMAP_HEAD = """
## 方向调整（2.1.0 起）：从「看起来像商用产品」切到「自用稳定性线」

决策依据：这个软件最终是自用的，不是拿去卖。自用时你是唯一用户也是唯一维护者，
功能少一个只是少用一点，稳定性差一点就是半夜自己爬起来救数据。因此：

- 冻结商用化线：代码签名证书、授权许可、AD/LDAP、SIEM 外发、等保对照、SLA 一律不做；
- 冻结功能堆叠：2.0.19~2.0.62 的条目保留在册但不排期，只在「每周真用」时才捡起来；
- 2.1.x 只做四件事，验收标准都写成「半夜三点测试」：
  1. 不丢数据（备份能真还原）
  2. 坏了自己起来（看门狗 / 心跳 / 降级）
  3. 坏了一眼看懂（数据体检 / 健康日报）
  4. 升级能退回去（快照 / 自动回滚）

"""

ROADMAP_DONE = """## 2.1.0 — 备份能真还原（已发布 2026-12-28）

为什么做：备份在不在、能不能恢复，原来是两件事。没人手动点「恢复演练」，就等于从来没验证过；
自用场景里这等于把命交给运气。

已完成：新增 `app/backupwatch.py`（备份台账 `backup_verify.json`、自动验真、时效判定、告警收敛）；
维护任务新增 `backup_verify`（14 → 15 项），自动备份后默认真跑一次恢复演练；
新增 P2 `backup_stale` / P1 `backup_verify_fail` 两个告警事件，恢复后自动「已恢复」；
「数据备份」页新增备份台账卡片与 `/backup/verify`、`/backup/drill-local`、`/backup/restore-local`
三个入口（owner + CSRF + 文件名防穿越）；设置页新增「备份后自动验真」「备份过期阈值」。
`tests/test_210_backup_verify.py`（94 项）。

## 2.1.1 — 坏了自己起来（看门狗与心跳）

为什么做：自用时没人值班。服务半夜崩了，第二天早上才发现「昨晚的对账没传上去」。

- 看门狗：独立于主进程的守护逻辑，主进程退出、卡死、心跳超时都能被判定并按指数退避拉起；
- 心跳：主循环每轮写心跳时间戳（`data/heartbeat.json`），超过阈值判定卡死而不是「正在忙」；
- 降级：连续崩溃 N 次后只起「只读模式」（不接新传输、管理台可登录可查可恢复），避免崩溃循环；
- 观测：总览页显示「本次启动原因」（冷启动 / 崩溃后自动拉起 / 手工重启）与连续崩溃计数；
- 验收：`tests/test_211_watchdog.py` 覆盖心跳超时判定、退避间隔序列、降级触发与恢复、启动原因写入。

## 2.1.2 — 开着车也能体检（数据完整性对账）

为什么做：数据库坏了、文件与元数据对不上，现在只能等到用户报错才知道。

- 完整性：`PRAGMA integrity_check` 定时跑（默认每天一次），结果进健康快照与告警；
- 审计链：定期 `verify_audit_chain()`，断链时指出第一处坏行并保留上下文；
- 对账：账号目录里的文件数与数据库记录对账（孤儿文件 / 丢失文件两份清单，只报告不自动删）；
- 自愈：数据库损坏且最近备份验真通过时，给出一键「从该备份恢复」的明确路径（复用 2.1.0 的台账）；
- 验收：`tests/test_212_integrity.py` 覆盖完整性失败判定、断链定位、两类对账清单与自愈建议。

## 2.1.3 — 一张纸看懂今天（健康日报）

为什么做：现在要判断「这台机器今天好不好」，得自己翻五六个页面。

- 日报内容：可用性（进程在线时长 / 崩溃次数）、传输（成功 / 失败数、上下行字节）、
  容量（磁盘趋势、增长最快账号组）、异常（P1/P2 事件 Top5）、备份（最新一份是否验真通过）；
- 形态：管理台首页一张卡片 + 可选邮件；每天固定时刻生成，跨重启不重复；
- 趋势：保留 90 天，超期自动清理；
- 验收：`tests/test_213_daily_report.py` 覆盖内容口径、去重、清理与页面接线。

## 2.1.4 — 升级能退回去（快照与自动回滚）

为什么做：现在升级失败要靠人判断、人回滚，半夜没人判断。

- 升级前：自动生成「升级前快照」（版本号、数据库文件、关键配置），并记录到快照清单；
- 升级后：跑五项自检（能起、能登录、结构版本对、账号数对、审计可写），任一失败自动回滚；
- 保留：只留最近 N 个可回退版本（默认 3），超期清理；
- 一键回退：管理台「回退到此版本」直接走快照还原，不要求用户懂文件；
- 验收：`tests/test_214_upgrade_rollback.py` 覆盖快照生成、五项自检、失败自动回滚、保留份数与一键回退。

## 2.1.5 — 无人值守收口（一页运维手册 + 自检总入口）

为什么做：四根柱子立完之后，需要一张纸告诉「半年后的自己」怎么判断它还好不好。

- 运维手册：`docs/UNATTENDED.md`，按「每天看一眼 / 出问题先查什么 / 怎么退回昨天」三节写；
- 自检总入口：管理台一个按钮跑完备份验真、完整性、审计链、磁盘、许可证（无）五类检查，输出结论；
- 状态页：把四根柱子的结论聚合成一行总评（「全部正常 / 备份过期 / 上次崩溃已自愈」）；
- 验收：`tests/test_215_unattended.py` 覆盖手册章节、总入口五类检查与总评聚合。

"""

README_ENTRY = """- **备份能真还原**（2.1.0）：新增备份台账 `data/backup_verify.json` 与 `app/backupwatch.py`——每次自动备份后默认真跑一次恢复演练（解包、核对表/条数/主机密钥/审计链密钥，不动生产数据），结论按份记账；最新备份超过 36 小时未更新发 P2、验真未通过发 P1，恢复后自动「已恢复」；「数据备份」页新增台账卡片与验真 / 演练 / 本地恢复三个入口（owner + CSRF + 文件名防穿越）；设置页新增「备份后自动验真」「备份过期阈值」
"""


def _read(name):
    with io.open(os.path.join(BASE, name), encoding="utf-8") as fh:
        return fh.read()


def _write(name, text):
    with io.open(os.path.join(BASE, name), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def update_changelog():
    text = _read("CHANGELOG.md")
    if "## 2.1.0（" in text:
        print("CHANGELOG 已有 2.1.0 段，跳过")
        return
    idx = text.index("## 2.0.18（")
    _write("CHANGELOG.md", text[:idx] + CHANGELOG_ENTRY + text[idx:])
    print("CHANGELOG 已追加 2.1.0 条目")


def update_roadmap():
    text = _read("ROADMAP.md")
    if "## 方向调整（2.1.0 起）" not in text:
        idx = text.index("## 2.0.1 — 限速与并发治理")
        text = text[:idx] + ROADMAP_HEAD.strip() + "\n\n" + text[idx:]
    if "## 2.1.0 — 备份能真还原" not in text:
        idx = text.index("## 2.1.0（候选方向，未排期）")
        text = text[:idx] + ROADMAP_DONE.strip() + "\n\n" + text[idx:]
    row = "| 2.1.0 | 备份能真还原：台账 + 自动验真 + 时效告警 + 本地恢复 | 已发布 |\n"
    if "| 2.1.0 |" not in text:
        anchor = "| 2.0.18 | 管理台可及性（键盘与读屏） | 已发布 |\n"
        if anchor in text:
            text = text.replace(anchor, anchor + row)
        else:
            marker = "| --- | --- | --- |\n"
            text = text.replace(marker, marker, 1)
            idx = text.index(marker) + len(marker)
            text = text[:idx] + row + text[idx:]
    _write("ROADMAP.md", text)
    print("ROADMAP 已加方向调整段、2.1.0 完成段与 2.1.1~2.1.5 计划")


def update_readme():
    text = _read("README.md")
    if "**备份能真还原**（2.1.0）" in text:
        print("README 已有 2.1.0 条目，跳过")
        return
    idx = text.index("- **管理台可及性**（2.0.18）：")
    _write("README.md", text[:idx] + README_ENTRY + text[idx:])
    print("README 已插入 2.1.0 特性条目")


def main():
    update_changelog()
    update_roadmap()
    update_readme()
    return 0


if __name__ == "__main__":
    sys.exit(main())
