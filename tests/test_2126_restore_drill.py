# -*- coding: utf-8 -*-
"""2.1.26 回归：按周还原演练自动化。

覆盖的口径（都写死在实现里，这里逐条钉住）：
- 开关/周期/「备份目录为空」三种跳过；
- 到点判断：上次演练末日 + 周期天数；
- 选料：**最新一份 + 最旧一份**（只有一份时只测它，不重复测同一份）；
- 执行：真跑 drill_restore（真备份包），最新与最旧各一条结论，写 drill_state.json、
  写审计 `backup_drill`、设置里记 last / last_ok；
- 失败：把「最旧那份损坏」造出来，必须判失败、写 `backup_drill_fail`（success=False）、
  发 P1 `backup_drill_fail`；
- 过期：超过 2 × 周期没跑成功 → overdue=True 并发 P2 `backup_drill_overdue`；
- 体积上限：单份超过 MAX_MB 跳过（不算失败也不算通过）；
- 健康日报：collect() 里有 drill 段，失败/过期会进 warnings。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DATA = tempfile.mkdtemp(prefix="sfpt2126-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import autobackup, backup, drill  # noqa: E402

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, detail))


def _fake_backup(name: str, *, broken: bool = False) -> Path:
    """造一份「长得像备份包」的文件：正常的是真 wftpbackup zip，坏的是随便写的字节。"""
    folder = autobackup.backup_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if broken:
        path.write_bytes(b"not-a-real-backup-package" * 3)
        return path
    blob, _manifest = backup.create_backup(envelope=True)
    path.write_bytes(blob)
    return path


def case_skip():
    print("\n[1] 跳过条件")
    db.set_settings({"backup_drill_enabled": "1", "backup_drill_days": "7",
                     "backup_drill_last": "", "backup_drill_last_ok": ""})
    okk, why = drill.due()
    ok("备份目录为空时跳过", okk is False and "还没有备份" in why, why)
    r = drill.run()
    ok("空目录 run 不报错、标 skipped", r.get("skipped") is True and r.get("ok") is True, r)
    _fake_backup("WeishiFTP-backup-20261201-030000-key.wftpbackup")
    db.set_settings({"backup_drill_enabled": "0"})
    okk, why = drill.due()
    ok("开关关着时跳过", okk is False and "未启用" in why, why)
    db.set_settings({"backup_drill_enabled": "1"})
    okk, why = drill.due()
    ok("有备份且从未演练 → 到点", okk is True, why)


def case_period():
    print("\n[2] 周期判断")
    today = datetime.now()
    db.set_settings({"backup_drill_days": "7",
                     "backup_drill_last": (today - timedelta(days=3)).strftime("%Y-%m-%d")})
    okk, why = drill.due(today)
    ok("3 天前演练过、周期 7 天 → 还没到点", okk is False and "未满" in why, why)
    db.set_settings({"backup_drill_last": (today - timedelta(days=8)).strftime("%Y-%m-%d")})
    okk, why = drill.due(today)
    ok("8 天前演练过 → 到点", okk is True, why)
    db.set_settings({"backup_drill_days": "1",
                     "backup_drill_last": (today - timedelta(days=1)).strftime("%Y-%m-%d")})
    okk, _ = drill.due(today)
    ok("周期 1 天、昨天跑过 → 到点", okk is True)
    db.set_settings({"backup_drill_last": "不是日期"})
    okk, _ = drill.due(today)
    ok("上次日期解析不了 → 照跑", okk is True)
    db.set_settings({"backup_drill_days": "7", "backup_drill_last": ""})


def case_targets():
    print("\n[3] 选料：最新 + 最旧，只有一份时不重复")
    for p in autobackup.backup_dir().glob("*"):
        p.unlink()
    _fake_backup("WeishiFTP-backup-20261201-030000-key.wftpbackup")
    items = drill.targets()
    ok("只有一份时只选 1 份", len(items) == 1, [i["name"] for i in items])
    _fake_backup("WeishiFTP-backup-20261202-030000-key.wftpbackup")
    _fake_backup("WeishiFTP-backup-20261203-030000-key.wftpbackup")
    items = drill.targets()
    names = [Path(i["name"]).name for i in items]
    ok("三份时选 2 份", len(items) == 2, names)
    ok("选的是最早与最晚（最新在前、最旧在后）",
       names == ["WeishiFTP-backup-20261203-030000-key.wftpbackup",
                 "WeishiFTP-backup-20261201-030000-key.wftpbackup"], names)


def case_run_green():
    print("\n[4] 正常演练：两份都通过")
    for p in autobackup.backup_dir().glob("*"):
        p.unlink()
    _fake_backup("WeishiFTP-backup-20261202-030000-key.wftpbackup")
    _fake_backup("WeishiFTP-backup-20261203-030000-key.wftpbackup")
    db.set_settings({"backup_drill_last": "", "backup_drill_last_ok": ""})
    r = drill.run(force=True)
    ok("两次都测了", r.get("tested") == 2, r.get("tested"))
    ok("结论通过", r.get("ok") is True, r.get("headline"))
    ok("headline 写清份数", "2 份" in (r.get("headline") or ""), r.get("headline"))
    ok("每份都有检查项", all(i.get("checks", 0) >= 3 for i in r.get("items") or []),
       [(i["name"], i.get("checks")) for i in r.get("items") or []])
    ok("状态文件落盘", (Path(DATA) / "drill_state.json").exists())
    state = json.loads((Path(DATA) / "drill_state.json").read_text(encoding="utf-8"))
    ok("状态文件内容与结论一致", state.get("ok") is True and len(state.get("items") or []) == 2)
    ok("设置里有 last 与 last_ok",
       (db.get_setting("backup_drill_last", "") or "").strip() != ""
       and db.get_setting("backup_drill_last_ok", "") == "1",
       db.get_setting("backup_drill_last_ok", ""))
    row = db.latest_audit("backup_drill")
    ok("写了 backup_drill 审计", bool(row), row)
    s = drill.summary()
    ok("summary 可用且 ok", s.get("available") is True and s.get("ok") is True, s)


def case_run_broken():
    print("\n[5] 最旧那份坏了：必须判失败并发 P1")
    for p in autobackup.backup_dir().glob("*"):
        p.unlink()
    _fake_backup("WeishiFTP-backup-20261201-030000-key.wftpbackup", broken=True)
    _fake_backup("WeishiFTP-backup-20261203-030000-key.wftpbackup")
    db.set_settings({"backup_drill_last": "", "backup_drill_last_ok": ""})
    r = drill.run(force=True)
    ok("整体判失败", r.get("ok") is False, r.get("headline"))
    ok("失败份数是 1", r.get("failed") == 1, [i["name"] for i in r.get("items") or []])
    ok("headline 点到坏的那份", "20261201" in (r.get("headline") or ""), r.get("headline"))
    ok("last_ok 记为 0", db.get_setting("backup_drill_last_ok", "") == "0",
       db.get_setting("backup_drill_last_ok", ""))
    bad_row = db.latest_audit("backup_drill_fail")
    ok("写了 backup_drill_fail 审计（成功位为假）",
       bool(bad_row) and not bool(bad_row.get("success", 1)), bad_row)
    from app import alerts
    active = [a.get("event") for a in (alerts.active_alerts() or [])]
    ok("发了 backup_drill_fail 告警（在活跃告警里）", "backup_drill_fail" in active, active)
    ok("该告警等级是 P1", alerts.level_of("backup_drill_fail") == "P1",
       alerts.level_of("backup_drill_fail"))


def case_overdue():
    print("\n[6] 超期判定与 P2")
    today = datetime.now()
    db.set_settings({"backup_drill_days": "7",
                     "backup_drill_last": (today - timedelta(days=20)).strftime("%Y-%m-%d"),
                     "backup_drill_last_ok": "0"})
    st = drill.overdue_state(today)
    ok("20 天 > 2×7 → 过期", st.get("overdue") is True, st)
    ok("detail 说清上次日期与天数", "已过 20 天" in st.get("detail", ""), st.get("detail"))
    db.set_settings({"backup_drill_last": (today - timedelta(days=5)).strftime("%Y-%m-%d"),
                     "backup_drill_last_ok": "1"})
    st = drill.overdue_state(today)
    ok("5 天 < 14 → 未过期", st.get("overdue") is False, st)
    db.set_settings({"backup_drill_last": "", "backup_drill_last_ok": ""})
    st = drill.overdue_state(today)
    ok("从未演练但备份存在 → 过期", st.get("overdue") is True, st)
    ok("P2 等级正确", alerts_level("backup_drill_overdue") == "P2")


def alerts_level(event: str) -> str:
    from app import alerts
    return alerts.level_of(event)


def case_too_big():
    print("\n[7] 体积上限：超限跳过、不算失败也不算通过")
    for p in autobackup.backup_dir().glob("*"):
        p.unlink()
    big = _fake_backup("WeishiFTP-backup-20261203-030000-key.wftpbackup")
    old_max = drill.MAX_MB
    drill.MAX_MB = 0
    try:
        r = drill.run(force=True)
    finally:
        drill.MAX_MB = old_max
    ok("超限不判失败", r.get("ok") is True, r.get("headline"))
    ok("被测份数为 0 且说明跳过", r.get("tested") == 0 and "跳过 1 份" in (r.get("headline") or ""),
       r.get("headline"))
    ok("该份带 skipped 原因", (r.get("items") or [{}])[0].get("skipped") != "", r.get("items"))
    ok("超限不写 last（没有真正测过）",
       (db.get_setting("backup_drill_last", "") or "") == "",
       db.get_setting("backup_drill_last", ""))


def case_dailyreport():
    print("\n[8] 健康日报带上演练结论")
    from app import dailyreport
    rep = dailyreport.collect()
    ok("日报有 drill 段", "drill" in rep, list(rep))
    ok("drill 段字段齐", set(("available", "enabled")) <= set(rep.get("drill") or {}), rep.get("drill"))
    db.set_settings({"backup_drill_last": "", "backup_drill_last_ok": ""})
    (Path(DATA) / "drill_state.json").unlink(missing_ok=True)
    rep2 = dailyreport.collect()
    ok("没跑过时标未跑（且备份存在会给警告）",
       rep2["drill"].get("available") is False
       and any("还原演练" in w for w in rep2.get("warnings") or []),
       rep2.get("warnings"))


def main():
    case_skip()
    case_period()
    case_targets()
    case_run_green()
    case_run_broken()
    case_overdue()
    case_too_big()
    case_dailyreport()
    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
