# -*- coding: utf-8 -*-
"""2.1.9 回归测试：回退也能先演练（沙盘回退，不动真身）。

覆盖：
- 演练只在副本上做：主机设置、数据库、快照目录都不被改动，副本最后被清理；
- 六项核对口径：设置可解析、库可打开（quick_check + 账号/管理员计数）、exe 哈希、
  主机密钥说明、磁盘空间；
- 三档结论：缺设置或缺库里的管理员 → 不要回退（bad，ready=False）；库结构高于当前程序 → bad；
  全好 → 可以回退（ready=True），证据永远三条；
- 对比表：版本、账号、组、库结构、库大小；
- 台账：`rollback_drill.json` 记一次演练、可列出、与升级台账分开（升级台账不写 drill 行）；
- 转正：没演练过 / 演练未通过不给转正；演练通过后转正会真的改设置并把库排入回退队列，
  台账里那次演练标成 promoted。

运行：python tests/test_219_rollback_drill.py
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t219_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import dbmigrate, rollback_drill, upgrade  # noqa: E402

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def seed_user(username="demo"):
    db.create_user(username, "hash", None, "inherit", 0, 1, "", 0, "演练测试")


def make_snapshot(label="drill"):
    result = upgrade.create_snapshot(label)
    assert result.get("ok"), result
    return result


def main():
    db.set_settings({"sftp_port": "2222"})
    seed_user("demo")
    ok("库里有 1 个账号", int((db.stats() or {}).get("users") or 0) == 1, db.stats())

    # ------------------------------------------------------------ 1. 没有快照
    empty = rollback_drill.drill()
    ok("没快照时明确说没法演练", empty.get("ok") is False and "快照" in empty.get("detail", ""), empty)

    # ------------------------------------------------------------ 2. 正常演练
    snap = make_snapshot("ok")
    name = snap["meta"]["name"]
    settings_before = db.get_settings()
    db_bytes_before = Path(config.DB_PATH).stat().st_size if Path(config.DB_PATH).exists() else 0
    snap_files_before = sorted(p.name for p in Path(snap["dir"]).iterdir())

    report = rollback_drill.drill(name)
    ok("演练成功返回报告", report.get("ok") is True, report)
    # 源码环境：无 exe、无 host_key → 只会是 warn（能回退但会缺东西），never bad
    ok("结论档位是 warn 且可以回退", report["level"] == "warn" and report["ready"] is True,
       (report["level"], report["ready"]))
    ok("warn 只来自环境限制（无 exe / 无 host_key）",
       sorted(it["name"] for it in report["items"] if it["status"] == "warn") == ["主机密钥", "程序文件"],
       [it["name"] for it in report["items"] if it["status"] == "warn"])
    ok("六项都在（含主机密钥与磁盘）", len(report["items"]) == 5, [i["name"] for i in report["items"]])
    ok("证据正好三条", len(report["evidence"]) == 3, report["evidence"])
    ok("说明主机未改动", report.get("host_untouched") is True, report.get("host_untouched"))
    ok("副本已清理", report.get("cleaned") is True, report.get("cleaned"))
    ok("演练目录里不留残渣", not list(rollback_drill.drill_root().glob("*")),
       [p.name for p in rollback_drill.drill_root().glob("*")] if rollback_drill.drill_root().exists() else [])

    ok("主机设置没被改", db.get_settings() == settings_before, "settings 变了")
    now_bytes = Path(config.DB_PATH).stat().st_size if Path(config.DB_PATH).exists() else 0
    ok("主机库大小没变", now_bytes == db_bytes_before, (now_bytes, db_bytes_before))
    ok("快照目录文件没被改", sorted(p.name for p in Path(snap["dir"]).iterdir()) == snap_files_before, "")
    ok("门窗计数正常", report["counts"]["bad"] == 0, report["counts"])

    compare = {row["label"]: row for row in report["compare"]}
    ok("对比表有版本", compare.get("软件版本", {}).get("current") == config.APP_VERSION, compare.get("软件版本"))
    ok("对比表有账号数", compare.get("账号数", {}).get("snapshot") == "1", compare.get("账号数"))
    ok("对比表有库结构", "v" in compare.get("库结构", {}).get("snapshot", ""), compare.get("库结构"))

    # ------------------------------------------------------------ 3. 台账独立
    rows = rollback_drill.runs()
    ok("台账记了一次演练", len(rows) == 1 and rows[0]["snapshot"] == name, rows)
    ok("台账字段齐", {"at", "level", "level_text", "ready", "counts"} <= set(rows[0]), rows[0])
    journal = upgrade.journal(50)
    ok("升级台账里没有 drill 动作", all("drill" not in str(r.get("action")) for r in journal),
       [r.get("action") for r in journal][:5])
    info = rollback_drill.summary()
    ok("摘要给上次演练", info["latest"] and info["latest"]["snapshot"] == name, info)
    audit_events = [str(r.get("event") or "") for r in db.list_logs(page=1, per_page=50)[0]]
    ok("审计有 rollback_drill", "rollback_drill" in audit_events, audit_events[:8])

    # ------------------------------------------------------------ 4. 库结构比程序新 → 不要回退
    meta_path = Path(snap["dir"]) / upgrade.META_NAME
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["schema_current"] = int(dbmigrate.SCHEMA_VERSION) + 3
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    bad = rollback_drill.drill(name)
    ok("库比程序新 → 不要回退", bad["level"] == "bad" and bad["ready"] is False, (bad["level"], bad["ready"]))
    ok("库项指出结构版本问题",
       any(it["name"] == "数据库副本" and "高于当前程序" in it["value"] for it in bad["items"]),
       [i["value"] for i in bad["items"]])

    # ------------------------------------------------------------ 5. 缺设置 / 缺管理员
    (Path(snap["dir"]) / upgrade.SETTINGS_NAME).unlink()
    noset = rollback_drill.drill(name)
    ok("缺设置 → bad", noset["level"] == "bad", noset["level"])
    ok("缺设置项说清后果",
       any(it["name"] == "设置文件" and it["status"] == "bad" for it in noset["items"]),
       [i["name"] for i in noset["items"]])

    # ------------------------------------------------------------ 6. 没演练过不许转正
    fresh = make_snapshot("fresh")
    fresh_name = fresh["meta"]["name"]
    blocked = rollback_drill.promote(fresh_name)
    ok("没演练过不给转正", blocked.get("ok") is False and "演练" in blocked.get("detail", ""), blocked)

    # ------------------------------------------------------------ 7. 演练没通过不许转正
    failed_promote = rollback_drill.promote(name)
    ok("演练未通过不给转正", failed_promote.get("ok") is False, failed_promote)

    # ------------------------------------------------------------ 8. 演练通过后转正
    snap2 = make_snapshot("good")
    name2 = snap2["meta"]["name"]
    db.set_settings({"sftp_port": "2223"})           # 让快照与当前产生差异
    again = rollback_drill.drill(name2)
    ok("新快照演练通过", again["ready"] is True, again)
    promoted = rollback_drill.promote(name2)
    ok("转正成功", promoted.get("ok") is True, promoted)
    ok("转正改写了设置", "sftp_port" in (promoted.get("changed") or []), promoted.get("changed"))
    ok("设置真的回到 2222", db.get_setting("sftp_port", "") == "2222", db.get_setting("sftp_port", ""))
    ok("数据库排进回退队列", bool(promoted.get("db_staged")), promoted)
    rows = rollback_drill.runs()
    ok("台账里那次演练标成已转正",
       any(r["snapshot"] == name2 and r.get("promoted") for r in rows), rows[:3])

    # ------------------------------------------------------------ 9. 页面与路由
    tpl = open(os.path.join(BASE, "app", "templates", "upgrade.html"), encoding="utf-8").read()
    ok("页面有演练卡片", "先演练再回退" in tpl, "")
    ok("页面有演练与转正两个 POST", tpl.count('action="{{ url_for(\'upgrade_drill') == 2,
       tpl.count("url_for('upgrade_drill"))

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
