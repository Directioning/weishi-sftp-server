# -*- coding: utf-8 -*-
"""2.0.10 安装与升级体验测试。

覆盖点：
1. 升级计划：当前版本、保留清单、四步流程；
2. 预检：数据目录可写、剩余空间、库结构版本（正常 / 库比程序新 / 有待迁移步骤）；
3. 快照：设置与元信息落盘、列表按时间倒序、只留最近 5 份、坏目录跳过；
4. 回滚：只改写真正变化的设置项、按名字选快照、无快照时报错、exe 暂存；
5. 自检：结构版本、主机密钥（含审计密钥缺失）、端口、服务状态（FTP 关闭不算故障）、审计写入；
6. 台账：动作留痕、新→旧、坏行跳过；
7. 路由与页面接线。
"""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import database as db  # noqa: E402
from app import dbmigrate  # noqa: E402
from app import upgrade  # noqa: E402

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS = []


def check(name, cond, detail=""):
    if cond:
        print("  [ok] %s" % name)
    else:
        print("  [FAIL] %s %s" % (name, detail))
        FAILS.append(name)


def read(rel):
    with open(os.path.join(BASE, rel), "r", encoding="utf-8") as fh:
        return fh.read()


def use_temp_store(tmp):
    upgrade.SNAPSHOT_ROOT = os.path.join(tmp, "snapshots")
    upgrade.JOURNAL_PATH = os.path.join(tmp, "upgrade_journal.jsonl")


def case_plan():
    print("\n[1] 升级计划")
    plan = upgrade.plan()
    check("带当前版本", plan["current_version"] == upgrade.APP_VERSION, plan["current_version"])
    check("保留清单六项", len(plan["preserved"]) == 6, len(plan["preserved"]))
    check("流程四步", [s["key"] for s in plan["steps"]]
          == ["preflight", "snapshot", "install", "selfcheck"], plan["steps"])
    check("列出数据目录", plan["data_dir"] == str(upgrade.DATA_DIR), plan["data_dir"])
    check("说明保留最近份数", plan["keep"] == upgrade.KEEP_SNAPSHOTS)


def case_preflight():
    print("\n[2] 预检")
    db.init_db()
    report = upgrade.preflight()
    names = [it["name"] for it in report["items"]]
    check("有可写检查", "数据目录可写" in names, names)
    check("数据目录可写为正常",
          any(it["name"] == "数据目录可写" and it["status"] == upgrade.OK
              for it in report["items"]), report["items"])
    schema = [it for it in report["items"] if it["name"] == "结构版本"]
    check("有结构版本项", bool(schema), names)
    check("结构版本为正常", schema and schema[0]["status"] == upgrade.OK, schema)
    check("预检可开工", report["ready"] is True, report["counts"])
    check("带结论文本", report["overall_text"] in ("正常", "注意"), report["overall_text"])

    real_status = dbmigrate.status
    try:
        dbmigrate.status = lambda: {"exists": True, "current": 9,
                                    "target": dbmigrate.SCHEMA_VERSION, "pending": []}
        bad = upgrade.preflight()
        item = [it for it in bad["items"] if it["name"] == "结构版本"][0]
        check("库比程序新判异常", item["status"] == upgrade.BAD, item)
        check("库比程序新不允许开工", bad["ready"] is False)
        check("提示不要在此状态启动", "启动" in item["hint"], item["hint"])

        dbmigrate.status = lambda: {"exists": True, "current": 1,
                                    "target": dbmigrate.SCHEMA_VERSION, "pending": [2, 3]}
        pending = upgrade.preflight()
        item = [it for it in pending["items"] if it["name"] == "结构版本"][0]
        check("待迁移判正常", item["status"] == upgrade.OK, item)
        check("待迁移提示会自动备份", "备份" in item["hint"], item["hint"])
    finally:
        dbmigrate.status = real_status


def case_snapshot(tmp):
    print("\n[3] 快照")
    first = upgrade.create_snapshot("first")
    check("快照创建成功", first["ok"] is True, first)
    meta = first["meta"]
    check("元信息带版本", meta.get("version") == upgrade.APP_VERSION, meta.get("version"))
    check("元信息带设置项数", int(meta.get("settings_count") or 0) > 0, meta.get("settings_count"))
    check("目录里确有设置文件",
          os.path.exists(os.path.join(first["dir"], upgrade.SETTINGS_NAME)))
    saved = json.loads(open(os.path.join(first["dir"], upgrade.SETTINGS_NAME),
                            encoding="utf-8").read())
    check("设置文件是完整字典", isinstance(saved, dict) and "sftp_port" in saved, list(saved)[:5])

    time.sleep(1.05)
    second = upgrade.create_snapshot("second")
    rows = upgrade.list_snapshots()
    check("列表两条", len(rows) == 2, [r.get("name") for r in rows])
    check("新→旧排序", rows[0]["name"] == second["meta"]["name"], rows[0]["name"])
    check("可按键名取回", upgrade.get_snapshot(first["meta"]["name"]) is not None)
    check("latest 指向最新", upgrade.latest_snapshot()["name"] == second["meta"]["name"])

    for i in range(6):
        upgrade.create_snapshot("bulk%d" % i)
        time.sleep(0.05)
    rows = upgrade.list_snapshots()
    check("只保留最近 3 份（2.1.4 收紧）", len(rows) == upgrade.KEEP_SNAPSHOTS, len(rows))

    broken = os.path.join(upgrade.SNAPSHOT_ROOT, "broken-dir")
    os.makedirs(broken, exist_ok=True)
    check("坏目录被跳过", len(upgrade.list_snapshots()) == upgrade.KEEP_SNAPSHOTS)

    # 同名同秒不覆盖：直接给同一标签连续建两次
    a = upgrade.create_snapshot("same")
    b = upgrade.create_snapshot("same")
    check("同标签不覆盖", a["dir"] != b["dir"], (a["dir"], b["dir"]))


def case_rollback(tmp):
    print("\n[4] 回滚")
    key = "max_sessions_per_user"
    original = db.get_setting(key, "")
    snap = upgrade.create_snapshot("rollback-base")
    db.set_settings({key: "77"})
    check("已改成 77", db.get_setting(key) == "77")

    result = upgrade.rollback(name=snap["meta"]["name"], stage_exe=False)
    check("回滚成功", result["ok"] is True, result)
    check("设置被写回", db.get_setting(key) == original, db.get_setting(key))
    check("改动清单含该键", key in (result.get("changed") or []), result.get("changed"))
    check("无 exe 时提示设置已恢复", "设置已按快照恢复" in (result.get("note") or ""),
          result.get("note"))

    again = upgrade.rollback(name=snap["meta"]["name"], stage_exe=False)
    check("再回滚一次无改动", again["ok"] is True and again["changed"] == [], again)

    missing = upgrade.rollback(name="不存在-快照")
    check("不存在的快照报错", missing["ok"] is False and "没有可用快照" in missing["detail"],
          missing)

    empty_dir = os.path.join(upgrade.SNAPSHOT_ROOT, "empty-20260101-000000")
    os.makedirs(empty_dir, exist_ok=True)
    with open(os.path.join(empty_dir, upgrade.META_NAME), "w", encoding="utf-8") as fh:
        json.dump({"name": "empty-20260101-000000", "version": "2.0.9",
                   "created_at": "2026-01-01 00:00:00"}, fh)
    no_settings = upgrade.rollback(name="empty-20260101-000000", stage_exe=False)
    check("没有设置文件的快照拒绝回滚",
          no_settings["ok"] is False and "设置文件" in no_settings["detail"], no_settings)

    # exe 暂存：快照里放一个假 exe，回滚后应在 restore/ 下出现同内容文件
    exe_snap = upgrade.create_snapshot("with-exe")
    payload = b"MZ-fake-old-binary"
    with open(os.path.join(exe_snap["dir"], upgrade.EXE_NAME), "wb") as fh:
        fh.write(payload)
    staged = upgrade.rollback(name=exe_snap["meta"]["name"])
    check("exe 已暂存", bool(staged["exe_staged"]) and os.path.exists(staged["exe_staged"]),
          staged.get("exe_staged"))
    if staged.get("exe_staged"):
        check("暂存内容一致", open(staged["exe_staged"], "rb").read() == payload)
        check("提示停服务后替换", "停止服务后" in (staged.get("note") or ""), staged.get("note"))


def case_selfcheck(tmp):
    print("\n[5] 升级后自检")
    real_key, real_secret = upgrade.HOST_KEY_PATH, upgrade.SECRET_KEY_PATH
    tmp_dir = os.path.join(tmp, "keys")
    os.makedirs(tmp_dir, exist_ok=True)
    try:
        upgrade.HOST_KEY_PATH = os.path.join(tmp_dir, "host_key")
        upgrade.SECRET_KEY_PATH = os.path.join(tmp_dir, "secret.key")
        report = upgrade.self_check({"sftp": {"running": False},
                                     "ftp": {"running": False}})
        names = [it["name"] for it in report["items"]]
        check("覆盖七项检查", "数据库结构版本" in names and "主机密钥" in names
              and "管理员可登录" in names and "账号数一致" in names
              and any("端口被占用" in n for n in names) and "SFTP 服务" in names
              and "审计写入" in names, names)
        check("步骤清单七项（2.1.4 加能登录 / 账号数对）", len(report["steps"]) == 7,
              report["steps"])
        check("结构版本已到 6（2.0.16 保留策略列）", dbmigrate.SCHEMA_VERSION >= 6,
              dbmigrate.SCHEMA_VERSION)
        key_item = [it for it in report["items"] if it["name"] == "主机密钥"][0]
        check("密钥缺失判异常", key_item["status"] == upgrade.BAD, key_item)

        open(upgrade.HOST_KEY_PATH, "w", encoding="utf-8").write("key")
        report = upgrade.self_check({"sftp": {"running": True, "port": 2222},
                                     "ftp": {"running": False}})
        key_item = [it for it in report["items"] if it["name"] == "主机密钥"][0]
        check("缺审计密钥判注意", key_item["status"] == upgrade.WARN, key_item)
        open(upgrade.SECRET_KEY_PATH, "w", encoding="utf-8").write("secret")
        report = upgrade.self_check({"sftp": {"running": True, "port": 2222},
                                     "ftp": {"running": False}})
        key_item = [it for it in report["items"] if it["name"] == "主机密钥"][0]
        check("两把密钥都在判正常", key_item["status"] == upgrade.OK, key_item)
        svc = [it for it in report["items"] if it["name"] == "SFTP 服务"][0]
        check("SFTP 运行中判正常", svc["status"] == upgrade.OK, svc)
    finally:
        upgrade.HOST_KEY_PATH, upgrade.SECRET_KEY_PATH = real_key, real_secret

    db.set_settings({"ftp_enabled": "0"})
    report = upgrade.self_check({"sftp": {"running": True}, "ftp": {"running": False}})
    ftp = [it for it in report["items"] if it["name"] == "FTP 服务"][0]
    check("FTP 关闭不算故障", ftp["status"] == upgrade.OK and "已关闭" in ftp["value"], ftp)

    db.set_settings({"ftp_enabled": "1"})
    report = upgrade.self_check({"sftp": {"running": True}, "ftp": {"running": False}})
    ftp = [it for it in report["items"] if it["name"] == "FTP 服务"][0]
    check("FTP 该跑没跑判异常", ftp["status"] == upgrade.BAD, ftp)
    check("异常会拉低总体结论", report["overall"] == upgrade.BAD, report["overall"])

    report = upgrade.self_check({})
    svc = [it for it in report["items"] if it["name"] == "SFTP 服务"][0]
    check("没给服务状态判未知", svc["status"] == upgrade.UNKNOWN, svc)

    mig = [it for it in upgrade.self_check({})["items"] if it["name"] == "数据库结构版本"][0]
    check("结构版本项为正常", mig["status"] == upgrade.OK, mig)


def case_journal():
    print("\n[6] 台账")
    rows = upgrade.journal(50)
    actions = [r["action"] for r in rows]
    check("有快照记录", "snapshot" in actions, actions[:5])
    check("有回滚记录", "rollback" in actions, actions[:5])
    check("新→旧", rows[0]["ts"] >= rows[-1]["ts"], (rows[0]["ts"], rows[-1]["ts"]))
    check("记录带版本", all(r.get("version") for r in rows))

    with open(upgrade.JOURNAL_PATH, "a", encoding="utf-8") as fh:
        fh.write("这不是 JSON\n")
    rows = upgrade.journal(50)
    check("坏行被跳过", all(isinstance(r, dict) for r in rows) and bool(rows))
    check("限制条数生效", len(upgrade.journal(3)) <= 3, len(upgrade.journal(3)))


def case_wiring():
    print("\n[7] 路由与页面")
    routes = read(os.path.join("app", "web", "routes", "upgrade.py"))
    for ep in ("upgrade_page", "upgrade_snapshot", "upgrade_rollback", "upgrade_selfcheck"):
        check("路由含 %s" % ep, "def %s(" % ep in routes)
    check("路由注册模块", "from . import upgrade" in read(
        os.path.join("app", "web", "routes", "__init__.py")))
    html = read(os.path.join("app", "templates", "upgrade.html"))
    check("页面说明会保留什么", "升级会保留什么" in html)
    check("页面有四步流程", "四步流程" in html)
    check("页面有快照表单", "upgrade_snapshot" in html and "创建快照" in html)
    check("页面有回滚确认", "upgrade_rollback" in html and "confirm(" in html)
    check("页面有自检按钮", "upgrade_selfcheck" in html and "立即自检" in html)
    check("页面有台账表", "升级台账" in html)
    check("导航有安装与升级", "url_for('upgrade_page')" in read(
        os.path.join("app", "templates", "base.html")))
    check("代码里有 CSRF 令牌", "_csrf" in html)
    src = read(os.path.join("app", "upgrade.py"))
    check("回滚不动账号数据", "不动账号" in src)
    check("exe 只暂存不硬替", "无法覆盖自身 exe" in src)


def main():
    print("== 2.0.10 安装与升级体验测试 ==")
    with tempfile.TemporaryDirectory() as tmp:
        use_temp_store(tmp)
        case_plan()
        case_preflight()
        case_snapshot(tmp)
        case_rollback(tmp)
        case_selfcheck(tmp)
        case_journal()
        case_wiring()
    print("\n结果：%s" % ("全部通过" if not FAILS
                        else "失败 %d 项：%s" % (len(FAILS), FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
