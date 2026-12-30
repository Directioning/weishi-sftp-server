"""SQLite 数据层：账号组、账号、审计日志、系统设置、管理员。"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import queue
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .config import DB_PATH, DEFAULT_SETTINGS, ensure_dirs

log = logging.getLogger("database")

SCHEMA = """
CREATE TABLE IF NOT EXISTS groups (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE,
    root_dir      TEXT NOT NULL,
    permissions   INTEGER NOT NULL DEFAULT 7,
    quota_mb      INTEGER NOT NULL DEFAULT 0,
    description   TEXT NOT NULL DEFAULT '',
    max_sessions  INTEGER NOT NULL DEFAULT 0,
    -- 2.0.1：账号组带宽共享池（KB/s，0 表示组不额外限速）
    max_kbps      INTEGER NOT NULL DEFAULT 0,
    -- 1.9.16（#37）：按账号组限制上传扩展名；空串表示不限
    upload_allow_exts TEXT NOT NULL DEFAULT '',
    upload_deny_exts  TEXT NOT NULL DEFAULT '',
    -- 2.0.16：按账号组的文件保留天数（0 表示继承全局默认 / 不启用）
    retention_days    INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    group_id      INTEGER REFERENCES groups(id) ON DELETE SET NULL,
    password_hash TEXT NOT NULL,
    perm_mode     TEXT NOT NULL DEFAULT 'inherit',   -- inherit / custom
    permissions   INTEGER NOT NULL DEFAULT 0,
    enabled       INTEGER NOT NULL DEFAULT 1,
    ip_allowlist  TEXT NOT NULL DEFAULT '',
    max_sessions  INTEGER NOT NULL DEFAULT 0,
    pubkey_only   INTEGER NOT NULL DEFAULT 0,
    deny_delete   INTEGER NOT NULL DEFAULT 0,
    deny_rename   INTEGER NOT NULL DEFAULT 0,
    deny_overwrite INTEGER NOT NULL DEFAULT 0,
    allow_sftp    INTEGER NOT NULL DEFAULT 1,
    allow_ftp     INTEGER NOT NULL DEFAULT 0,
    note          TEXT NOT NULL DEFAULT '',
    expires_at    TEXT NOT NULL DEFAULT '',           -- 1.9.7 到期时间，空为永久
    upload_kbps   INTEGER NOT NULL DEFAULT 0,         -- 1.9.7 上传限速 KB/s，0 不限
    download_kbps INTEGER NOT NULL DEFAULT 0,         -- 1.9.7 下载限速 KB/s，0 不限
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    -- 2.0.14 生命周期：到期提醒只发一次；停用原因供页面按原因分组
    expire_warned_at  TEXT NOT NULL DEFAULT '',
    disabled_reason   TEXT NOT NULL DEFAULT '',
    last_login    TEXT
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       TEXT NOT NULL,
    event    TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    ip       TEXT NOT NULL DEFAULT '',
    path     TEXT NOT NULL DEFAULT '',
    detail   TEXT NOT NULL DEFAULT '',
    success  INTEGER NOT NULL DEFAULT 1,
    prev_hash TEXT NOT NULL DEFAULT '',
    row_hash  TEXT NOT NULL DEFAULT '',
    event_uid TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS security_bans (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    scope      TEXT NOT NULL DEFAULT 'sftp',
    ip         TEXT NOT NULL,
    strikes    INTEGER NOT NULL DEFAULT 1,
    failures   INTEGER NOT NULL DEFAULT 0,
    banned_at  REAL NOT NULL,
    until      REAL NOT NULL DEFAULT 0,
    permanent  INTEGER NOT NULL DEFAULT 0,
    username   TEXT NOT NULL DEFAULT '',
    reason     TEXT NOT NULL DEFAULT '',
    UNIQUE(scope, ip)
);

CREATE TABLE IF NOT EXISTS admins (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    password_changed_at TEXT,
    last_login    TEXT,
    created_at    TEXT NOT NULL,
    display_name  TEXT NOT NULL DEFAULT 'admin',
    totp_secret   TEXT NOT NULL DEFAULT '',
    totp_enabled  INTEGER NOT NULL DEFAULT 0,
    totp_recovery TEXT NOT NULL DEFAULT '',
    totp_last_step INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS storage_samples (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    drive      TEXT NOT NULL,
    sampled_at INTEGER NOT NULL,
    total      INTEGER NOT NULL,
    used       INTEGER NOT NULL,
    free       INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS user_public_keys (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key_type   TEXT NOT NULL,
    key_data   TEXT NOT NULL,
    comment    TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_used  TEXT
);
CREATE INDEX IF NOT EXISTS idx_user_public_keys_user ON user_public_keys(user_id);

CREATE TABLE IF NOT EXISTS permanent_bans (
    ip         TEXT PRIMARY KEY,
    reason     TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL,
    active     INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS recycle_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    original_path TEXT NOT NULL,
    name          TEXT NOT NULL,
    kind          TEXT NOT NULL DEFAULT 'file',
    size          INTEGER NOT NULL DEFAULT 0,
    reason        TEXT NOT NULL DEFAULT 'delete',
    username      TEXT NOT NULL DEFAULT '',
    stored_path   TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    restored_at   TEXT
);

-- 1.9.9：覆盖前版本快照登记表。文件落在 versions/ 下，这里只记元信息（含 SHA256），
-- 管理台据此列出、下载、恢复、清理；目录里没有登记的快照仍按“孤儿”忽略。
CREATE TABLE IF NOT EXISTS version_snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id    TEXT    NOT NULL DEFAULT '',
    vpath       TEXT    NOT NULL,
    stored_path TEXT    NOT NULL,
    size        INTEGER NOT NULL DEFAULT 0,
    sha256      TEXT    NOT NULL DEFAULT '',
    username    TEXT    NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL
);

-- 1.9.11：账号权限模板。模板是“拷贝应用”，不和学习账号保持联动，
-- 避免改模板时把一批在用的账号悄悄改掉。
CREATE TABLE IF NOT EXISTS perm_templates (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL UNIQUE,
    perm_mode       TEXT    NOT NULL DEFAULT 'inherit',
    permissions     INTEGER NOT NULL DEFAULT 0,
    deny_delete     INTEGER NOT NULL DEFAULT 0,
    deny_rename     INTEGER NOT NULL DEFAULT 0,
    deny_overwrite  INTEGER NOT NULL DEFAULT 0,
    pubkey_only     INTEGER NOT NULL DEFAULT 0,
    allow_sftp      INTEGER NOT NULL DEFAULT 1,
    allow_ftp       INTEGER NOT NULL DEFAULT 0,
    max_sessions    INTEGER NOT NULL DEFAULT 0,
    upload_kbps     INTEGER NOT NULL DEFAULT 0,
    download_kbps   INTEGER NOT NULL DEFAULT 0,
    note            TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_logs(ts DESC);
-- 2.0.13：按账号 / 事件各自的复合索引，百万行量级下「账号 + 时间」「事件 + 时间」两路筛选不再全表扫
CREATE INDEX IF NOT EXISTS idx_audit_user_ts ON audit_logs(username, ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action_ts ON audit_logs(event, ts DESC);
CREATE INDEX IF NOT EXISTS idx_version_path ON version_snapshots(group_id, vpath, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_perm_template_name ON perm_templates(name);
-- 1.9.12：按账号按天累计的上下行流量。只存日粒度，月/年靠区间查询汇总，
-- 避免每个账号再维护一份月表导致口径不一致。
CREATE TABLE IF NOT EXISTS traffic_daily (
    username    TEXT    NOT NULL,
    day         TEXT    NOT NULL,          -- 本地日期 YYYY-MM-DD
    up_bytes    INTEGER NOT NULL DEFAULT 0,
    down_bytes  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (username, day)
);
-- 1.9.8：每条审计事件带唯一标识，补写与重启回读都按它去重，避免重复入库。
-- 1.9.20（#70）：这个索引不能放在 SCHEMA 里——老库的 audit_logs 还没有 event_uid 列，
-- executescript 建索引会直接失败；改由 _apply_schema 在补列之后再建（见下面的 ALTER 段）。
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_logs(username);
CREATE INDEX IF NOT EXISTS idx_storage_drive_time ON storage_samples(drive, sampled_at);
CREATE INDEX IF NOT EXISTS idx_security_bans_scope ON security_bans(scope, until);
-- 1.9.12：流量按天倒序翻页 / 清理历史
CREATE INDEX IF NOT EXISTS idx_traffic_day ON traffic_daily(day);
-- 1.9.14（审查意见 #38）：未完成上传登记。每次上传开始写一行，正常结束就删掉，
-- 异常中断/服务重启会留下 state='broken' 的行，管理台据此显示「未完成上传」并清理。
CREATE TABLE IF NOT EXISTS pending_uploads (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    username    TEXT    NOT NULL DEFAULT '',
    protocol    TEXT    NOT NULL DEFAULT '',
    vpath       TEXT    NOT NULL DEFAULT '',   -- 虚拟路径（展示用）
    local_path  TEXT    NOT NULL DEFAULT '',   -- 真实落盘路径（清理用）
    bytes_done  INTEGER NOT NULL DEFAULT 0,    -- 已写入字节
    started_at  TEXT    NOT NULL DEFAULT '',
    updated_at  TEXT    NOT NULL DEFAULT '',
    state       TEXT    NOT NULL DEFAULT 'running'  -- running / broken
);
CREATE INDEX IF NOT EXISTS idx_pending_state ON pending_uploads(state, id DESC);

-- 1.9.15（审查意见 #33）：一个账号可映射多个授权目录。主目录仍是账号组根目录（挂在 /），
-- 这里登记的是额外目录，各自挂到 /<name>，客户端看到一棵统一的树。
CREATE TABLE IF NOT EXISTS user_roots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name        TEXT    NOT NULL,              -- 挂载名，即 /<name>
    path        TEXT    NOT NULL,              -- 真实目录绝对路径
    created_at  TEXT    NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_user_roots_user ON user_roots(user_id, name);
CREATE INDEX IF NOT EXISTS idx_user_roots_user_id ON user_roots(user_id);
-- 2.0.9：批量治理批次。一次批量操作一条记录，snapshot 存「改动前的字段值」，
-- 回滚直接按快照写回，不依赖审计日志反解；rolled_back 置 1 后不允许重复回滚。
CREATE TABLE IF NOT EXISTS batch_jobs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_no       TEXT    NOT NULL UNIQUE,
    action         TEXT    NOT NULL,
    admin          TEXT    NOT NULL DEFAULT '',
    template_name  TEXT    NOT NULL DEFAULT '',
    target_count   INTEGER NOT NULL DEFAULT 0,
    changed_count  INTEGER NOT NULL DEFAULT 0,
    skipped_count  INTEGER NOT NULL DEFAULT 0,
    summary        TEXT    NOT NULL DEFAULT '',
    snapshot       TEXT    NOT NULL DEFAULT '{}',
    rolled_back    INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_batch_created ON batch_jobs(created_at DESC);
"""


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    ensure_dirs()
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA synchronous = NORMAL")
    try:
        yield con
        con.commit()
    finally:
        con.close()


def _apply_schema(con: sqlite3.Connection) -> None:
    """1.9.20（审查意见 #70）：基线结构 = 建表 + 历史列补齐 + 默认设置。

    整段保持幂等（CREATE IF NOT EXISTS、PRAGMA table_info 判断补列、默认值只在缺时写入），
    因此在新库、老库、已迁移库上重复执行结果一致；它现在是迁移步骤 v1 的实现，
    由 dbmigrate.upgrade() 负责记录版本与跑前备份。
    """
    con.executescript(SCHEMA)
    # 兼容 1.2.x 及更早数据库：增加管理员密码变更时间，用于使旧会话失效
    admin_cols = [row["name"] for row in
                  con.execute("PRAGMA table_info(admins)").fetchall()]
    if "password_changed_at" not in admin_cols:
        con.execute("ALTER TABLE admins ADD COLUMN password_changed_at TEXT")
    for col, ddl in (
        ("display_name", "TEXT NOT NULL DEFAULT 'admin'"),
        ("totp_secret", "TEXT NOT NULL DEFAULT ''"),
        ("totp_enabled", "INTEGER NOT NULL DEFAULT 0"),
        ("totp_recovery", "TEXT NOT NULL DEFAULT ''"),
        ("totp_last_step", "INTEGER NOT NULL DEFAULT 0"),
        # 1.9.0 管理员角色：owner 全部权限，auditor 只读审计
        ("role", "TEXT NOT NULL DEFAULT 'owner'"),
    ):
        if col not in admin_cols:
            con.execute(f"ALTER TABLE admins ADD COLUMN {col} {ddl}")
    con.execute("UPDATE admins SET display_name='admin' WHERE display_name=''")
    con.execute("UPDATE admins SET role='owner' WHERE role IS NULL OR role=''")
    # 至少保留一个 owner：历史库里角色字段解绑时兜底
    if not con.execute("SELECT COUNT(*) AS c FROM admins WHERE role='owner'"
                       ).fetchone()["c"]:
        first = con.execute("SELECT id FROM admins ORDER BY id LIMIT 1").fetchone()
        if first:
            con.execute("UPDATE admins SET role='owner' WHERE id=?", (first["id"],))
    # 1.6.8 账号级备份防篡改开关；旧库原地补列，已有账号默认保持原行为
    user_cols = [row["name"] for row in
                 con.execute("PRAGMA table_info(users)").fetchall()]
    for col, ddl in (
        ("deny_delete", "INTEGER NOT NULL DEFAULT 0"),
        ("deny_rename", "INTEGER NOT NULL DEFAULT 0"),
        ("deny_overwrite", "INTEGER NOT NULL DEFAULT 0"),
        ("pubkey_only", "INTEGER NOT NULL DEFAULT 0"),
        # 1.7.0 协议开关：老账号保持“仅 SFTP”，FTP 需在账号页手动开启
        ("allow_sftp", "INTEGER NOT NULL DEFAULT 1"),
        ("allow_ftp", "INTEGER NOT NULL DEFAULT 0"),
        # 1.9.7 有效期与上传/下载限速；老账号补列后保持“永久 + 不限速”
        ("expires_at", "TEXT NOT NULL DEFAULT ''"),
        ("upload_kbps", "INTEGER NOT NULL DEFAULT 0"),
        ("download_kbps", "INTEGER NOT NULL DEFAULT 0"),
        # 2.0.14 生命周期：到期提醒标记与停用原因
        ("expire_warned_at", "TEXT NOT NULL DEFAULT ''"),
        ("disabled_reason", "TEXT NOT NULL DEFAULT ''"),
    ):
        if col not in user_cols:
            con.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
    # 1.9.12：账号组级并发上限；老库补列后默认 0（不限），保持原行为
    group_cols = [row["name"] for row in
                  con.execute("PRAGMA table_info(groups)").fetchall()]
    if "max_sessions" not in group_cols:
        con.execute("ALTER TABLE groups ADD COLUMN max_sessions INTEGER NOT NULL DEFAULT 0")
    # 2.0.16：账号组文件保留天数；0 表示继承全局默认（默认不启用）
    if "retention_days" not in group_cols:
        con.execute("ALTER TABLE groups ADD COLUMN retention_days INTEGER NOT NULL DEFAULT 0")
    # 1.9.16（#37）：账号组上传扩展名白/黑名单，老库补列后默认空（不限）
    for col in ("upload_allow_exts", "upload_deny_exts"):
        if col not in group_cols:
            con.execute(f"ALTER TABLE groups ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    # 1.6.9 审计哈希链
    audit_cols = [row["name"] for row in
                  con.execute("PRAGMA table_info(audit_logs)").fetchall()]
    for col, ddl in (("prev_hash", "TEXT NOT NULL DEFAULT ''"),
                     ("row_hash", "TEXT NOT NULL DEFAULT ''"),
                     # 1.9.8：事件唯一标识，补写/重启回读按它去重
                     ("event_uid", "TEXT NOT NULL DEFAULT ''")):
        if col not in audit_cols:
            con.execute(f"ALTER TABLE audit_logs ADD COLUMN {col} {ddl}")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_audit_uid "
                "ON audit_logs(event_uid) WHERE event_uid <> ''")
    _backfill_audit_chain(con)
    con.execute(
        "UPDATE admins SET password_changed_at=COALESCE(password_changed_at, created_at, ?) "
        "WHERE password_changed_at IS NULL", (now_str(),)
    )
    for key, value in DEFAULT_SETTINGS.items():
        con.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO NOTHING", (key, value)
        )
    # 1.7.0 早期构建把 FTP 默认设为关闭，升级后用户常以为“FTP 不会自动启动”。
    # 这里做一次迁移：把已有安装的 ftp_enabled 置为 1，之后用户在管理台
    # 手动“停止 FTP”仍会把值写回 0，不会被这条迁移覆盖。
    if con.execute("SELECT COUNT(*) AS c FROM settings WHERE key='ftp_default_on_migrated'"
                   ).fetchone()["c"] == 0:
        con.execute("INSERT INTO settings(key, value) VALUES('ftp_default_on_migrated', '1')")
        con.execute("UPDATE settings SET value='1' WHERE key='ftp_enabled'")


def init_db() -> dict[str, Any]:
    """建库建表、执行结构迁移；首次运行生成管理员账号。返回初始化信息。"""
    info: dict[str, Any] = {"created_admin": None}
    from .security import hash_password  # 延迟导入避免循环依赖
    from . import dbmigrate

    restore_from = ""
    with connect() as con:
        migration = dbmigrate.upgrade(con, dbmigrate.SCHEMA_VERSION, baseline=_apply_schema)
    info["migration"] = migration
    if not migration.get("ok", True):
        # 迁移失败：把备份覆盖回主库，随后按旧结构继续启动（数据优先于结构）
        restore_from = migration.get("need_restore") or ""
        if restore_from and dbmigrate.restore_backup(restore_from):
            log.error("结构迁移失败，已回滚到迁移前备份：%s", migration.get("detail"))
        else:
            log.error("结构迁移失败且未能回滚：%s", migration.get("detail"))

    # 首次运行生成 admin 账号
    with connect() as con:
        row = con.execute("SELECT COUNT(*) AS c FROM admins").fetchone()
        if row["c"] == 0:
            import secrets
            import string
            pwd = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(14))
            con.execute(
                "INSERT INTO admins(username, password_hash, password_changed_at, created_at) "
                "VALUES(?,?,?,?)",
                ("admin", hash_password(pwd), now_str(), now_str()),
            )
            info["created_admin"] = {"username": "admin", "password": pwd}
    # 1.9.8：启动即回读上次异常期间落盘的审计事件（按 uid 去重，重复启动不重复入库）
    try:
        info["audit_recovered"] = recover_spilled_audit()
    except Exception:  # noqa: BLE001 - 回读失败不能影响服务启动
        log.exception("审计应急文件回读异常")
    return info


# ---------------------------------------------------------------- 设置

def get_setting(key: str, default: str | None = None) -> str:
    with connect() as con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row:
        return row["value"]
    return default if default is not None else DEFAULT_SETTINGS.get(key, "")


def get_settings() -> dict[str, str]:
    values = dict(DEFAULT_SETTINGS)
    with connect() as con:
        for row in con.execute("SELECT key, value FROM settings"):
            values[row["key"]] = row["value"]
    return values


def get_setting_rows() -> dict[str, str]:
    """2.1.35：只返回库里真正存过的键值（不含默认值合并）。

    ``get_settings()`` 把默认值一起合并回来，看不出「这项是默认还是被改过」；
    设置页要标「来源：默认 / 已改」，所以另给一个只读库内记录的入口。
    """
    rows = {}
    with connect() as con:
        for row in con.execute("SELECT key, value FROM settings"):
            rows[row["key"]] = row["value"]
    return rows


def set_settings(values: dict[str, str]) -> None:
    with connect() as con:
        for key, value in values.items():
            con.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value))
            )


def get_int_setting(key: str, fallback: int = 0) -> int:
    try:
        return int(get_setting(key))
    except (TypeError, ValueError):
        return fallback


# ---------------------------------------------------------------- 持久化封禁

def load_security_bans(scope: str = "sftp") -> list[dict[str, Any]]:
    """读取指定范围的封禁历史；包含已到期记录，用于保留递增封禁次数。"""
    with connect() as con:
        rows = con.execute(
            "SELECT ip, strikes, failures, banned_at, until, permanent, username, reason "
            "FROM security_bans WHERE scope=? ORDER BY banned_at DESC", (scope,)
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_security_ban(scope: str, ip: str, strikes: int, failures: int,
                        banned_at: float, until: float, permanent: bool,
                        username: str = "", reason: str = "") -> None:
    with connect() as con:
        con.execute(
            "INSERT INTO security_bans(scope, ip, strikes, failures, banned_at, until, "
            "permanent, username, reason) VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(scope, ip) DO UPDATE SET strikes=excluded.strikes, "
            "failures=excluded.failures, banned_at=excluded.banned_at, "
            "until=excluded.until, permanent=excluded.permanent, "
            "username=excluded.username, reason=excluded.reason",
            (scope, ip, int(strikes), int(failures), float(banned_at), float(until),
             1 if permanent else 0, username or "", reason or ""),
        )


def delete_security_ban(scope: str, ip: str) -> None:
    with connect() as con:
        con.execute("DELETE FROM security_bans WHERE scope=? AND ip=?", (scope, ip))


def clear_security_bans(scope: str = "sftp") -> int:
    with connect() as con:
        cur = con.execute("DELETE FROM security_bans WHERE scope=?", (scope,))
        return int(cur.rowcount)


# ---------------------------------------------------------------- 账号组

def list_groups() -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute(
            "SELECT g.*, (SELECT COUNT(*) FROM users u WHERE u.group_id=g.id) AS user_count "
            "FROM groups g ORDER BY g.id"
        ).fetchall()
    return [dict(r) for r in rows]


def get_group(group_id: int) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM groups WHERE id=?", (group_id,)).fetchone()
    return dict(row) if row else None


def get_group_by_name(name: str) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM groups WHERE name=?", (name,)).fetchone()
    return dict(row) if row else None


def create_group(name: str, root_dir: str, permissions: int, quota_mb: int, description: str,
                 max_sessions: int = 0, upload_allow_exts: str = "",
                 upload_deny_exts: str = "", max_kbps: int = 0) -> int:
    with connect() as con:
        cur = con.execute(
            "INSERT INTO groups(name, root_dir, permissions, quota_mb, description, "
            "max_sessions, max_kbps, upload_allow_exts, upload_deny_exts, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (name, root_dir, permissions, quota_mb, description,
             max(0, int(max_sessions or 0)), max(0, int(max_kbps or 0)),
             str(upload_allow_exts or "")[:512],
             str(upload_deny_exts or "")[:512], now_str()),
        )
        return int(cur.lastrowid)


def update_group(group_id: int, **fields: Any) -> None:
    allowed = {"name", "root_dir", "permissions", "quota_mb", "description", "max_sessions",
               "max_kbps", "upload_allow_exts", "upload_deny_exts", "retention_days"}
    data = {k: v for k, v in fields.items() if k in allowed}
    if not data:
        return
    cols = ", ".join(f"{k}=?" for k in data)
    with connect() as con:
        con.execute(f"UPDATE groups SET {cols} WHERE id=?", (*data.values(), group_id))


def delete_group(group_id: int) -> None:
    with connect() as con:
        con.execute("DELETE FROM groups WHERE id=?", (group_id,))


def group_user_count(group_id: int) -> int:
    with connect() as con:
        row = con.execute("SELECT COUNT(*) AS c FROM users WHERE group_id=?", (group_id,)).fetchone()
    return int(row["c"])


# ---------------------------------------------------------------- 账号

def list_users(search: str = "") -> list[dict[str, Any]]:
    sql = (
        "SELECT u.*, g.name AS group_name, g.permissions AS group_permissions, g.root_dir "
        "FROM users u LEFT JOIN groups g ON u.group_id=g.id "
    )
    params: tuple[Any, ...] = ()
    if search:
        sql += "WHERE u.username LIKE ? OR u.note LIKE ? "
        params = (f"%{search}%", f"%{search}%")
    sql += "ORDER BY u.id"
    with connect() as con:
        return [dict(r) for r in con.execute(sql, params).fetchall()]


def get_user(user_id: int) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute(
            "SELECT u.*, g.name AS group_name, g.permissions AS group_permissions, g.root_dir "
            "FROM users u LEFT JOIN groups g ON u.group_id=g.id WHERE u.id=?", (user_id,)
        ).fetchone()
    return dict(row) if row else None


def list_users_expired(now_text: str) -> list[dict[str, Any]]:
    """1.9.7：已到期但仍处于启用状态的账号，供维护任务自动禁用。"""
    if not (now_text or "").strip():
        return []
    with connect() as con:
        rows = con.execute(
            "SELECT id, username, expires_at FROM users "
            "WHERE enabled=1 AND expires_at<>'' AND expires_at<=? ORDER BY id",
            (now_text,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_user_by_name(username: str) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute(
            "SELECT u.*, g.name AS group_name, g.permissions AS group_permissions, "
            "g.root_dir, g.quota_mb FROM users u LEFT JOIN groups g ON u.group_id=g.id "
            "WHERE u.username=?", (username,)
        ).fetchone()
    return dict(row) if row else None


def create_user(username: str, password_hash: str, group_id: int | None, perm_mode: str,
                permissions: int, enabled: int, ip_allowlist: str, max_sessions: int,
                note: str, deny_delete: int = 0, deny_rename: int = 0,
                deny_overwrite: int = 0, allow_sftp: int = 1,
                allow_ftp: int = 0, expires_at: str = "",
                upload_kbps: int = 0, download_kbps: int = 0) -> int:
    ts = now_str()
    with connect() as con:
        cur = con.execute(
            "INSERT INTO users(username, group_id, password_hash, perm_mode, permissions, enabled, "
            "ip_allowlist, max_sessions, deny_delete, deny_rename, deny_overwrite, "
            "allow_sftp, allow_ftp, note, expires_at, upload_kbps, download_kbps, "
            "created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (username, group_id, password_hash, perm_mode, permissions, enabled,
             ip_allowlist, max_sessions, int(bool(deny_delete)), int(bool(deny_rename)),
             int(bool(deny_overwrite)), int(bool(allow_sftp)), int(bool(allow_ftp)),
             note, (expires_at or "").strip(), max(0, int(upload_kbps or 0)),
             max(0, int(download_kbps or 0)), ts, ts),
        )
        return int(cur.lastrowid)


def update_user(user_id: int, **fields: Any) -> None:
    allowed = {"group_id", "password_hash", "perm_mode", "permissions", "enabled",
               "ip_allowlist", "max_sessions", "deny_delete", "deny_rename",
               "deny_overwrite", "pubkey_only", "allow_sftp", "allow_ftp", "note",
               "expires_at", "upload_kbps", "download_kbps",
               "expire_warned_at", "disabled_reason"}
    data = {k: v for k, v in fields.items() if k in allowed}
    data["updated_at"] = now_str()
    cols = ", ".join(f"{k}=?" for k in data)
    with connect() as con:
        con.execute(f"UPDATE users SET {cols} WHERE id=?", (*data.values(), user_id))


def delete_user(user_id: int) -> None:
    with connect() as con:
        con.execute("DELETE FROM users WHERE id=?", (user_id,))


def touch_login(username: str) -> None:
    with connect() as con:
        con.execute("UPDATE users SET last_login=? WHERE username=?", (now_str(), username))


# ---------------------------------------------------------------- 1.9.11 权限模板
# 模板只保存“权限与策略”这一组字段，账号名、密码、组、公钥、备注不在其中：
# 应用模板不会把账号挪组，也不会覆盖已配置的公钥。
TEMPLATE_FIELDS = ("perm_mode", "permissions", "deny_delete", "deny_rename",
                   "deny_overwrite", "pubkey_only", "allow_sftp", "allow_ftp",
                   "max_sessions", "upload_kbps", "download_kbps")


def save_perm_template(name: str, template_id: int = 0, **fields: Any) -> int:
    """按名称 upsert 模板；template_id>0 时按 ID 更新（名称冲突则报错由调用方处理）。"""
    name = str(name or "").strip()
    if not name:
        raise ValueError("模板名称不能为空")
    data = {k: fields[k] for k in TEMPLATE_FIELDS if k in fields}
    stamp = now_str()
    with connect() as con:
        if template_id:
            sets = ", ".join(f"{k}=?" for k in data)
            if sets:
                con.execute(f"UPDATE perm_templates SET {sets}, updated_at=? WHERE id=?",
                            (*data.values(), stamp, template_id))
            else:
                con.execute("UPDATE perm_templates SET name=?, updated_at=? WHERE id=?",
                            (name, stamp, template_id))
            return int(template_id)
        cols = ["name", *data.keys(), "created_at", "updated_at"]
        marks = ",".join("?" * len(cols))
        cur = con.execute(f"INSERT INTO perm_templates({','.join(cols)}) VALUES({marks})",
                          (name, *data.values(), stamp, stamp))
        return int(cur.lastrowid)


def list_perm_templates() -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute("SELECT * FROM perm_templates ORDER BY name").fetchall()
    return [dict(r) for r in rows]


def get_perm_template(template_id: int) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM perm_templates WHERE id=?", (template_id,)).fetchone()
    return dict(row) if row else None


def get_perm_template_by_name(name: str) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM perm_templates WHERE name=?", (name,)).fetchone()
    return dict(row) if row else None


def delete_perm_template(template_id: int) -> bool:
    with connect() as con:
        cur = con.execute("DELETE FROM perm_templates WHERE id=?", (template_id,))
        return cur.rowcount > 0


def template_payload(template: dict[str, Any]) -> dict[str, Any]:
    """把模板行转成 update_user 能直接吃的字段（剔除 id / name / 时间戳）。"""
    return {k: template[k] for k in TEMPLATE_FIELDS if k in template}


# ---------------------------------------------------------------- 2.0.9 批量批次
def create_batch_job(batch_no: str, action: str, admin: str, target_count: int,
                     changed_count: int, skipped_count: int, summary: str,
                     snapshot: str, template_name: str = "") -> None:
    """登记一次批量操作（快照随记录一起存，回滚靠它）。"""
    with connect() as con:
        con.execute(
            "INSERT INTO batch_jobs(batch_no, action, admin, template_name, target_count,"
            " changed_count, skipped_count, summary, snapshot, rolled_back, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,0,?)",
            (batch_no, action, admin, template_name, int(target_count),
             int(changed_count), int(skipped_count), summary[:500], snapshot, now_str()))


def list_batch_jobs(limit: int = 50) -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute(
            "SELECT id, batch_no, action, admin, template_name, target_count,"
            " changed_count, skipped_count, summary, rolled_back, created_at"
            " FROM batch_jobs ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(r) for r in rows]


def get_batch_job(batch_no: str) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM batch_jobs WHERE batch_no=?",
                          (batch_no,)).fetchone()
    return dict(row) if row else None


def mark_batch_rolled_back(batch_no: str) -> bool:
    with connect() as con:
        cur = con.execute("UPDATE batch_jobs SET rolled_back=1 WHERE batch_no=?",
                          (batch_no,))
        return cur.rowcount > 0



# ---------------------------------------------------------------- 日志

_AUDIT_WRITE_LOCK = threading.RLock()
_AUDIT_SUPPRESS: dict[tuple[str, str, str], dict[str, Any]] = {}
_AUDIT_SUPPRESS_LAST = time.time()
_AUDIT_SUPPRESS_WINDOW = 60.0
_AUDIT_SECRET_CACHE: bytes | None = None
# 2.1.12（审查 P1-8）：本进程是否因为 secret.key 缺失而临时生成了新密钥。
# 为真时此前写入的审计行无法通过哈希校验，完整性页要显式说出来，而不是悄悄算错。
_AUDIT_SECRET_GENERATED = False


def audit_secret_generated() -> bool:
    """审计链密钥是否在本次运行中被重新生成（缺失后新建）。"""
    return _AUDIT_SECRET_GENERATED


def _audit_secret() -> bytes:
    """审计链哈希用的密钥。

    2.1.12（审查 P1-8）：不再退回到公开常量 `b"weishi-audit-fallback"`——
    那个常量谁都知道，等于任何人拿它就能重算整条链，篡改检测形同虚设。
    现在缺失就生成并落盘（并标记，让完整性检查把「历史行无法校验」讲清楚）。
    """
    global _AUDIT_SECRET_CACHE, _AUDIT_SECRET_GENERATED
    if _AUDIT_SECRET_CACHE is None:
        try:
            from .config import SECRET_KEY_PATH
            from .security import load_or_create_secret
            exists = SECRET_KEY_PATH.exists()
            _AUDIT_SECRET_CACHE = load_or_create_secret(SECRET_KEY_PATH)
            if not exists:
                _AUDIT_SECRET_GENERATED = True
                log.warning("审计链密钥 secret.key 缺失，已生成新密钥：%s；"
                            "此前的审计行将无法通过哈希校验", SECRET_KEY_PATH)
        except Exception:  # noqa: BLE001 - 无法落盘时仍然要能写审计，用进程内临时密钥
            _AUDIT_SECRET_CACHE = os.urandom(32)
            _AUDIT_SECRET_GENERATED = True
            log.error("审计链密钥不可用，本次运行使用进程内临时密钥", exc_info=True)
    return _AUDIT_SECRET_CACHE


def _audit_hash(prev_hash: str, ts: str, event: str, username: str, ip: str,
                path: str, detail: str, success: int) -> str:
    payload = "\x1f".join((prev_hash, ts, event, username, ip, path, detail, str(success)))
    return hmac.new(_audit_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def _write_audit_row(con: sqlite3.Connection, event: str, username: str, ip: str,
                     path: str, detail: str, success: int, ts: str | None = None,
                     uid: str = "") -> bool:
    """写一条审计；带 uid 时按 uid 去重（补写与重启回读可能重复尝试）。

    返回 True 表示确实写入了新行，False 表示该 uid 已存在（跳过）。
    """
    ts = ts or now_str()
    uid = (uid or "").strip()
    if uid:
        # 2.0.5：加上 `event_uid<>''` 才能让查询计划命中部分索引 idx_audit_uid。
        # 只写 `event_uid=?` 时 SQLite 不知道参数非空，只能全表扫描——
        # 审计表到十万行后单次写入从毫秒级退化到几十毫秒，回读几万条要几分钟。
        exists = con.execute(
            "SELECT 1 FROM audit_logs WHERE event_uid=? AND event_uid<>'' LIMIT 1",
            (uid,)).fetchone()
        if exists:
            return False
    # 2.0.5：取链尾必须走主键倒序，不能再带 `row_hash<>''` 过滤——
    # 那个过滤条件让查询计划变成全表扫描（十万行时单条插入 ~60ms）。
    last = con.execute(
        "SELECT row_hash FROM audit_logs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    prev = last["row_hash"] if last else ""
    row_hash = _audit_hash(prev, ts, event, username, ip, path, detail, success)
    con.execute(
        "INSERT INTO audit_logs(ts, event, username, ip, path, detail, success, "
        "prev_hash, row_hash, event_uid) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (ts, event, username, ip, path, detail, success, prev, row_hash, uid),
    )
    return True


def _backfill_audit_chain(con: sqlite3.Connection) -> None:
    """旧库升级时给历史日志补哈希；已有完整链则不再改动。"""
    rows = con.execute(
        "SELECT id, ts, event, username, ip, path, detail, success, prev_hash, row_hash "
        "FROM audit_logs ORDER BY id"
    ).fetchall()
    if not rows:
        return
    if all(row["row_hash"] for row in rows):
        return
    prev = ""
    for row in rows:
        row_hash = _audit_hash(prev, row["ts"], row["event"], row["username"], row["ip"],
                               row["path"], row["detail"], row["success"])
        con.execute("UPDATE audit_logs SET prev_hash=?, row_hash=? WHERE id=?",
                    (prev, row_hash, row["id"]))
        prev = row_hash


def _should_suppress_audit(event: str, detail: str) -> bool:
    return event == "login_denied" and (
        detail.startswith("IP 已封禁") or detail.startswith("账号已锁定")
    )


def _flush_suppressed_locked(con: sqlite3.Connection) -> None:
    global _AUDIT_SUPPRESS_LAST
    if not _AUDIT_SUPPRESS:
        _AUDIT_SUPPRESS_LAST = time.time()
        return
    for (_event, ip, reason), item in list(_AUDIT_SUPPRESS.items()):
        if item["count"] <= 0:
            continue
        _write_audit_row(
            con, "login_denied_summary", item.get("username", ""), ip, "",
            f"重复拒绝 {item['count']} 次（{reason}）", 0,
        )
        item["count"] = 0
    _AUDIT_SUPPRESS_LAST = time.time()


# ------------------------------------------------------------ 审计写失败兜底（1.9.4）
# 设计目标：审计是"必须有"的记录，写库失败既不能静默，也不能让业务线程卡死。
# 策略：内存里保留最近失败的事件用于自动补写（有上限），同时把每条失败事件
# 追加写进 data/audit_fail.log（JSON 行），磁盘恢复后可由人手工或补写流程回收。
_AUDIT_FAIL_LOCK = threading.Lock()
_AUDIT_FAIL_BUFFER_MAX = 2000
_AUDIT_FAIL_BUFFER: list[dict[str, Any]] = []
_AUDIT_FAIL_TOTAL = 0          # 本次运行累计写库失败次数
_AUDIT_FAIL_RECOVERED = 0      # 本次运行累计补写成功条数
_AUDIT_FAIL_LAST = ""          # 最近一次失败原因（给管理台展示）
_AUDIT_FAIL_LAST_TS = 0.0
_AUDIT_SPILL_PATH = DB_PATH.parent / "audit_fail.log"
_AUDIT_SPILL_MAX_BYTES = 8 * 1024 * 1024
# 1.9.8：轮转保留多代，避免连续故障时后一段日志把待恢复事件覆盖掉
_AUDIT_SPILL_KEEP = 5
_AUDIT_SPILL_FAILED = 0        # 落盘本身失败的条数（不能计入“已保存”）
_AUDIT_SPILL_ROTATIONS = 0     # 本进程触发轮转次数
_AUDIT_RESTORED = 0            # 启动时从落盘文件回读入库条数
_AUDIT_QUARANTINE_COUNT = 0    # 2.0.5：被隔离保留的坏行 / 未恢复文件数
# 2.0.5（复核意见 01/02/03）：坏行与「还没入库就被轮转顶掉」的文件一律进隔离目录，
# 不再 unlink 掉，管理员可以人工核对；轮转也不再直接删除下一代号文件。
_AUDIT_QUARANTINE_DIR = DB_PATH.parent / "audit_failed"
_AUDIT_SPILL_FILES = [_AUDIT_SPILL_PATH] + [
    _AUDIT_SPILL_PATH.with_name(f"audit_fail.log.{i}") for i in range(1, _AUDIT_SPILL_KEEP + 1)
]


def _quarantine_path(stem: str, suffix: str = ".txt") -> Any:
    """给隔离文件起一个不冲突的名字（按时间戳 + 序号）。"""
    _AUDIT_QUARANTINE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = now_str().replace(":", "").replace(" ", "-")
    target = _AUDIT_QUARANTINE_DIR / f"{stamp}-{stem}{suffix}"
    index = 1
    while target.exists():
        target = _AUDIT_QUARANTINE_DIR / f"{stamp}-{stem}-{index}{suffix}"
        index += 1
    return target


def _quarantine_bad_lines(path: Any, bad: list[tuple[int, str, str]]) -> Any:
    """把无法解析的行原样保留下来，附文件名、行号与错误原因。"""
    global _AUDIT_QUARANTINE_COUNT
    if not bad:
        return None
    target = _quarantine_path(f"{path.name}.badlines")
    try:
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(f"# 来源文件：{path}\n")
            fh.write(f"# 隔离时间：{now_str()}\n")
            fh.write(f"# 说明：以下行无法解析为审计事件，原样保留供人工核对\n")
            for lineno, raw, reason in bad:
                fh.write(f"# 行 {lineno}：{reason}\n{raw}\n")
    except OSError:
        log.error("隔离坏行失败，原始文件保留：%s", path, exc_info=True)
        return None
    with _AUDIT_FAIL_LOCK:
        _AUDIT_QUARANTINE_COUNT += len(bad)
    log.error("审计应急文件 %s 有 %s 行无法解析，已隔离到 %s", path, len(bad), target)
    return target


def _quarantine_file(path: Any, reason: str) -> Any:
    """把整个文件移进隔离目录（不删除），返回新路径。"""
    global _AUDIT_QUARANTINE_COUNT
    try:
        target = _quarantine_path(path.name, ".log")
        path.replace(target)
    except OSError:
        log.error("隔离文件失败 %s（%s）", path, reason, exc_info=True)
        return None
    with _AUDIT_FAIL_LOCK:
        _AUDIT_QUARANTINE_COUNT += 1
    log.error("审计应急文件 %s 未确认入库即被轮转，已隔离保留：%s（%s）",
              path, target, reason)
    return target



def _new_event_uid() -> str:
    """审计事件的稳定唯一标识：补写、重启回读、队列溢出都靠它去重。"""
    import uuid
    return uuid.uuid4().hex


def _spill_audit(record: dict[str, Any]) -> bool:
    """把审计事件追加到应急落盘文件；返回是否真的写成功。

    1.9.8：写入失败不再当作成功——调用方（关停落盘、队列溢出）必须据此
    决定是否计数，避免“报告已保存 N 条”但实际一条都没落盘。
    """
    global _AUDIT_SPILL_FAILED, _AUDIT_SPILL_ROTATIONS
    try:
        _AUDIT_SPILL_PATH.parent.mkdir(parents=True, exist_ok=True)
        try:
            if _AUDIT_SPILL_PATH.stat().st_size > _AUDIT_SPILL_MAX_BYTES:
                # 滚动：.4 -> .5，.3 -> .4 …… 最老的一份被丢弃前先留痕
                with _AUDIT_FAIL_LOCK:
                    _AUDIT_SPILL_ROTATIONS += 1
                for index in range(_AUDIT_SPILL_KEEP - 1, 0, -1):
                    src = _AUDIT_SPILL_PATH.with_name(f"audit_fail.log.{index}")
                    dst = _AUDIT_SPILL_PATH.with_name(f"audit_fail.log.{index + 1}")
                    if src.exists():
                        if dst.exists():
                            # 2.0.5：不再 unlink —— 被顶掉的那一代可能还有未入库事件，
                            # 先整体隔离保留，让管理员能人工核对 / 手工回灌。
                            _quarantine_file(dst, "轮转覆盖")
                        src.rename(dst)
                backup = _AUDIT_SPILL_PATH.with_name("audit_fail.log.1")
                if backup.exists():
                    _quarantine_file(backup, "轮转覆盖")
                _AUDIT_SPILL_PATH.rename(backup)
                log.error("审计应急文件超过 %s 字节，已轮转（保留 %s 代）",
                          _AUDIT_SPILL_MAX_BYTES, _AUDIT_SPILL_KEEP)
        except OSError:
            log.debug("database.py:799 except OSError:", exc_info=True)
        with open(_AUDIT_SPILL_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return True
    except Exception:  # noqa: BLE001 - 兜底写入不能影响主流程
        with _AUDIT_FAIL_LOCK:
            _AUDIT_SPILL_FAILED += 1
            failed = _AUDIT_SPILL_FAILED
        log.error("审计应急落盘失败（第 %s 次，path=%s）", failed, _AUDIT_SPILL_PATH,
                  exc_info=True)
        return False


def _spill_file_list() -> list[Any]:
    """当前存在的应急文件，最老的在前（回读按时间顺序更接近原顺序）。"""
    files = [p for p in _AUDIT_SPILL_FILES if p.exists()]
    return list(reversed(files))


def _persist_audit_chunk(records: list[dict[str, Any]]) -> int:
    """把一批事件写进库并提交；失败抛 sqlite3.Error（调用方据此保留原文件）。"""
    written = 0
    with connect() as con:
        for record in records:
            if _write_audit_row(con, record.get("event", "audit_restore"),
                                record.get("username", ""), record.get("ip", ""),
                                record.get("path", ""), record.get("detail", ""),
                                1 if record.get("success", True) else 0,
                                ts=record.get("ts"), uid=record.get("uid", "")):
                written += 1
    return written


def _recover_one_spill(path: Any, cap: int = 0, batch_size: int = 2000) -> int:
    """回读单个应急文件；返回真正入库条数。

    2.0.5（复核意见 01/02）：
      * 不再「读满 limit 就 break 然后删文件」——按批读、按批提交，全部记录确认入库后才删文件；
      * 无法解析的行原样隔离到 audit_failed/（带行号与原因），不再静默丢弃；
      * 任何一批写库失败就停下并保留原文件，已入库部分靠 uid 去重，下次启动继续；
      * cap > 0 时最多处理 cap 条，剩余记录留在原文件（**不删文件**），下次继续。
    """
    try:
        fh = open(path, "r", encoding="utf-8", errors="replace")
    except OSError as exc:
        log.warning("读取审计应急文件失败 %s：%s", path, exc)
        return 0

    restored = 0
    consumed = 0
    bad: list[tuple[int, str, str]] = []
    chunk: list[dict[str, Any]] = []
    hit_cap = False
    tail: list[str] = []
    with fh:
        for lineno, line in enumerate(fh, 1):
            text = line.strip()
            if not text:
                continue
            try:
                record = json.loads(text)
            except ValueError as exc:
                bad.append((lineno, text, f"JSON 解析失败：{exc}"))
                continue
            if not isinstance(record, dict):
                bad.append((lineno, text, "不是 JSON 对象"))
                continue
            chunk.append(record)
            consumed += 1
            if cap and consumed >= cap:
                # 单次上限按「处理了多少行」算；剩下的行在这里一次性收好，
                # 后面把文件重写成这些剩余行，下次从断点继续
                hit_cap = True
                tail = list(fh)
                break
            if len(chunk) >= batch_size:
                try:
                    restored += _persist_audit_chunk(chunk)
                except sqlite3.Error as exc:
                    log.error("审计应急文件回读失败 %s（第 %s 批）：%s（文件保留，下次重试）",
                              path, restored // batch_size + 1, exc)
                    _quarantine_bad_lines(path, bad)
                    return restored
                chunk = []
    if chunk:
        try:
            restored += _persist_audit_chunk(chunk)
        except sqlite3.Error as exc:
            log.error("审计应急文件回读失败 %s（末批）：%s（文件保留，下次重试）", path, exc)
            _quarantine_bad_lines(path, bad)
            return restored
        chunk = []

    if hit_cap:
        # 把还没读的行原样留在文件里，下次从断点继续；
        # 否则下次又会从头重读已入库的前缀，进度永远走不过去。
        if tail:
            try:
                tmp = path.with_name(path.name + ".tmp")
                with open(tmp, "w", encoding="utf-8") as out:
                    out.writelines(tail)
                os.replace(tmp, path)
            except OSError:
                log.error("截断已处理前缀失败，文件保持原样：%s", path, exc_info=True)
        else:
            try:
                path.unlink()
            except OSError:
                log.debug("database.py recover unlink 失败", exc_info=True)
        log.warning("审计应急文件 %s 达到单次上限 %s 条，剩余 %s 条记录保留，下次启动继续",
                    path, cap, len([ln for ln in tail if ln.strip()]))
        _quarantine_bad_lines(path, bad)
        return restored

    # 全部记录确认入库后才删除原文；坏行先隔离留档
    _quarantine_bad_lines(path, bad)
    try:
        path.unlink()
    except OSError:
        log.debug("database.py recover unlink 失败", exc_info=True)
    return restored


def recover_spilled_audit(limit: int = 0) -> int:
    """启动时把应急落盘文件里的事件回读进库，确认入库后才删除文件。

    1.9.8（对应审查意见 01）：以前只把失败事件写进文件就结束，重启后没人回读。
    2.0.5（复核意见 01/02/03）：`limit=0` 表示不设上限、全量回读；分批提交，
    任何一批失败或中途断电都不会丢文件，坏行隔离保留而不是丢掉。
    """
    global _AUDIT_RESTORED, _AUDIT_FAIL_RECOVERED
    cap = max(0, int(limit or 0))
    restored = 0
    for path in _spill_file_list():
        restored += _recover_one_spill(path, cap=cap)
    if restored:
        with _AUDIT_FAIL_LOCK:
            _AUDIT_RESTORED += restored
            _AUDIT_FAIL_RECOVERED += restored
        log.warning("已从应急落盘文件回读 %s 条审计入库", restored)
    return restored


def _record_audit_failure(event: str, username: str, ip: str, path: str,
                          detail: str, success: bool, exc: Exception,
                          uid: str = "", ts: str = "") -> None:
    global _AUDIT_FAIL_TOTAL, _AUDIT_FAIL_LAST, _AUDIT_FAIL_LAST_TS
    record = {"ts": ts or now_str(), "event": event, "username": username, "ip": ip,
              "path": path, "detail": detail, "success": bool(success),
              "uid": uid or _new_event_uid()}
    with _AUDIT_FAIL_LOCK:
        _AUDIT_FAIL_TOTAL += 1
        _AUDIT_FAIL_LAST = str(exc)[:200]
        _AUDIT_FAIL_LAST_TS = time.time()
        if len(_AUDIT_FAIL_BUFFER) < _AUDIT_FAIL_BUFFER_MAX:
            _AUDIT_FAIL_BUFFER.append(record)
        else:
            log.error("审计补写缓冲已满(%s)，本条仅落盘不自动补写", _AUDIT_FAIL_BUFFER_MAX)
        total = _AUDIT_FAIL_TOTAL
    spilled = _spill_audit(record)
    # 失败日志做节流，避免数据库长期异常时把日志刷爆
    if total <= 5 or total % 100 == 0:
        log.error("审计写库失败 累计=%s 原因=%s（应急文件 %s，落盘=%s）",
                  total, exc, _AUDIT_SPILL_PATH, "成功" if spilled else "失败")


def _retry_audit_failures_locked(con: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    """把内存里待补写的事件写回库；只返回“已写入”的记录，不在此处出队。

    1.9.8（对应审查意见 02）：以前一写入就 pop + 计数，但提交发生在 with 块退出时。
    如果提交失败，事件已从缓冲移除、成功计数已加=数据丢失且状态虚高。
    现在调用方必须在事务提交成功后再调 _ack_audit_failures()。
    """
    written: list[dict[str, Any]] = []
    with _AUDIT_FAIL_LOCK:
        batch = list(_AUDIT_FAIL_BUFFER[:limit])
    for record in batch:
        try:
            _write_audit_row(con, record.get("event", "audit_retry"),
                             record.get("username", ""), record.get("ip", ""),
                             record.get("path", ""), record.get("detail", ""),
                             1 if record.get("success") else 0,
                             ts=record.get("ts"), uid=record.get("uid", ""))
        except sqlite3.Error:
            break  # 还没恢复，下次再试
        written.append(record)
    return written


def _ack_audit_failures(records: list[dict[str, Any]]) -> None:
    """事务提交成功之后才把补写记录移出缓冲、累加成功计数。"""
    global _AUDIT_FAIL_RECOVERED
    if not records:
        return
    ids = {id(rec) for rec in records}
    with _AUDIT_FAIL_LOCK:
        remaining = [rec for rec in _AUDIT_FAIL_BUFFER if id(rec) not in ids]
        _AUDIT_FAIL_BUFFER[:] = remaining
        _AUDIT_FAIL_RECOVERED += len(records)
        pending = len(remaining)
    log.info("审计补写完成 %s 条（待补写剩余 %s 条）", len(records), pending)
    # 已入库的事件从应急文件里剔除，避免健康状态长期“有未回读文件”而误报
    _compact_spill({str(rec.get("uid") or "") for rec in records} - {""})


def _compact_spill(remove_uids: set[str]) -> None:
    """把已经确认入库的 uid 从应急文件里删掉；保留其余待恢复记录。"""
    if not remove_uids:
        return
    for path in _AUDIT_SPILL_FILES:
        if not path.exists():
            continue
        try:
            kept: list[str] = []
            bad: list[tuple[int, str, str]] = []
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                for lineno, line in enumerate(fh, 1):
                    text = line.strip()
                    if not text:
                        continue
                    try:
                        record = json.loads(text)
                    except ValueError as exc:
                        # 2.0.5（复核意见 02）：坏行不再静默丢弃，隔离留档后人工核对
                        bad.append((lineno, text, f"JSON 解析失败：{exc}"))
                        continue
                    if str(record.get("uid") or "") in remove_uids:
                        continue
                    kept.append(text)
            _quarantine_bad_lines(path, bad)
            if kept:
                tmp = path.with_name(path.name + ".tmp")
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write("\n".join(kept) + "\n")
                os.replace(tmp, path)
            else:
                path.unlink()
        except OSError:
            log.debug("压缩审计应急文件失败 %s", path, exc_info=True)


def audit_health() -> dict[str, Any]:
    """给总览页/诊断包用的审计健康状况。"""
    with _AUDIT_FAIL_LOCK:
        pending = len(_AUDIT_FAIL_BUFFER)
        total = _AUDIT_FAIL_TOTAL
        recovered = _AUDIT_FAIL_RECOVERED
        last = _AUDIT_FAIL_LAST
        last_ts = _AUDIT_FAIL_LAST_TS
        spill_failed = _AUDIT_SPILL_FAILED
        rotations = _AUDIT_SPILL_ROTATIONS
        restored = _AUDIT_RESTORED
        quarantined = _AUDIT_QUARANTINE_COUNT
    spill_size = 0
    spill_files = []
    for path in _AUDIT_SPILL_FILES:
        try:
            size = path.stat().st_size
        except OSError:
            log.debug("database.py:987 except OSError:", exc_info=True)
            continue
        if size > 0:
            spill_files.append({"path": str(path), "size": size})
            spill_size += size
    return {
        "fail_total": total,
        "pending": pending,
        "recovered": recovered,
        "queue_depth": _audit_queue.qsize(),
        "queue_max": AUDIT_QUEUE_MAX,
        "dropped": _audit_dropped,
        "spill_path": str(_AUDIT_SPILL_PATH),
        "spill_size": spill_size,
        "spill_files": spill_files,
        "spill_pending": len(spill_files),
        "spill_failed": spill_failed,
        "spill_rotations": rotations,
        "restored_from_disk": restored,
        "quarantined": quarantined,
        "last_error": last,
        "last_error_at": last_ts,
        # 落盘本身失败 / 有未回读的应急文件，都说明审计没有真正落账
        "healthy": (pending == 0 and _audit_dropped == 0 and spill_failed == 0
                    and not spill_files),
    }


def audit(event: str, username: str = "", ip: str = "", path: str = "",
          detail: str = "", success: bool = True, uid: str = "") -> None:
    global _AUDIT_SUPPRESS_LAST
    uid = uid or _new_event_uid()
    retried: list[dict[str, Any]] = []
    try:
        with _AUDIT_WRITE_LOCK:
            if _should_suppress_audit(event, detail):
                reason = detail.split("，", 1)[0][:40]
                key = (event, ip, reason)
                item = _AUDIT_SUPPRESS.get(key)
                if item is not None:
                    item["count"] += 1
                    return
                _AUDIT_SUPPRESS[key] = {"count": 0, "username": username}
            with connect() as con:
                if time.time() - _AUDIT_SUPPRESS_LAST >= _AUDIT_SUPPRESS_WINDOW:
                    _flush_suppressed_locked(con)
                _write_audit_row(con, event, username, ip, path, detail, 1 if success else 0,
                                 uid=uid)
                retried = _retry_audit_failures_locked(con)
        # 1.9.8：只有事务真的提交成功后，才把补写记录出队并累加成功计数
        _ack_audit_failures(retried)
    except sqlite3.Error as exc:
        # 1.9.4：审计写库失败不能再静默吞掉 —— 计入失败次数、写应急落盘文件、
        # 并在下一次成功写入时按顺序补写进库。1.9.8 起带 uid，重启后仍可回读去重。
        _record_audit_failure(event, username, ip, path, detail, success, exc, uid=uid)
    # 告警采用旁路队列，不阻塞审计写入
    try:
        from . import alerts
        alerts.notify_event(event, username=username, ip=ip, detail=detail, success=success)
    except Exception:
        log.debug("database.py:1045 except Exception:", exc_info=True)


def verify_audit_chain(limit: int = 0) -> dict[str, Any]:
    """逐行校验审计链，返回 ok/checked/bad_id/expected/actual。"""
    with connect() as con:
        sql = ("SELECT id, ts, event, username, ip, path, detail, success, prev_hash, row_hash "
               "FROM audit_logs ORDER BY id")
        if limit and limit > 0:
            sql += " LIMIT ?"
            rows = con.execute(sql, (limit,)).fetchall()
        else:
            rows = con.execute(sql).fetchall()
    if not rows:
        return {"ok": True, "checked": 0, "bad_id": None}
    prev = rows[0]["prev_hash"]
    checked = 0
    for row in rows:
        expected = _audit_hash(prev, row["ts"], row["event"], row["username"], row["ip"],
                               row["path"], row["detail"], row["success"])
        if row["prev_hash"] != prev or row["row_hash"] != expected:
            return {"ok": False, "checked": checked, "bad_id": row["id"],
                    "expected": expected, "actual": row["row_hash"]}
        prev = row["row_hash"]
        checked += 1
    return {"ok": True, "checked": checked, "bad_id": None}


def latest_audit(event: str) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute(
            "SELECT * FROM audit_logs WHERE event=? ORDER BY id DESC LIMIT 1", (event,)
        ).fetchone()
    return dict(row) if row else None


def flush_suppressed() -> None:
    with _AUDIT_WRITE_LOCK:
        with connect() as con:
            _flush_suppressed_locked(con)


# 1.9.4：队列必须有上限，否则审计库长时间不可写时内存会被无限占满
AUDIT_QUEUE_MAX = 5000
_audit_queue: "queue.Queue[tuple[float, str, str, str, str, str, bool] | None]" = queue.Queue(
    maxsize=AUDIT_QUEUE_MAX)
_audit_dropped = 0
_audit_thread: threading.Thread | None = None
_audit_thread_lock = threading.Lock()


def _audit_loop() -> None:
    while True:
        item = _audit_queue.get()
        try:
            if item is None:
                return
            enqueued, event, username, ip, path, detail, success, uid = item
            started = time.perf_counter()
            audit(event, username, ip, path, detail, success, uid=uid)
            elapsed = time.perf_counter() - started
            waited = time.perf_counter() - enqueued
            if waited >= 2 or elapsed >= 2:
                log.warning("慢审计 event=%s 排队=%.2fs 写库=%.2fs", event, waited, elapsed)
            elif _audit_queue.qsize() >= 20:
                # 队列积压通常意味着审计库被锁或磁盘写入变慢，记录一次便于定位
                log.warning("审计队列积压 depth=%s", _audit_queue.qsize())
        except Exception:
            log.exception("审计写入异常")
        finally:
            _audit_queue.task_done()


def _ensure_audit_thread() -> None:
    global _audit_thread
    if _audit_thread is not None and _audit_thread.is_alive():
        return
    with _audit_thread_lock:
        if _audit_thread is None or not _audit_thread.is_alive():
            _audit_thread = threading.Thread(target=_audit_loop, name="audit-writer", daemon=True)
            _audit_thread.start()


def audit_async(event: str, username: str = "", ip: str = "", path: str = "",
                detail: str = "", success: bool = True) -> None:
    """把审计写入放到后台线程，避免磁盘/数据库慢时阻塞 SFTP 请求线程。"""
    global _audit_dropped
    _ensure_audit_thread()
    uid = _new_event_uid()
    item = (time.perf_counter(), event, username, ip, path, detail, success, uid)
    try:
        _audit_queue.put_nowait(item)
    except queue.Full:
        # 1.9.4：队列满说明审计库持续写不进去，宁可落盘 + 计数，也不无限吃内存
        with _AUDIT_FAIL_LOCK:
            _audit_dropped += 1
            dropped = _audit_dropped
        spilled = _spill_audit({"ts": now_str(), "event": event, "username": username, "ip": ip,
                                "path": path, "detail": detail, "success": bool(success),
                                "uid": uid, "reason": "queue_full"})
        if dropped <= 5 or dropped % 100 == 0:
            log.error("审计队列已满(%s)，事件转为落盘（%s），累计丢弃入队 %s 条",
                      AUDIT_QUEUE_MAX, "成功" if spilled else "失败", dropped)


def flush_audit(timeout: float = 10.0) -> bool:
    """等待后台审计队列清空；超时返回 False，供测试和关停前调用。"""
    deadline = time.perf_counter() + max(0.0, timeout)
    while _audit_queue.unfinished_tasks and time.perf_counter() < deadline:
        time.sleep(0.05)
    return _audit_queue.unfinished_tasks == 0


def drain_audit_to_disk() -> int:
    """关停收尾：把队列里没来得及写库的事件落盘，返回**确实写成功**的条数。"""
    count = 0
    failed = 0
    while True:
        try:
            item = _audit_queue.get_nowait()
        except queue.Empty:
            break
        try:
            if item is None:
                continue
            _enqueued, event, username, ip, path, detail, success, uid = item
            if _spill_audit({"ts": now_str(), "event": event, "username": username, "ip": ip,
                             "path": path, "detail": detail, "success": bool(success),
                             "uid": uid, "reason": "shutdown"}):
                count += 1
            else:
                failed += 1
        except Exception:  # noqa: BLE001
            failed += 1
            log.error("关停落盘单条失败", exc_info=True)
        finally:
            try:
                _audit_queue.task_done()
            except ValueError:
                log.debug("database.py:1184 except ValueError:", exc_info=True)
    if count or failed:
        log.warning("关停时审计队列未清空：成功落盘 %s 条、失败 %s 条（%s）",
                    count, failed, _AUDIT_SPILL_PATH)
    return count


def reset_audit_stats_for_tests() -> None:
    """测试辅助：清空失败计数与缓冲。"""
    global _AUDIT_FAIL_TOTAL, _AUDIT_FAIL_RECOVERED, _AUDIT_FAIL_LAST, _AUDIT_FAIL_LAST_TS
    global _audit_dropped, _AUDIT_SPILL_FAILED, _AUDIT_SPILL_ROTATIONS, _AUDIT_RESTORED
    with _AUDIT_FAIL_LOCK:
        _AUDIT_FAIL_BUFFER.clear()
        _AUDIT_FAIL_TOTAL = 0
        _AUDIT_FAIL_RECOVERED = 0
        _AUDIT_FAIL_LAST = ""
        _AUDIT_FAIL_LAST_TS = 0.0
        _audit_dropped = 0
        _AUDIT_SPILL_FAILED = 0
        _AUDIT_SPILL_ROTATIONS = 0
        _AUDIT_RESTORED = 0


def _log_where(event: str = "", username: str = "", only_failed: bool = False,
               ip: str = "", path: str = "", date_from: str = "",
               date_to: str = "") -> tuple[str, list[Any]]:
    """把筛选条件拼成 WHERE 子句，供计数、分页、流式读取共用一份。"""
    where = []
    params: list[Any] = []
    if event:
        where.append("event=?")
        params.append(event)
    if username:
        where.append("username LIKE ?")
        params.append(f"%{username}%")
    if ip:
        where.append("ip LIKE ?")
        params.append(f"%{ip}%")
    if path:
        where.append("(path LIKE ? OR detail LIKE ?)")
        params.extend([f"%{path}%", f"%{path}%"])
    if date_from:
        where.append("ts >= ?")
        params.append(f"{date_from} 00:00:00")
    if date_to:
        where.append("ts <= ?")
        params.append(f"{date_to} 23:59:59")
    if only_failed:
        where.append("success=0")
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    return clause, params


# ---------------------------------------------------------------- 数据库健康（1.9.10）
# 审查意见 #16：SQLite 文件大小、WAL 与维护状态要能被监控，而不是等出问题再看日志。
# 这里只做“便宜”的统计（page_count / freelist），完整性检查留给后台维护任务。
_DB_HEALTH_LOCK = threading.Lock()
_DB_INTEGRITY_LAST: dict[str, Any] = {"ok": None, "detail": "", "at": 0.0}
WAL_WARN_BYTES = 64 * 1024 * 1024
FREE_PAGE_WARN_RATIO = 0.25


def _mb(size: int) -> str:
    return "%.1f MB" % (size / 1024 / 1024)


def db_health() -> dict[str, Any]:
    """数据库文件、WAL 与空闲页状态，供总览页与诊断包使用。"""
    health: dict[str, Any] = {
        "path": str(DB_PATH),
        "size": 0, "size_text": "0 MB",
        "wal_size": 0, "wal_text": "0 MB",
        "shm_size": 0,
        "page_size": 0, "page_count": 0, "free_pages": 0,
        "free_ratio": 0.0, "free_text": "0%",
        "wal_warn": False, "free_warn": False,
        "integrity_ok": None, "integrity_detail": "", "integrity_at": 0.0,
        "suggestions": [],
    }
    for key, name in (("size", DB_PATH), ("wal_size", DB_PATH.with_name(DB_PATH.name + "-wal")),
                      ("shm_size", DB_PATH.with_name(DB_PATH.name + "-shm"))):
        try:
            health[key] = int(Path(name).stat().st_size)
        except OSError:
            health[key] = 0
    try:
        with connect() as con:
            health["page_size"] = int(con.execute("PRAGMA page_size").fetchone()[0])
            health["page_count"] = int(con.execute("PRAGMA page_count").fetchone()[0])
            health["free_pages"] = int(con.execute("PRAGMA freelist_count").fetchone()[0])
    except sqlite3.Error as exc:
        health["suggestions"].append("读取数据库统计失败：%s" % exc)
    pages = max(1, health["page_count"])
    health["free_ratio"] = round(health["free_pages"] / pages, 4)
    health["size_text"] = _mb(health["size"])
    health["wal_text"] = _mb(health["wal_size"])
    health["free_text"] = "%.1f%%" % (health["free_ratio"] * 100)
    health["wal_warn"] = health["wal_size"] > WAL_WARN_BYTES
    health["free_warn"] = health["free_ratio"] > FREE_PAGE_WARN_RATIO
    if health["wal_warn"]:
        health["suggestions"].append(
            "WAL 已超过 %s，建议在空闲时段执行「数据库检查与检查点」维护任务" % _mb(WAL_WARN_BYTES))
    if health["free_warn"]:
        health["suggestions"].append(
            "空闲页占 %.0f%%，长期只增不减时可考虑 VACUUM 压缩（需停服务，先备份）"
            % (health["free_ratio"] * 100))
    with _DB_HEALTH_LOCK:
        last = dict(_DB_INTEGRITY_LAST)
    health["integrity_ok"] = last["ok"]
    health["integrity_detail"] = last["detail"]
    health["integrity_at"] = last["at"]
    return health


def checkpoint_wal(truncate: bool = True) -> dict[str, Any]:
    """执行 WAL 检查点；truncate=True 时把 WAL 文件截断回 0（需无长事务）。"""
    try:
        with connect() as con:
            mode = "TRUNCATE" if truncate else "PASSIVE"
            row = con.execute("PRAGMA wal_checkpoint(%s)" % mode).fetchone()
        busy, log_pages, checkpointed = (int(row[0]), int(row[1]), int(row[2]))
        return {"ok": busy == 0, "busy": busy, "log": log_pages, "checkpointed": checkpointed}
    except sqlite3.Error as exc:
        return {"ok": False, "busy": None, "log": 0, "checkpointed": 0, "error": str(exc)}


def db_integrity_check() -> dict[str, Any]:
    """PRAGMA quick_check +（必要时）WAL 检查点，结果缓存给总览页。"""
    global _DB_INTEGRITY_LAST
    result: dict[str, Any] = {"ok": False, "detail": "", "at": time.time()}
    try:
        with connect() as con:
            rows = con.execute("PRAGMA quick_check(3)").fetchall()
        detail = "; ".join(str(r[0]) for r in rows)[:500]
        result["ok"] = detail.strip().lower() == "ok"
        result["detail"] = detail
    except sqlite3.Error as exc:
        result["ok"] = False
        result["detail"] = "完整性检查失败：%s" % exc
    wal = db_health()["wal_size"]
    if wal > WAL_WARN_BYTES:
        cp = checkpoint_wal(truncate=True)
        result["checkpoint"] = cp
        if not cp.get("ok"):
            result["detail"] = (result["detail"] + "；WAL 检查点未完成（有长事务占用）").strip("；")
    with _DB_HEALTH_LOCK:
        _DB_INTEGRITY_LAST = dict(result)
    return result


def reset_db_health_for_tests() -> None:
    global _DB_INTEGRITY_LAST
    with _DB_HEALTH_LOCK:
        _DB_INTEGRITY_LAST = {"ok": None, "detail": "", "at": 0.0}


# ---------------------------------------------------------------- 日志查询

def count_logs(**filters: Any) -> int:
    """只做 COUNT(*)，导出前取总数用，不把数据读进内存。"""
    clause, params = _log_where(**filters)
    with connect() as con:
        return int(con.execute(f"SELECT COUNT(*) AS c FROM audit_logs {clause}", params)
                   .fetchone()["c"])


def list_logs(page: int = 1, per_page: int = 50, event: str = "", username: str = "",
              only_failed: bool = False, ip: str = "", path: str = "",
              date_from: str = "", date_to: str = "") -> tuple[list[dict[str, Any]], int]:
    clause, params = _log_where(event=event, username=username, only_failed=only_failed,
                                ip=ip, path=path, date_from=date_from, date_to=date_to)
    with connect() as con:
        total = con.execute(f"SELECT COUNT(*) AS c FROM audit_logs {clause}", params).fetchone()["c"]
        rows = con.execute(
            f"SELECT * FROM audit_logs {clause} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, per_page, (page - 1) * per_page),
        ).fetchall()
    return [dict(r) for r in rows], int(total)


def list_logs_cursor(limit: int = 50, before_id: int = 0, after_id: int = 0,
                     **filters: Any) -> tuple[list[dict[str, Any]], bool]:
    """1.9.5 游标分页：按主键 id 定位窗口，替代深翻页的 OFFSET。

    - before_id > 0：取比它更旧的 limit 条（下一页 / 更旧）
    - after_id  > 0：取比它更新的 limit 条（上一页 / 较新），返回时仍按时间倒序
    返回 (rows, has_more)，has_more 表示该方向还有更多记录。
    """
    limit = max(1, min(int(limit), 1000))
    clause, params = _log_where(**filters)
    conds = []
    if before_id > 0:
        conds.append("id < ?")
        params = list(params) + [int(before_id)]
    elif after_id > 0:
        conds.append("id > ?")
        params = list(params) + [int(after_id)]
    if conds:
        clause = (clause + " AND " if clause else "WHERE ") + " AND ".join(conds)
    order = "ASC" if after_id > 0 and before_id <= 0 else "DESC"
    with connect() as con:
        rows = con.execute(
            f"SELECT * FROM audit_logs {clause} ORDER BY id {order} LIMIT ?",
            (*params, limit + 1),
        ).fetchall()
    items = [dict(r) for r in rows[:limit]]
    has_more = len(rows) > limit
    if order == "ASC":
        items.reverse()
    return items, has_more


def list_port_audit(limit: int = 20) -> list[dict[str, Any]]:
    """2.1.61：只取与「端口 / 监听」有关的审计行，给端口留痕时间线用。

    - ``port_changed``：服务启动时发现自己监听的端口与上次不同（整条都算）；
    - ``settings_update``：只取 ``detail`` 里带「监听」的（2.1.51 起保存设置才记明细），
      旧版只写「修改系统设置」的查不出来——那是历史留痕本身缺，不是本函数漏。

    两条 SQL 各取最新 ``limit`` 条再合并（不共用一次 LIMIT，否则频繁保存设置的机器上
    ``port_changed`` 会被挤掉），按时间倒序返回。只读，不写任何东西。
    """
    limit = max(1, min(int(limit), 200))
    out: list[dict[str, Any]] = []
    with connect() as con:
        for sql, params in (
            ("SELECT ts, event, username, ip, detail, success FROM audit_logs "
             "WHERE event='port_changed' ORDER BY id DESC LIMIT ?", (limit,)),
            ("SELECT ts, event, username, ip, detail, success FROM audit_logs "
             "WHERE event='settings_update' AND detail LIKE '%监听%' "
             "ORDER BY id DESC LIMIT ?", (limit,)),
        ):
            try:
                out.extend(dict(row) for row in con.execute(sql, params).fetchall())
            except Exception:  # noqa: BLE001 - 某一类查不到不影响另一类
                log.debug("端口留痕审计查询失败", exc_info=True)
    out.sort(key=lambda row: str(row.get("ts") or ""), reverse=True)
    return out[:limit * 2]


def iter_logs(batch_size: int = 2000, ascending: bool = True,
              **filters: Any) -> Iterator[dict[str, Any]]:
    """1.9.5 流式读取：按 id 游标一批一批吐，导出/归档不再一次读十万条进内存。"""
    batch_size = max(1, min(int(batch_size), 50000))
    clause, base_params = _log_where(**filters)
    order = "ASC" if ascending else "DESC"
    comparator = ">" if ascending else "<"
    last_id = 0 if ascending else 2 ** 63 - 1
    while True:
        params = list(base_params) + [last_id, batch_size]
        cond = f"id {comparator} ?"
        full_clause = (clause + " AND " if clause else "WHERE ") + cond
        with connect() as con:
            rows = con.execute(
                f"SELECT * FROM audit_logs {full_clause} ORDER BY id {order} LIMIT ?",
                params,
            ).fetchall()
        if not rows:
            return
        for row in rows:
            last_id = int(row["id"])
            yield dict(row)
        if len(rows) < batch_size:
            return


def stats() -> dict[str, Any]:
    today = datetime.now().strftime("%Y-%m-%d")
    since = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    with connect() as con:
        groups = con.execute("SELECT COUNT(*) AS c FROM groups").fetchone()["c"]
        users = con.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        enabled = con.execute("SELECT COUNT(*) AS c FROM users WHERE enabled=1").fetchone()["c"]
        logins = con.execute(
            "SELECT COUNT(*) AS c FROM audit_logs WHERE event='login' AND success=1 AND ts>=?",
            (since,)).fetchone()["c"]
        failed = con.execute(
            "SELECT COUNT(*) AS c FROM audit_logs WHERE event IN ('login','login_denied') "
            "AND success=0 AND ts>=?", (since,)).fetchone()["c"]
        uploads = con.execute(
            "SELECT COUNT(*) AS c FROM audit_logs WHERE event='upload' AND success=1 AND ts>=?",
            (since,)).fetchone()["c"]
    return {"groups": groups, "users": users, "enabled": enabled, "logins_24h": logins,
            "failed_24h": failed, "uploads_24h": uploads, "today": today}


def prune_logs(days: int) -> int:
    if days <= 0:
        return 0
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with connect() as con:
        cur = con.execute("DELETE FROM audit_logs WHERE ts < ?", (cutoff,))
        return cur.rowcount


def audit_logs_bytes() -> int:
    """审计表的估算字节数（按文本列长度求和）：用来做「按大小」阈值。"""
    row = None
    with connect() as con:
        row = con.execute(
            "SELECT COALESCE(SUM(LENGTH(COALESCE(ts,'')) + LENGTH(COALESCE(event,'')) + "
            "LENGTH(COALESCE(username,'')) + LENGTH(COALESCE(ip,'')) + "
            "LENGTH(COALESCE(detail,''))), 0) AS b FROM audit_logs").fetchone()
    return int((row["b"] if row else 0) or 0)


def prune_logs_by_size(max_bytes: int) -> int:
    """审计日志超过 ``max_bytes`` 时删最旧的行，直到估算字节回到阈值内（2.1.10）。"""
    if max_bytes <= 0:
        return 0
    total = audit_logs_bytes()
    if total <= max_bytes:
        return 0
    need = total - max_bytes
    removed = 0
    with connect() as con:
        rows = con.execute(
            "SELECT id, LENGTH(COALESCE(ts,'')) + LENGTH(COALESCE(event,'')) + "
            "LENGTH(COALESCE(username,'')) + LENGTH(COALESCE(ip,'')) + "
            "LENGTH(COALESCE(detail,'')) AS n FROM audit_logs ORDER BY id ASC").fetchall()
        cut_ids = []
        freed = 0
        for row in rows:
            if freed >= need:
                break
            cut_ids.append(int(row["id"]))
            freed += int(row["n"] or 0)
        if cut_ids:
            con.executemany("DELETE FROM audit_logs WHERE id = ?", [(i,) for i in cut_ids])
            removed = len(cut_ids)
    return removed


def clear_audit_logs() -> int:
    """清空全部审计日志，返回删除条数。

    整表清空后哈希链从空链重新开始，verify_audit_chain() 仍然通过
    （首条记录的 prev_hash 为空串），不会把清理操作误判成篡改。
    """
    with _AUDIT_WRITE_LOCK:
        with connect() as con:
            total = con.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
            con.execute("DELETE FROM audit_logs")
        # VACUUM 必须在事务外执行，放第二个连接里做，把文件体积也收回来
        try:
            with connect() as con:
                con.execute("VACUUM")
        except sqlite3.Error:
            log.debug("database.py:1466 except sqlite3.Error:", exc_info=True)
    return int(total)


# ---------------------------------------------------------------- 磁盘采样

def add_storage_samples(samples: list[dict[str, Any]]) -> None:
    if not samples:
        return
    with connect() as con:
        con.executemany(
            "INSERT INTO storage_samples(drive, sampled_at, total, used, free) "
            "VALUES(?,?,?,?,?)",
            [(s["drive"], int(s["sampled_at"]), int(s["total"]), int(s["used"]),
              int(s["free"])) for s in samples],
        )


def storage_samples(since: int) -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute(
            "SELECT drive, sampled_at, total, used, free FROM storage_samples "
            "WHERE sampled_at >= ? ORDER BY sampled_at ASC", (int(since),)
        ).fetchall()
    return [dict(r) for r in rows]


def latest_storage_sample(drive: str) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute(
            "SELECT * FROM storage_samples WHERE drive=? ORDER BY sampled_at DESC LIMIT 1",
            (drive,),
        ).fetchone()
    return dict(row) if row else None


def prune_storage_samples(days: int = 400) -> int:
    if days <= 0:
        return 0
    cutoff = int((datetime.now() - timedelta(days=days)).timestamp())
    with connect() as con:
        cur = con.execute("DELETE FROM storage_samples WHERE sampled_at < ?", (cutoff,))
        return cur.rowcount


# ---------------------------------------------------------------- 管理员

def get_admin(username: str) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM admins WHERE username=?", (username,)).fetchone()
    return dict(row) if row else None


def update_admin_password(username: str, password_hash: str) -> None:
    with connect() as con:
        con.execute(
            "UPDATE admins SET password_hash=?, password_changed_at=? WHERE username=?",
            (password_hash, now_str(), username),
        )


def touch_admin_login(username: str) -> None:
    with connect() as con:
        con.execute("UPDATE admins SET last_login=? WHERE username=?", (now_str(), username))


def get_primary_admin() -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM admins ORDER BY id LIMIT 1").fetchone()
    return dict(row) if row else None


# 1.9.0 多管理员与角色（owner 全权 / auditor 只读审计）

ADMIN_ROLES = ("owner", "auditor")


def get_admin_by_id(admin_id: int) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM admins WHERE id=?", (admin_id,)).fetchone()
    return dict(row) if row else None


def list_admins() -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute(
            "SELECT id, username, display_name, role, last_login, created_at, "
            "totp_enabled FROM admins ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def count_owners(exclude_id: int = 0) -> int:
    with connect() as con:
        row = con.execute(
            "SELECT COUNT(*) AS c FROM admins WHERE role='owner' AND id<>?",
            (exclude_id,)).fetchone()
    return int(row["c"])


def create_admin(username: str, password_hash: str, display_name: str = "",
                 role: str = "owner") -> int:
    role = role if role in ADMIN_ROLES else "auditor"
    ts = now_str()
    with connect() as con:
        cur = con.execute(
            "INSERT INTO admins(username, password_hash, password_changed_at, created_at, "
            "display_name, role) VALUES(?,?,?,?,?,?)",
            (username, password_hash, ts, ts, display_name or username, role))
        return int(cur.lastrowid)


def update_admin_role(admin_id: int, role: str) -> None:
    if role not in ADMIN_ROLES:
        raise ValueError("未知角色")
    with connect() as con:
        con.execute("UPDATE admins SET role=? WHERE id=?", (role, admin_id))


def delete_admin(admin_id: int) -> None:
    with connect() as con:
        con.execute("DELETE FROM admins WHERE id=?", (admin_id,))


def update_admin_identity(old_username: str, new_username: str, display_name: str) -> None:
    with connect() as con:
        con.execute(
            "UPDATE admins SET username=?, display_name=? WHERE username=?",
            (new_username, display_name, old_username),
        )


def update_admin_totp(username: str, secret: str, enabled: int, recovery: str = "",
                      last_step: int = 0) -> None:
    with connect() as con:
        con.execute(
            "UPDATE admins SET totp_secret=?, totp_enabled=?, totp_recovery=?, totp_last_step=? "
            "WHERE username=?", (secret, int(bool(enabled)), recovery, int(last_step), username),
        )


def set_admin_last_step(username: str, step: int) -> None:
    with connect() as con:
        con.execute("UPDATE admins SET totp_last_step=? WHERE username=?", (int(step), username))


def update_admin_recovery(username: str, recovery: str) -> None:
    with connect() as con:
        con.execute("UPDATE admins SET totp_recovery=? WHERE username=?", (recovery, username))


# ---------------------------------------------------------------- 公钥 / 永久封禁 / 回收站

def list_user_public_keys(user_id: int) -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute(
            "SELECT * FROM user_public_keys WHERE user_id=? ORDER BY id", (user_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def replace_user_public_keys(user_id: int, keys: list[dict[str, str]]) -> None:
    with connect() as con:
        con.execute("DELETE FROM user_public_keys WHERE user_id=?", (user_id,))
        for key in keys:
            con.execute(
                "INSERT INTO user_public_keys(user_id, key_type, key_data, comment, created_at) "
                "VALUES(?,?,?,?,?)",
                (user_id, key["key_type"], key["key_data"], key.get("comment", ""), now_str()),
            )


def touch_public_key(key_id: int) -> None:
    with connect() as con:
        con.execute("UPDATE user_public_keys SET last_used=? WHERE id=?", (now_str(), key_id))


def load_permanent_bans() -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute("SELECT * FROM permanent_bans WHERE active=1 ORDER BY created_at").fetchall()
    return [dict(r) for r in rows]


def add_permanent_ban(ip: str, reason: str, created_by: str) -> None:
    with connect() as con:
        con.execute(
            "INSERT INTO permanent_bans(ip, reason, created_by, created_at, active) "
            "VALUES(?,?,?,?,1) ON CONFLICT(ip) DO UPDATE SET reason=excluded.reason, "
            "created_by=excluded.created_by, created_at=excluded.created_at, active=1",
            (ip, reason, created_by, now_str()),
        )


def remove_permanent_ban(ip: str) -> None:
    with connect() as con:
        con.execute("UPDATE permanent_bans SET active=0 WHERE ip=?", (ip,))


def list_recycle(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute(
            "SELECT * FROM recycle_items WHERE restored_at IS NULL ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def add_recycle_item(original_path: str, name: str, kind: str, size: int, reason: str,
                     username: str, stored_path: str) -> int:
    with connect() as con:
        cur = con.execute(
            "INSERT INTO recycle_items(original_path, name, kind, size, reason, username, "
            "stored_path, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (original_path, name, kind, size, reason, username, stored_path, now_str()),
        )
        return int(cur.lastrowid)


def get_recycle_item(item_id: int) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM recycle_items WHERE id=?", (item_id,)).fetchone()
    return dict(row) if row else None


def mark_recycle_restored(item_id: int, restored_at: str | None = None) -> None:
    with connect() as con:
        con.execute("UPDATE recycle_items SET restored_at=? WHERE id=?",
                    (restored_at or now_str(), item_id))


def delete_recycle_item(item_id: int) -> None:
    with connect() as con:
        con.execute("DELETE FROM recycle_items WHERE id=?", (item_id,))


def purge_recycle_metadata(days: int) -> int:
    if days <= 0:
        return 0
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with connect() as con:
        cur = con.execute("DELETE FROM recycle_items WHERE created_at < ?", (cutoff,))
        return cur.rowcount


# ---------------------------------------------------------------- 1.9.9 版本快照
def add_version_snapshot(group_id: object, vpath: str, stored_path: str, size: int,
                         sha256: str, username: str) -> int:
    with connect() as con:
        cur = con.execute(
            "INSERT INTO version_snapshots(group_id, vpath, stored_path, size, sha256, "
            "username, created_at) VALUES(?,?,?,?,?,?,?)",
            (str(group_id or ""), vpath, stored_path, int(size), sha256, username, now_str()),
        )
        return int(cur.lastrowid)


def list_version_snapshots(group: str = "", keyword: str = "", limit: int = 200
                           ) -> list[dict[str, Any]]:
    sql = "SELECT * FROM version_snapshots WHERE 1=1"
    args: list[Any] = []
    if group:
        sql += " AND group_id = ?"
        args.append(str(group))
    if keyword:
        sql += " AND vpath LIKE ?"
        args.append("%" + str(keyword) + "%")
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    with connect() as con:
        rows = con.execute(sql, tuple(args)).fetchall()
    return [dict(r) for r in rows]


def get_version_snapshot(snap_id: int) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM version_snapshots WHERE id=?", (snap_id,)).fetchone()
    return dict(row) if row else None


def delete_version_snapshot(snap_id: int) -> None:
    with connect() as con:
        con.execute("DELETE FROM version_snapshots WHERE id=?", (snap_id,))


def prune_version_snapshots(paths: list[str]) -> int:
    """被保留策略删掉的快照文件，同步清掉登记行。"""
    if not paths:
        return 0
    removed = 0
    with connect() as con:
        for item in paths:
            cur = con.execute("DELETE FROM version_snapshots WHERE stored_path=?", (str(item),))
            removed += cur.rowcount
    return removed


# ---------------------------------------------------------------- 1.9.12 流量统计
# 日粒度累计，主键 (username, day)；月/区间靠 SUM 汇总，不再单独存月表。

def traffic_add_rows(rows: list[tuple[str, str, int, int]]) -> int:
    """批量累加：rows 为 (username, day, up_bytes, down_bytes)，按主键 upsert 相加。"""
    if not rows:
        return 0
    with connect() as con:
        con.executemany(
            "INSERT INTO traffic_daily(username, day, up_bytes, down_bytes) VALUES(?,?,?,?) "
            "ON CONFLICT(username, day) DO UPDATE SET "
            "up_bytes=up_bytes+excluded.up_bytes, down_bytes=down_bytes+excluded.down_bytes",
            [(str(u), str(d), int(up), int(down)) for u, d, up, down in rows],
        )
    return len(rows)


def traffic_rows(day_from: str, day_to: str, username: str = "") -> list[dict[str, Any]]:
    """区间内的原始日行；username 为空表示全部账号。"""
    sql = ("SELECT username, day, up_bytes, down_bytes FROM traffic_daily "
           "WHERE day BETWEEN ? AND ?")
    args: list[Any] = [str(day_from), str(day_to)]
    if username:
        sql += " AND username=?"
        args.append(str(username))
    sql += " ORDER BY day, username"
    with connect() as con:
        rows = con.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def traffic_user_range(username: str, day_from: str, day_to: str) -> tuple[int, int]:
    with connect() as con:
        row = con.execute(
            "SELECT COALESCE(SUM(up_bytes),0) AS up, COALESCE(SUM(down_bytes),0) AS down "
            "FROM traffic_daily WHERE username=? AND day BETWEEN ? AND ?",
            (str(username), str(day_from), str(day_to)),
        ).fetchone()
    return int(row["up"]), int(row["down"])


def traffic_purge_before(day: str) -> int:
    """清掉指定日期之前的历史流量行（默认保留 400 天）。"""
    with connect() as con:
        cur = con.execute("DELETE FROM traffic_daily WHERE day < ?", (str(day),))
        return cur.rowcount


# ------------------------------------------------------------------ 未完成上传（1.9.14 / #38）

def pending_begin(username: str, protocol: str, vpath: str, local_path: str) -> int:
    """上传开始时登记一行，返回行 ID（0 表示登记失败，不影响传输）。"""
    stamp = now_str()
    try:
        with connect() as con:
            cur = con.execute(
                "INSERT INTO pending_uploads (username, protocol, vpath, local_path, "
                "bytes_done, started_at, updated_at, state) VALUES (?,?,?,?,0,?,?, 'running')",
                (str(username or ""), str(protocol or ""), str(vpath or ""),
                 str(local_path or ""), stamp, stamp),
            )
            return int(cur.lastrowid or 0)
    except sqlite3.Error:
        return 0


def pending_progress(pending_id: int, bytes_done: int) -> None:
    if not pending_id:
        return
    try:
        with connect() as con:
            con.execute("UPDATE pending_uploads SET bytes_done=?, updated_at=? WHERE id=?",
                        (int(bytes_done), now_str(), int(pending_id)))
    except sqlite3.Error:
        log.debug("database.py:1835 except sqlite3.Error:", exc_info=True)


def pending_finish(pending_id: int, ok: bool, bytes_done: int = 0) -> None:
    """正常结束删行；失败或中断留一行 broken，供管理台显示并清理。"""
    if not pending_id:
        return
    try:
        with connect() as con:
            if ok:
                con.execute("DELETE FROM pending_uploads WHERE id=?", (int(pending_id),))
            else:
                con.execute("UPDATE pending_uploads SET state='broken', bytes_done=?, "
                            "updated_at=? WHERE id=?",
                            (int(bytes_done or 0), now_str(), int(pending_id)))
    except sqlite3.Error:
        log.debug("database.py:1851 except sqlite3.Error:", exc_info=True)


def pending_mark_running_broken() -> int:
    """启动时调用：上一进程留下的 running 行都是被中断的上传，统一转成 broken。"""
    try:
        with connect() as con:
            cur = con.execute(
                "UPDATE pending_uploads SET state='broken', updated_at=? WHERE state='running'",
                (now_str(),),
            )
            return int(cur.rowcount or 0)
    except sqlite3.Error:
        return 0


def pending_find_path(local_path: str) -> dict[str, Any] | None:
    """1.9.16（#39）：按真实路径查最近一条未完成上传（进行中或已中断）。"""
    path = (local_path or "").strip()
    if not path:
        return None
    with connect() as con:
        row = con.execute(
            "SELECT * FROM pending_uploads WHERE local_path=? AND state IN ('running','broken') "
            "ORDER BY id DESC LIMIT 1", (path,)).fetchone()
    return dict(row) if row else None


def pending_list(state: str = "broken", limit: int = 200) -> list[dict[str, Any]]:
    sql = "SELECT * FROM pending_uploads"
    params: list[Any] = []
    if state:
        sql += " WHERE state=?"
        params.append(str(state))
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(int(limit))
    with connect() as con:
        return [dict(row) for row in con.execute(sql, params).fetchall()]


def pending_get(pending_id: int) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM pending_uploads WHERE id=?",
                          (int(pending_id),)).fetchone()
    return dict(row) if row else None


def pending_delete(pending_id: int) -> bool:
    with connect() as con:
        cur = con.execute("DELETE FROM pending_uploads WHERE id=?", (int(pending_id),))
        return bool(cur.rowcount)


def pending_purge_before(stamp: str) -> int:
    """清掉 updated_at 早于给定时间的记录（不管状态），返回删除条数。"""
    with connect() as con:
        cur = con.execute("DELETE FROM pending_uploads WHERE updated_at < ?", (str(stamp),))
        return int(cur.rowcount or 0)


def pending_stats() -> dict[str, int]:
    with connect() as con:
        rows = con.execute("SELECT state, COUNT(*) AS n FROM pending_uploads GROUP BY state"
                           ).fetchall()
    out = {"running": 0, "broken": 0}
    for row in rows:
        out[str(row["state"])] = int(row["n"])
    out["total"] = sum(v for k, v in out.items() if k != "total")
    return out

# ---------------------------------------------------------------- 额外授权目录（1.9.15 / #33）
def list_user_roots(user_id: int) -> list[dict[str, Any]]:
    """账号挂载的额外目录，按挂载名排序。"""
    if not user_id:
        return []
    with connect() as con:
        rows = con.execute("SELECT * FROM user_roots WHERE user_id=? ORDER BY name",
                           (int(user_id),)).fetchall()
    return [dict(row) for row in rows]


def get_user_root(root_id: int) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM user_roots WHERE id=?", (int(root_id),)).fetchone()
    return dict(row) if row else None


def add_user_root(user_id: int, name: str, path: str) -> int:
    with connect() as con:
        cur = con.execute(
            "INSERT INTO user_roots (user_id, name, path, created_at) VALUES (?, ?, ?, ?)",
            (int(user_id), str(name), str(path), now_str()))
    return int(cur.lastrowid)


def update_user_root(root_id: int, name: str, path: str) -> None:
    with connect() as con:
        con.execute("UPDATE user_roots SET name=?, path=? WHERE id=?",
                    (str(name), str(path), int(root_id)))


def delete_user_root(root_id: int) -> bool:
    with connect() as con:
        cur = con.execute("DELETE FROM user_roots WHERE id=?", (int(root_id),))
    return cur.rowcount > 0


def count_user_roots() -> int:
    with connect() as con:
        row = con.execute("SELECT COUNT(*) AS n FROM user_roots").fetchone()
    return int(row["n"] if row else 0)