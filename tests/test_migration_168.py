"""验证 1.6.7 旧库升级到 1.6.8 时，账号表原地补列且旧账号不丢。"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
DATA = tempfile.mkdtemp(prefix="weishi-migrate-168-")
os.environ["SFTP_DATA_DIR"] = DATA

DB = os.path.join(DATA, "sftp.db")
con = sqlite3.connect(DB)
con.execute(
    "CREATE TABLE users("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, "
    "group_id INTEGER, password_hash TEXT NOT NULL, perm_mode TEXT NOT NULL DEFAULT 'inherit', "
    "permissions INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1, "
    "ip_allowlist TEXT NOT NULL DEFAULT '', max_sessions INTEGER NOT NULL DEFAULT 0, "
    "note TEXT NOT NULL DEFAULT '', created_at TEXT, updated_at TEXT, last_login TEXT)"
)
con.execute(
    "INSERT INTO users(username, password_hash, perm_mode, permissions, enabled, note) "
    "VALUES('legacy', 'x', 'inherit', 7, 1, '旧账号')"
)
con.commit()
con.close()

from app import database as db  # noqa: E402

db.init_db()
with db.connect() as con:
    cols = [row["name"] for row in con.execute("PRAGMA table_info(users)").fetchall()]
assert {"deny_delete", "deny_rename", "deny_overwrite"}.issubset(set(cols)), cols
user = db.get_user_by_name("legacy")
assert user is not None and user["username"] == "legacy"
assert int(user["deny_delete"]) == 0 and int(user["deny_rename"]) == 0
assert int(user["deny_overwrite"]) == 0
assert db.get_setting("account_lock_scope", "") == "account_ip"
assert db.get_int_setting("bulk_op_threshold", 0) == 50
print("1.6.7 -> 1.6.8 migration ok:", cols)
