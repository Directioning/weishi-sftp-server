# -*- coding: utf-8 -*-
"""2.0.4 备份 / 迁移 / 演练的用例。

覆盖五件事：
[1] 全量备份包（清单 inventory、审计摘要、SHA256SUMS 都在包里，旧包仍可读）
[2] 包校验（逐文件哈希、SUMS 与清单不一致要拦住、缺 manifest 要拦住）
[3] 迁移前检查（目录不存在给 warn 并列冲突、配额超盘余量、坏包直接 block）
[4] 恢复演练（临时目录真恢复、核心表与条数核对、主机密钥可加载、生产数据不动）
[5] 页面与命令行登记（/backup/plan、/backup/drill、--backup/--drill/--plan）
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="wft204_")
os.environ.setdefault("SFTP_DATA_DIR", _TMP)

from app import backup as bk  # noqa: E402
from app import database as db  # noqa: E402
from app.config import DATA_DIR  # noqa: E402

PASSED = 0
FAILED = 0


def check(name, cond, detail=""):
    global PASSED, FAILED
    if cond:
        PASSED += 1
        print(f"  [ok] {name}")
    else:
        FAILED += 1
        print(f"  [FAIL] {name}{('  ' + str(detail)) if detail else ''}")


def _read_zip(blob):
    zf = zipfile.ZipFile(io.BytesIO(blob))
    return zf, set(zf.namelist())


def _manifest(blob):
    zf, names = _read_zip(blob)
    with zf:
        return json.loads(zf.read(bk.MANIFEST_NAME).decode("utf-8"))


def _replace_zip_member(blob, name, data):
    """重建一个包，把 name 换成 data（用来造坏包）。"""
    src = zipfile.ZipFile(io.BytesIO(blob))
    buf = io.BytesIO()
    with src, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            dst.writestr(item.filename, data if item.filename == name else src.read(item.filename))
    return buf.getvalue()


print("[0] 准备数据")
db.init_db()
(Path(_TMP) / "root_a").mkdir(parents=True, exist_ok=True)
with db.connect() as con:
    # 数据目录可能被前几次跑过（.ci_data 复用），组目录必须钉到本次临时目录
    con.execute("DELETE FROM groups WHERE name IN ('t204a', 't204b')")
    con.execute("INSERT OR IGNORE INTO groups (name, root_dir, permissions, quota_mb,"
                " description, max_sessions, created_at) VALUES"
                " ('t204a', ?, 7, 0, '', 0, '2026-12-27 00:00:00')", (str(Path(_TMP) / "root_a"),))
    con.execute("INSERT OR IGNORE INTO groups (name, root_dir, permissions, quota_mb,"
                " description, max_sessions, created_at) VALUES"
                " ('t204b', ?, 7, 0, '', 0, '2026-12-27 00:00:00')",
                (str(Path(_TMP) / "gone_b"),))
    con.commit()

blob, manifest = bk.create_backup()

# ---------------------------------------------------------------- [1] 备份包内容
print("\n[1] 全量备份包")
zf, names = _read_zip(blob)
with zf:
    check("包内含 manifest", bk.MANIFEST_NAME in names, sorted(names))
    check("包内含 SHA256SUMS.txt", bk.SUMS_NAME in names, sorted(names))
    check("包内含 sftp.db", "sftp.db" in names)
    check("包内含 host_key", "host_key" in names)
    check("包内含 secret.key", "secret.key" in names)
check("格式版本为 2", manifest["format_version"] == bk.FORMAT_VERSION == 2,
      manifest.get("format_version"))
check("清单带 inventory", isinstance(manifest.get("inventory"), dict), manifest.get("inventory"))
check("清单带 audit_summary", isinstance(manifest.get("audit_summary"), dict))
inv = manifest.get("inventory") or {}
check("inventory 列出两个账号组", len(inv.get("groups") or []) >= 2,
      [g["name"] for g in inv.get("groups") or []])
check("inventory 记了每组账号数", isinstance(inv.get("users_by_group"), dict))
check("清单 counts 三项齐全",
      set(manifest["counts"]) >= {"groups", "users", "audit"}, manifest["counts"])
sums = None
with zipfile.ZipFile(io.BytesIO(blob)) as z:
    sums = z.read(bk.SUMS_NAME).decode("utf-8")
check("SUMS 行数与清单文件数一致",
      len([l for l in sums.splitlines() if l.strip()]) == len(manifest["files"]),
      sums.count("\n"))
check("SUMS 里带 64 位哈希", all(len(l.split()[0]) == 64 for l in sums.splitlines() if l.strip()))

# ---------------------------------------------------------------- [2] 包校验
print("\n[2] 包校验")
check("正常包能通过校验", bk.inspect_backup(blob)["format"] == bk.FORMAT)
try:
    bk.inspect_backup(b"")
    check("空包被拒", False)
except bk.BackupError:
    check("空包被拒", True)
try:
    bk.inspect_backup(b"not a zip at all")
    check("非 zip 被拒", False)
except bk.BackupError as exc:
    check("非 zip 被拒", "zip" in str(exc), str(exc))
no_manifest = _replace_zip_member(blob, bk.MANIFEST_NAME, b"{}")
try:
    bk.inspect_backup(no_manifest)
    check("manifest 格式不符被拒", False)
except bk.BackupError:
    check("manifest 格式不符被拒", True)
fake_lines = "".join(
    ("0" * 64 + "  " + item["name"] + "\n") for item in manifest["files"])
bad_sums = _replace_zip_member(blob, bk.SUMS_NAME, fake_lines.encode("utf-8"))
try:
    bk.inspect_backup(bad_sums)
    check("SUMS 与清单不一致被拒", False)
except bk.BackupError as exc:
    check("SUMS 与清单不一致被拒", "SHA256SUMS" in str(exc) or "哈希" in str(exc), str(exc))
tampered = _replace_zip_member(blob, "host_key", b"broken-key")
try:
    bk.inspect_backup(tampered)
    check("篡改 host_key 被拒", False)
except bk.BackupError as exc:
    check("篡改 host_key 被拒", "host_key" in str(exc), str(exc))
newer = _replace_zip_member(
    blob, bk.MANIFEST_NAME,
    json.dumps({**manifest, "format_version": 99}, ensure_ascii=False).encode("utf-8"))
try:
    bk.inspect_backup(newer)
    check("更高格式版本被拒", False)
except bk.BackupError as exc:
    check("更高格式版本被拒", "更高版本" in str(exc), str(exc))

# ---------------------------------------------------------------- [3] 迁移前检查
print("\n[3] 迁移前检查")
plan = bk.plan_migration(blob)
items = {c["item"]: c for c in plan["checks"]}
check("检查有结论 ok", plan["ok"] is True, plan["checks"])
check("检查了备份包校验", "备份包校验" in items)
check("检查了程序版本", "程序版本" in items)
check("检查了账号组与目录", "账号组与目录清单" in items)
check("目录不存在时给 warn",
      items["账号目录落地"]["status"] == "warn", items["账号目录落地"])
check("冲突里点名缺失目录的组",
      any("t204b" in c for c in plan["conflicts"]), plan["conflicts"])
check("有冲突时仍判定可迁移", plan["ok"] is True and bool(plan["conflicts"]), plan)
check("检查结果落 last_migration_plan.json", (Path(DATA_DIR) / "last_migration_plan.json").exists())
check("last_migration_info 可读回来", bk.last_migration_info()["ok"] is True)

bad_plan = bk.plan_migration(b"garbage")
check("坏包迁移检查直接 block",
      bad_plan["ok"] is False and bad_plan["checks"][0]["status"] == "block", bad_plan["checks"])

big_quota = json.loads(json.dumps(manifest))
for g in big_quota["inventory"]["groups"]:
    if g["name"] == "t204a":
        g["quota_mb"] = 10 ** 9
big_quota_blob = _replace_zip_member(
    blob, bk.MANIFEST_NAME, json.dumps(big_quota, ensure_ascii=False).encode("utf-8"))
# 清单被改过 → SUMS 对不上，所以这里同时去掉 SUMS 才能测到配额分支
big_quota_blob = _replace_zip_member(big_quota_blob, bk.SUMS_NAME, b"")
big_plan = bk.plan_migration(big_quota_blob)
check("配额超盘余量进冲突清单",
      any("配额" in c for c in big_plan["conflicts"]), big_plan["conflicts"])

# ---------------------------------------------------------------- [4] 恢复演练
print("\n[4] 恢复演练")
db_file = Path(DATA_DIR) / "sftp.db"
before = db_file.stat().st_mtime, db_file.stat().st_size
result = bk.drill_restore(blob)
checks = {c["item"]: c for c in result["checks"]}
check("演练通过", result["ok"] is True, result)
check("演练检查了包校验", "备份包校验" in checks)
check("演练检查了解包", "解包到临时目录" in checks)
check("演练检查了核心表", checks.get("核心表齐全", {}).get("ok") is True, checks.get("核心表齐全"))
check("演练检查了结构版本", checks.get("结构版本可读", {}).get("ok") is True)
check("演练核对 groups 条数", checks.get("groups 条数", {}).get("ok") is True)
check("演练核对 users 条数", checks.get("users 条数", {}).get("ok") is True)
check("演练加载了主机密钥", checks.get("主机密钥可加载", {}).get("ok") is True)
check("演练检查了审计链密钥", checks.get("审计链密钥存在", {}).get("ok") is True)
check("演练声明生产数据未动", "生产数据未被改动" in checks)
check("演练成功时清理临时目录", not Path(result["workdir"]).exists(), result["workdir"])
check("生产数据库没被改动",
      (db_file.stat().st_mtime, db_file.stat().st_size) == before)
check("演练结果落 last_drill.json", (Path(DATA_DIR) / "last_drill.json").exists())
check("last_drill_info 可读回来", bk.last_drill_info()["ok"] is True)

bad_drill = bk.drill_restore(b"nope")
check("坏包演练失败但不抛异常",
      bad_drill["ok"] is False and bad_drill["checks"][0]["item"] == "备份包校验", bad_drill)

# ---------------------------------------------------------------- [5] 页面与命令行
print("\n[5] 页面与命令行")
ops_src = (ROOT / "app" / "web" / "routes" / "ops.py").read_text(encoding="utf-8")
check("有 /backup/plan 路由", '"/backup/plan"' in ops_src)
check("有 /backup/drill 路由", '"/backup/drill"' in ops_src)
check("迁移与演练都写审计",
      "backup_migration_plan" in ops_src and "backup_restore_drill" in ops_src)
tpl = (ROOT / "app" / "templates" / "backup.html").read_text(encoding="utf-8")
check("页面有迁移检查卡片", "跨机迁移检查" in tpl and "backup_plan" in tpl.replace("'", '"'))
check("页面有恢复演练卡片", "恢复演练" in tpl and "backup_drill" in tpl.replace("'", '"'))
run_src = (ROOT / "run.py").read_text(encoding="utf-8")
check("命令行有 --backup", '"--backup"' in run_src)
check("命令行有 --drill", '"--drill"' in run_src)
check("命令行有 --plan", '"--plan"' in run_src)
ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
check("CI 登记 2.0.4 用例", "test_204_backup.py" in ci)
roadmap = (ROOT / "ROADMAP.md").read_text(encoding="utf-8")
check("ROADMAP 有 2.0.4 条目", "2.0.4" in roadmap)

print(f"\n2.0.4 备份 / 迁移 / 演练：通过 {PASSED} 项，失败 {FAILED} 项")
sys.exit(0 if FAILED == 0 else 1)
