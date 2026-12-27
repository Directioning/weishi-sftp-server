# -*- coding: utf-8 -*-
"""2.0.9 账号与权限批量治理测试。

覆盖点：
1. 筛选：按账号组 / 启用状态 / 到期天数 / 协议 / 并发区间；
2. 差异预览：只列真正会变的字段，值文本可读；
3. 执行：按快照改账号，只改差异字段，其它字段（组 / 密码 / 备注）不被动；
4. 批次记录：一条批次 + 一条审计，命中 / 改动 / 失败数对得上；
5. 回滚：按快照还原，回滚后不可重复回滚；缺失账号计为失败；
6. 批次明细 CSV 导出；
7. 数据库结构：batch_jobs 表存在，SCHEMA_VERSION 已升到 5（2.0.14 起含生命周期列）；
8. 路由与页面接线。
"""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import batch  # noqa: E402
from app import database as db  # noqa: E402
from app import dbmigrate  # noqa: E402

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS = []


def check(name, cond, detail=""):
    if cond:
        print("  [ok] %s" % name)
    else:
        print("  [FAIL] %s %s" % (name, detail))
        FAILS.append(name)


def read(rel):
    path = os.path.join(BASE, rel)
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def user(uid, name, **kw):
    row = {"id": uid, "username": name, "group_id": 1, "group_name": "g1",
           "perm_mode": "inherit", "permissions": 0, "deny_delete": 0,
           "deny_rename": 0, "deny_overwrite": 0, "pubkey_only": 0,
           "allow_sftp": 1, "allow_ftp": 0, "max_sessions": 0,
           "upload_kbps": 0, "download_kbps": 0, "enabled": 1,
           "expires_at": "", "note": "原备注"}
    row.update(kw)
    return row


def template(**kw):
    row = {"id": 1, "name": "只读审计", "perm_mode": "custom", "permissions": 1,
           "deny_delete": 1, "deny_rename": 1, "deny_overwrite": 1,
           "pubkey_only": 0, "allow_sftp": 1, "allow_ftp": 0,
           "max_sessions": 2, "upload_kbps": 0, "download_kbps": 0}
    row.update(kw)
    return row


def case_select():
    print("\n[1] 筛选")
    users = [
        user(1, "a", enabled=1, allow_sftp=1, allow_ftp=0, max_sessions=0),
        user(2, "b", enabled=0, allow_ftp=1, max_sessions=3),
        user(3, "c", enabled=1, allow_sftp=0, allow_ftp=0, max_sessions=0,
             expires_at="2026-12-28 10:00:00"),
        user(4, "d", group_id=2, enabled=1, expires_at="2027-06-01 00:00:00"),
    ]
    check("不限条件全命中", len(batch.select_users(users)) == 4)
    check("按组筛", [u["id"] for u in batch.select_users(users, group_id=2)] == [4])
    check("只看启用", [u["id"] for u in batch.select_users(users, only_enabled=True)]
          == [1, 3, 4])
    check("按协议 sftp（含双协议账号）",
          [u["id"] for u in batch.select_users(users, protocol="sftp")] == [1, 2, 4])
    check("按协议 ftp", [u["id"] for u in batch.select_users(users, protocol="ftp")] == [2])
    check("两种都没开", [u["id"] for u in batch.select_users(users, protocol="none")] == [3])
    near = [u["id"] for u in batch.select_users(users, expiring_days=1)]
    check("1 天内到期含今天", 3 in near, near)
    check("远期到期不在范围", 4 not in near, near)
    check("永久账号不算到期", 1 not in near, near)
    check("并发下限", [u["id"] for u in batch.select_users(users, max_sessions_from=2)]
          == [2])
    check("并发上限", [u["id"] for u in batch.select_users(users, max_sessions_to=5)]
          == [2])
    check("组合条件", [u["id"] for u in batch.select_users(
        users, group_id=1, only_enabled=True, protocol="sftp")] == [1])


def case_diff():
    print("\n[2] 差异预览")
    tpl = template()
    u = user(1, "a")
    changes = batch.diff_user(u, tpl)
    fields = [c["field"] for c in changes]
    check("只列会变的字段", "perm_mode" in fields and "deny_delete" in fields, fields)
    check("本来就一样的字段不出现", "allow_sftp" not in fields, fields)
    check("布尔值显示成开/关",
          [c["new"] for c in changes if c["field"] == "deny_delete"] == ["开"], changes)
    check("限速 0 显示为不限",
          batch.field_text("upload_kbps", 0) == "不限")
    check("并发显示带单位", batch.field_text("max_sessions", 3) == "3 个")
    same = user(1, "a", perm_mode="custom", permissions=1, deny_delete=1,
                deny_rename=1, deny_overwrite=1, max_sessions=2)
    check("完全一致时无差异", batch.diff_user(same, tpl) == [])
    plan = batch.preview([u, same], tpl)
    check("预览命中数", plan["count"] == 2, plan)
    check("预览改动数", plan["changed"] == 1, plan)
    check("预览无变化数", plan["unchanged"] == 1, plan)


def case_apply_and_rollback():
    print("\n[3] 执行 / 批次 / 回滚")
    db.init_db()
    uname = "batch_u_%d" % int(time.time() * 1000 % 1000000)
    gid = db.create_group(name="批量组_%s" % uname, root_dir=tempfile.gettempdir(),
                          permissions=0, quota_mb=0, description="测试")
    uid = db.create_user(username=uname, password_hash="x", group_id=gid,
                         perm_mode="inherit", permissions=0, enabled=1,
                         ip_allowlist="", max_sessions=0, note="手工备注")
    other = db.create_user(username=uname + "_2", password_hash="x", group_id=gid,
                           perm_mode="inherit", permissions=0, enabled=1,
                           ip_allowlist="", max_sessions=0, note="")
    db.update_user(uid, note="手工备注")
    tpl_id = db.save_perm_template("批量模板_%s" % uname, perm_mode="custom",
                                   permissions=3, deny_delete=1, deny_rename=1,
                                   deny_overwrite=1, pubkey_only=0, allow_sftp=1,
                                   allow_ftp=1, max_sessions=4, upload_kbps=100,
                                   download_kbps=0)
    tpl = db.get_perm_template(tpl_id)
    users = [db.get_user(uid), db.get_user(other)]

    plan = batch.preview(users, tpl)
    check("两个账号都要改", plan["changed"] == 2, plan["changed"])

    before = db.get_user(uid)
    result = batch.apply_template(users, tpl, admin="tester", ip="127.0.0.1")
    check("返回批次号", bool(result["batch_no"]), result)
    check("改动数 = 2", result["changed"] == 2, result)
    after = db.get_user(uid)
    check("权限位已改", int(after["permissions"]) == 3, after["permissions"])
    check("协议已改", int(after["allow_ftp"]) == 1)
    check("并发已改", int(after["max_sessions"]) == 4)
    check("限速已改", int(after["upload_kbps"]) == 100)
    check("备注不受影响", after["note"] == before["note"], after["note"])
    check("账号组不受影响", int(after["group_id"]) == int(before["group_id"]))

    job = db.get_batch_job(result["batch_no"])
    check("批次已入库", bool(job), result["batch_no"])
    check("批次快照含两个账号", len(json.loads(job["snapshot"])["users"]) == 2)
    check("批次未标记回滚", int(job["rolled_back"]) == 0)
    check("批次出现在列表", any(b["batch_no"] == result["batch_no"]
                              for b in batch.list_batches()))

    detail = batch.describe_batch(job)
    check("详情含逐账号改前值", len(detail["users"]) == 2 and detail["users"][0]["fields"],
          detail["users"][:1])

    rollback = batch.rollback(result["batch_no"], admin="tester")
    check("回滚成功", rollback["ok"] is True and rollback["restored"] == 2, rollback)
    restored = db.get_user(uid)
    check("权限位还原", int(restored["permissions"]) == int(before["permissions"]),
          restored["permissions"])
    check("协议还原", int(restored["allow_ftp"]) == int(before["allow_ftp"]))
    check("并发还原", int(restored["max_sessions"]) == int(before["max_sessions"]))
    check("批次标记已回滚", int(db.get_batch_job(result["batch_no"])["rolled_back"]) == 1)
    again = batch.rollback(result["batch_no"], admin="tester")
    check("不能重复回滚", again["ok"] is False and "已经回滚" in again["detail"], again)

    csv_text = batch.items_csv(db.get_batch_job(result["batch_no"]))
    check("CSV 有表头", csv_text.startswith("用户名,字段,改前,改后"), csv_text[:30])
    check("CSV 含账号行", uname in csv_text)

    missing = batch.rollback("不存在的批次", admin="tester")
    check("不存在的批次报错", missing["ok"] is False)


def case_audit():
    print("\n[4] 批次审计")
    db.flush_audit(timeout=5)
    rows, _total = db.list_logs(per_page=200, event="batch_apply")
    check("有 batch_apply 审计", bool(rows), len(rows))
    if rows:
        detail = rows[0].get("detail") or ""
        check("审计含批次号", "批次" in detail, detail[:60])
    rolled, _t2 = db.list_logs(per_page=200, event="batch_rollback")
    check("有 batch_rollback 审计", bool(rolled), len(rolled))


def case_schema():
    print("\n[5] 结构版本")
    check("SCHEMA_VERSION 已升到 6（2.0.16 保留策略列）", dbmigrate.SCHEMA_VERSION == 6,
      dbmigrate.SCHEMA_VERSION)
    hist = dbmigrate.applied_history()
    versions = [h["version"] for h in hist]
    check("迁移历史含 v3", 3 in versions, versions)
    names = " ".join(h["name"] for h in hist)
    check("v3 说明写明 batch_jobs", "batch_jobs" in names, names)


def case_wiring():
    print("\n[6] 路由与页面")
    routes = read(os.path.join("app", "web", "routes", "groups.py"))
    for ep in ("template_batch_preview", "template_batch_apply", "batches",
               "batch_detail", "batch_rollback", "batch_items_csv"):
        check("路由含 %s" % ep, "def %s(" % ep in routes)
    check("路由导入 batch 模块", "import batch" in routes)
    html = read(os.path.join("app", "templates", "batch_preview.html"))
    check("预览页有差异表", "将被改动" in html and "确认执行" in html)
    batches = read(os.path.join("app", "templates", "batches.html"))
    check("批次页有回滚状态", "可回滚" in batches and "已回滚" in batches)
    detail = read(os.path.join("app", "templates", "batch_detail.html"))
    check("详情页有回滚按钮", "一键回滚" in detail)
    base = read(os.path.join("app", "templates", "base.html"))
    check("导航有批量治理入口", "url_for('batches')" in base)
    meta = read(os.path.join("app", "templates", "templates.html"))
    check("模板页有批量套用入口", "template_batch_preview" in meta)


def main():
    print("== 2.0.9 账号与权限批量治理测试 ==")
    case_select()
    case_diff()
    case_apply_and_rollback()
    case_audit()
    case_schema()
    case_wiring()
    print("\n结果：%s" % ("全部通过" if not FAILS
                        else "失败 %d 项：%s" % (len(FAILS), FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
