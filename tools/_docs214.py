# -*- coding: utf-8 -*-
"""2.1.4 文档更新：CHANGELOG / ROADMAP / README。"""
from __future__ import annotations

import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ANCHOR = "## 2.1.3（2026-12-28）"

CHANGELOG_SECTION = """## 2.1.4（2026-12-28）

**升级能退回去：快照连数据库一起存，七项自检不通过就自己退**

2.1.0~2.1.3 解决了「有备份、能起来、能体检、能看懂」，但升级失败仍要人来判断、人来回滚。
这一版把回退做成机器自己能做的动作：升级前留快照（设置 + 数据库 + 版本元信息），
启动时跑七项自检，出异常自动退回上一版并把数据库一起换回去。

- **快照升级**：`create_snapshot()` 现在写三样东西——设置、`db.sqlite` 在线备份（`sqlite3` 的
  `backup()`，临时文件 + 原子替换，带 size 与 sha256）、版本元信息；meta 里记账号数与组数；
- **保留 3 份**（原 5 份）：只留最近三个可回退点，超期自动清理，避免快照目录自己撑爆；
- **七项自检**：结构版本 `migration` → 管理员可登录 `login` → 账号数一致 `accounts` →
  主机密钥 `hostkey` → 监听端口 `ports` → 服务 `service` → 审计可写 `audit`。
  「管理员可登录」直接查 `admins` 里 `password_hash` 非空的账号数（`list_admins()` 不返回该字段，
  不能拿它判断）；「账号数一致」与最新快照比对：无快照记 WARN、账号数变化记 BAD、组变少记 WARN；
- **回退可选择带不带数据库**：`rollback(name, restore_db=True)` 把快照库排到
  `restore/db-to-restore.sqlite`，**下次启动前**替换；当前库与 `-wal` / `-shm` 一起留在
  `restore/db-before-<时间戳>.sqlite*`，随时能翻回来；
- **启动即检**：`runtime` 在 `init_db()` 之前调 `apply_pending_db()`、之后调 `on_startup()`；
  版本号与 `data/last_version.txt` 不一致时写标记、跑自检，出现 BAD 就 `auto_rollback()`
  ——自动回退 + 台账 `auto_rollback` + 心跳进只读降级；
- **管理台**：快照表新增「数据库」列（MB）；回退表单加「连数据库」勾选（有库时默认勾选）；
  自检文案改「七项」并列出覆盖项；
- **修掉一个真 bug**：`upgrade.html` 里 `{% for it in self_check.items %}` 取到的是字典方法，
  `/upgrade` 页面会 500，改为 `self_check["items"]`；
- **修掉排序 bug**：同一秒内建的多个快照 `created_at` 相同，仅按名称排序会把刚建的那份当最旧，
  `_prune()` 可能刚建好就删掉，导致「刚创建的快照」回退时报「没有可用快照」；
  meta 增加 `created_us`（微秒），排序改为 `created_at` → `created_us` → `name`；
- **测试**：新增 `tests/test_214_upgrade_rollback.py`（64 项）覆盖快照内容、七项自检的各条判定、
  保留 3 份、带回退队列的库替换与留底、自动回退与启动自检；
  `tests/test_2010_upgrade.py` 同步改为七项、监听端口文案、保留 3 份；
- 路由未新增，`urlmap` 基线保持 124 条。

"""

ROADMAP_TABLE_ANCHOR = ("| 2.1.3 | 一张纸看懂今天：健康日报（可用性/传输/流量/容量/异常/备份/完整性）"
                        " | 已发布 |")
ROADMAP_TABLE_ROW = "| 2.1.4 | 升级能退回去：快照连数据库一起存 + 七项自检 + 失败自动回滚 | 已发布 |"

ROADMAP_DONE_HEADING = "## 2.1.4 — 升级能退回去（快照与自动回滚）"
ROADMAP_DONE_BODY = """## 2.1.4 — 升级能退回去（已发布 2026-12-28）

已落地（详细说明见 CHANGELOG）：

- 快照 = 设置 + `db.sqlite` 在线备份（`sqlite3 backup()`，原子替换，带 size/sha256）+ 版本元信息；
- 只保留最近 3 个可回退点；
- 七项自检：结构版本 / 管理员可登录 / 账号数一致 / 主机密钥 / 监听端口 / 服务 / 审计可写；
- 回退可选「连数据库」：库排进 `restore/db-to-restore.sqlite`，下次启动前替换，旧库留底可翻回；
- 启动自检：版本变了就跑，出现 BAD 自动回退 + 台账 + 心跳只读降级；
- 管理台：快照表加「数据库」列、回退表单加「连数据库」勾选、自检文案改七项；
- 验收：`tests/test_214_upgrade_rollback.py`（64 项）全绿，`test_2010_upgrade.py` 同步更新。
"""

NEW_219_SECTION = """## 2.1.9 — 回退也能先演练（沙盘回退，不动真身）

为什么做：2.1.4 能自动回退了，但用户第一次点「回退」前还是不敢。
动手之前先在副本上跑一遍，让结论替人做决定。

- 演练模式：把快照还原到临时目录（设备/数据库/密钥全套），跑七项自检并给出结论，主机上什么都不动；
- 演练结论：把「这次真回退会成功 / 会缺什么」写成清单，附一屏对比（版本、账号数、组数、库大小）；
- 演练记录进台账（`rollback_drill`），与真回退分开统计，避免把演练当事故；
- 一键转正：演练通过后可直接把演练结果提交为真回退，不用再跑一遍；
- 验收：`tests/test_219_rollback_drill.py` 覆盖演练不改主机、结论口径与转正流程。
"""

README_ANCHOR = "- **一张纸看懂今天**（2.1.3）："


def _read(path: str) -> str:
    with io.open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path: str, text: str) -> None:
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def update_changelog() -> str:
    path = os.path.join(ROOT, "CHANGELOG.md")
    text = _read(path)
    if "## 2.1.4（2026-12-28）" in text:
        return "CHANGELOG 已是 2.1.4，跳过"
    if CHANGELOG_ANCHOR not in text:
        raise SystemExit("CHANGELOG 锚点未找到")
    text = text.replace(CHANGELOG_ANCHOR, CHANGELOG_SECTION + CHANGELOG_ANCHOR, 1)
    _write(path, text)
    return "CHANGELOG 已插入 2.1.4 段落"


def update_roadmap() -> str:
    path = os.path.join(ROOT, "ROADMAP.md")
    text = _read(path)
    notes = []
    if ROADMAP_TABLE_ROW not in text:
        if ROADMAP_TABLE_ANCHOR not in text:
            raise SystemExit("ROADMAP 表格锚点未找到")
        text = text.replace(ROADMAP_TABLE_ANCHOR, ROADMAP_TABLE_ANCHOR + "\n" + ROADMAP_TABLE_ROW, 1)
        notes.append("已完成表加 2.1.4 行")
    target = ROADMAP_DONE_HEADING + "\n"
    if target in text and "（已发布 2026-12-28）" not in text[
            text.index(target):text.index(target) + 80]:
        start = text.index(target)
        end = text.index("## 2.1.5 —", start)
        text = text[:start] + ROADMAP_DONE_BODY + "\n" + text[end:]
        notes.append("2.1.4 段落标记为已发布")
    if "## 2.1.9 —" not in text:
        anchor = "## 2.1.0（候选方向，未排期）"
        if anchor not in text:
            raise SystemExit("候选方向锚点未找到")
        text = text.replace(anchor, NEW_219_SECTION + "\n" + anchor, 1)
        notes.append("新增 2.1.9 计划")
    _write(path, text)
    return "ROADMAP：" + ("；".join(notes) if notes else "无需改动")


def update_readme() -> str:
    path = os.path.join(ROOT, "README.md")
    text = _read(path)
    if "**升级能退回去**（2.1.4）" in text:
        return "README 已有 2.1.4 条目"
    if README_ANCHOR not in text:
        raise SystemExit("README 锚点未找到")
    bullet = (
        "- **升级能退回去**（2.1.4）：升级前自动留快照——设置 + `db.sqlite` 在线备份（`sqlite3` 的 "
        "`backup()`，原子替换，带 size 与 sha256）+ 版本元信息，只保留最近 3 个可回退点。"
        "启动时若发现版本变了就跑七项自检（结构版本 / 管理员可登录 / 账号数一致 / 主机密钥 / "
        "监听端口 / 服务 / 审计可写），出现 BAD 自动回退并进只读降级。管理台回退可勾「连数据库」："
        "快照库排到下次启动前替换，当前库连同 `-wal`/`-shm` 留底，随时能翻回来\n"
    )
    text = text.replace(README_ANCHOR, bullet + README_ANCHOR, 1)
    _write(path, text)
    return "README 已加 2.1.4 特性条目"


def main() -> int:
    for step in (update_changelog, update_roadmap, update_readme):
        print(step())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
