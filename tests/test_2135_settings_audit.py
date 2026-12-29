# -*- coding: utf-8 -*-
"""2.1.35 设置项可核验化：安全相关项的「当前生效值 / 来源 / 影响什么」。

ROADMAP 2.1.35 的验收口径：设置页每个安全相关项旁给出
「当前生效值 / 来源（默认 or 已改）/ 影响什么」，避免「以为开了其实没开」。

运行：python tests/test_2135_settings_audit.py
"""
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt2135-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import settings_meta  # noqa: E402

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


def main():
    # ------------------------------------------------------------------ 1. 选哪些项
    audit_keys = [item["key"] for item in settings_meta.ITEMS
                  if item["group"] in settings_meta.AUDIT_GROUPS]
    rows = settings_meta.audit_rows(db.get_settings(), None)
    ok("只覆盖安全相关分组（行数 %d / 应有 %d）" % (len(rows), len(audit_keys),
                                              ), len(rows) == len(audit_keys))
    ok("行内 key 不重复", len({row["key"] for row in rows}) == len(rows))
    ok("覆盖全部安全相关 key",
       {row["key"] for row in rows} == set(audit_keys))
    ok("未把非安全项混进来", all(item["group"] in settings_meta.AUDIT_GROUPS
                              for item in settings_meta.ITEMS if item["key"] in
                              {row["key"] for row in rows}))

    # ------------------------------------------------------------------ 2. 行内容
    for field in ("key", "label", "group", "current_text", "default_text",
                  "changed", "source", "source_text", "effect", "effect_text", "hint"):
        ok("每行都有 %s 字段" % field, all(field in row for row in rows))
    ok("source 只有 default / changed 两种",
       {row["source"] for row in rows} <= {"default", "changed"})
    ok("来源与 changed 一致",
       all((row["source"] == "changed") == bool(row["changed"]) for row in rows))
    ok("effect_text 与 effect 对得上",
       all(row["effect_text"] == settings_meta.effect_label(row["effect"]) for row in rows))
    ok("hint 非空（说明「影响什么」）", all(row["hint"].strip() for row in rows))

    # ------------------------------------------------------------------ 3. 默认值对照
    for key in ("ban_threshold", "max_auth_tries", "web_ban_threshold"):
        row = next(r for r in rows if r["key"] == key)
        ok("%s 默认值与 DEFAULT_SETTINGS 一致（%s）" % (key, row["default_text"]),
           row["default_text"] == str(config.DEFAULT_SETTINGS[key]))
    ok("拿不到库记录时一律标默认",
       all(row["source"] == "default" for row in rows))

    # ------------------------------------------------------------------ 4. 改过的项要标「已改」
    ok("写入前 ban_threshold 为默认", next(r for r in rows if r["key"] == "ban_threshold")["changed"] is False)
    db.set_settings({"ban_threshold": "9"})
    stored = db.get_setting_rows()
    rows2 = settings_meta.audit_rows(db.get_settings(), stored)
    row_ban = next(r for r in rows2 if r["key"] == "ban_threshold")
    ok("改了之后 changed=True", row_ban["changed"] is True)
    ok("改了之后来源写「已改（非默认）」", row_ban["source_text"] == "已改（非默认）", row_ban["source_text"])
    ok("改了之后当前值显示新值（9）", row_ban["current_text"] == "9", row_ban["current_text"])
    ok("改了之后仍能看到默认值（5）", row_ban["default_text"] == "5", row_ban["default_text"])
    ok("没改的项仍是默认",
       next(r for r in rows2 if r["key"] == "max_auth_tries")["changed"] is False)

    # 存了但存的是默认值 → 仍算默认（不把「点过保存」当「改过」）
    db.set_settings({"max_auth_tries": str(config.DEFAULT_SETTINGS["max_auth_tries"])})
    rows3 = settings_meta.audit_rows(db.get_settings(), db.get_setting_rows())
    ok("存进去的值等于默认值时仍标默认",
       next(r for r in rows3 if r["key"] == "max_auth_tries")["changed"] is False)

    # ------------------------------------------------------------------ 5. 密钥不摊明文
    db.set_settings({"alert_webhook_secret": "SuperSecretValue"})
    rows4 = settings_meta.audit_rows(db.get_settings(), db.get_setting_rows())
    row_secret = next(r for r in rows4 if r["key"] == "alert_webhook_secret")
    ok("密钥类不显示明文", "SuperSecretValue" not in row_secret["current_text"], row_secret["current_text"])
    ok("密钥类说明已配置且给字符数", "已配置" in row_secret["current_text"], row_secret["current_text"])
    ok("密钥类默认值显示为空", row_secret["default_text"] == "（空）", row_secret["default_text"])
    ok("非密钥字段照常显示", next(r for r in rows4 if r["key"] == "ban_threshold")["current_text"] == "9")

    # ------------------------------------------------------------------ 6. 分组与汇总
    groups = settings_meta.audit_groups(rows4)
    ok("分组顺序与 AUDIT_GROUPS 一致",
       [name for name, _ in groups] == [g for g in settings_meta.AUDIT_GROUPS
                                        if any(r["group"] == g for r in rows4)])
    flat = [row for _, bucket in groups for row in bucket]
    ok("分组不丢行也不重复", len(flat) == len(rows4))
    summary = settings_meta.audit_summary(rows4)
    ok("汇总总数正确", summary["total"] == len(rows4))
    ok("汇总已改数正确",
       summary["changed"] == sum(1 for r in rows4 if r["changed"]))
    ok("汇总默认数 = 总数 - 已改", summary["default"] == summary["total"] - summary["changed"])
    ok("汇总有一句人话", "项安全相关配置" in summary["text"], summary["text"])

    # ------------------------------------------------------------------ 7. get_setting_rows 只给存过的键
    raw = db.get_setting_rows()
    ok("get_setting_rows 含刚写入的键", {"ban_threshold", "max_auth_tries",
                                        "alert_webhook_secret"} <= set(raw))
    ok("get_setting_rows 与 get_settings 同源同值",
       all(str(db.get_settings()[key]) == str(raw[key]) for key in
           ("ban_threshold", "max_auth_tries", "alert_webhook_secret")))
    ok("get_settings 仍合并默认值", "sftp_port" in db.get_settings())

    # ------------------------------------------------------------------ 8. 页面接线
    from app.security import LoginGuard, hash_password

    class FakeSFTP:
        def status(self):
            return {"running": True, "host": "127.0.0.1", "port": 2222, "fingerprint": "-",
                    "sessions": 0, "started_at": time.time() - 60, "uptime_seconds": 60}

        def is_running(self):
            return True

        def online_sessions(self):
            return []

        def kick_session(self, sid):
            return False

        def kick_user(self, username):
            return 0

    class FakeFTP:
        def status(self):
            return {"running": False, "host": "0.0.0.0", "port": 21}

        def is_running(self):
            return False

    from app.web import create_app

    db.update_admin_password("admin", hash_password("AdminPass12345"))
    app = create_app(
        FakeSFTP(),
        LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
        LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"),
        runtime=None, ftp_app=FakeFTP(),
    )
    app.config["TESTING"] = True
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_csrf"] = "csrf-2135"
    client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                "_csrf": "csrf-2135"})
    page = client.get("/settings")
    body = page.get_data(as_text=True)
    ok("设置页可打开", page.status_code == 200, page.status_code)
    ok("设置页有「安全开关」卡片标题", "这些安全开关现在到底是怎么设的" in body)
    ok("卡片标注 2.1.35", "2.1.35" in body)
    ok("卡片说明来源含义", "来源" in body and "已改（非默认）" in body)
    ok("卡片列出具体配置键", "ban_threshold" in body and "max_auth_tries" in body)
    ok("卡片显示汇总句", "项安全相关配置" in body)
    audit_part = body.split("settings-audit")[-1]
    ok("审计表里不泄露密钥明文", "SuperSecretValue" not in audit_part)


try:
    main()
finally:
    import shutil
    shutil.rmtree(DATA, ignore_errors=True)

print()
print("结果：%d/%d 通过" % (PASS, PASS + FAIL))
sys.exit(0 if FAIL == 0 else 1)
