# -*- coding: utf-8 -*-
"""1.9.20（审查意见 #70）：数据库结构版本化迁移与回滚。

为什么要有这一层
----------------
1.9.20 之前，``init_db()`` 一直是「建表 if not exists + 用 PRAGMA table_info 判断补列」的
幂等写法。好处是老库新库都能跑通，坏处是：

* 没有版本号，无法回答「这个库升到哪一版了」；
* 升级执行到一半失败（断电、磁盘满、并发写锁）时没有任何退路，库可能停在半新半旧的状态；
* 想退回上一版，只能手工找备份。

这里补三件事：
1. ``PRAGMA user_version`` 记结构版本，``db_migrations`` 表记每次迁移的时间与迁移前备份；
2. 迁移前自动做一份整库备份（SQLite backup API，运行中也能拿到一致的快照）；
3. 迁移失败自动回滚到那份备份，并提供 ``status`` / ``rollback`` 命令行。

迁移步骤的定义集中在 ``STEPS``，新增结构变更时追加一条即可，不要再去改 ``init_db`` 的散装 ALTER。
"""
from __future__ import annotations

import logging
import os
import sqlite3
import time
from typing import Any, Callable

from .config import DATA_DIR, DB_PATH

log = logging.getLogger("dbmigrate")

# 当前代码期望的结构版本。新增结构变更时 +1，并在 STEPS 末尾追加对应步骤。
SCHEMA_VERSION = 6

BACKUP_DIR = DATA_DIR / "db_backup"
HISTORY_TABLE = "db_migrations"


def _baseline(con: sqlite3.Connection) -> None:
    """基线结构由 database._apply_schema 注入，这里是占位（正常不会被调用）。"""
    raise RuntimeError("基线迁移需要由 database.init_db 注入")


def _add_group_max_kbps(con: sqlite3.Connection) -> list[str]:
    """2.0.1：账号组带宽共享池列（KB/s，0 表示组不额外限速）。"""
    cols = [r[1] for r in con.execute("PRAGMA table_info(groups)").fetchall()]
    done = []
    if "max_kbps" not in cols:
        con.execute("ALTER TABLE groups ADD COLUMN max_kbps INTEGER NOT NULL DEFAULT 0")
        done.append("groups.max_kbps")
    return done


def _add_batch_jobs(con: sqlite3.Connection) -> list[str]:
    """2.0.9：批量治理批次表（快照 + 回滚标记）。"""
    con.execute(
        "CREATE TABLE IF NOT EXISTS batch_jobs ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "batch_no TEXT NOT NULL UNIQUE,"
        "action TEXT NOT NULL,"
        "admin TEXT NOT NULL DEFAULT '',"
        "template_name TEXT NOT NULL DEFAULT '',"
        "target_count INTEGER NOT NULL DEFAULT 0,"
        "changed_count INTEGER NOT NULL DEFAULT 0,"
        "skipped_count INTEGER NOT NULL DEFAULT 0,"
        "summary TEXT NOT NULL DEFAULT '',"
        "snapshot TEXT NOT NULL DEFAULT '{}',"
        "rolled_back INTEGER NOT NULL DEFAULT 0,"
        "created_at TEXT NOT NULL DEFAULT '')")
    con.execute("CREATE INDEX IF NOT EXISTS idx_batch_created "
                "ON batch_jobs(created_at DESC)")
    return ["batch_jobs"]


def _add_audit_query_index(con: sqlite3.Connection) -> list[str]:
    """2.0.13：审计检索留痕——为「账号 + 时间」「事件 + 时间」两路筛选建复合索引。"""
    con.execute("CREATE INDEX IF NOT EXISTS idx_audit_user_ts "
                "ON audit_logs(username, ts DESC)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_audit_action_ts "
                "ON audit_logs(event, ts DESC)")
    return ["idx_audit_user_ts", "idx_audit_action_ts"]


def _add_lifecycle_columns(con: sqlite3.Connection) -> list[str]:
    """2.0.14：账号生命周期——到期提醒标记与停用原因，并给到期时间建索引。"""
    cols = [r[1] for r in con.execute("PRAGMA table_info(users)").fetchall()]
    done = []
    for col, ddl in (("expire_warned_at", "TEXT NOT NULL DEFAULT ''"),
                     ("disabled_reason", "TEXT NOT NULL DEFAULT ''")):
        if col not in cols:
            con.execute("ALTER TABLE users ADD COLUMN %s %s" % (col, ddl))
            done.append("users.%s" % col)
    con.execute("CREATE INDEX IF NOT EXISTS idx_users_expires ON users(expires_at)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_users_enabled ON users(enabled)")
    done.extend(["idx_users_expires", "idx_users_enabled"])
    return done


# (版本号, 说明, 执行函数)；"baseline" 表示由 database 注入的基线结构步骤
def _add_group_retention(con: sqlite3.Connection) -> list[str]:
    """2.0.16：账号组文件保留天数（0 表示继承全局默认 / 不启用）。"""
    cols = [r[1] for r in con.execute("PRAGMA table_info(groups)").fetchall()]
    done = []
    if "retention_days" not in cols:
        con.execute("ALTER TABLE groups ADD COLUMN retention_days INTEGER NOT NULL DEFAULT 0")
        done.append("groups.retention_days")
    return done


STEPS: list[tuple[int, str, Any]] = [
    (1, "1.9.20 基线结构：建表、历史列补齐、默认设置", "baseline"),
    (2, "2.0.1 账号组带宽共享池：groups.max_kbps", _add_group_max_kbps),
    (3, "2.0.9 批量治理批次表：batch_jobs", _add_batch_jobs),
    (4, "2.0.13 审计检索留痕：账号 / 事件复合索引", _add_audit_query_index),
    (5, "2.0.14 账号生命周期：提醒标记 / 停用原因 / 到期索引", _add_lifecycle_columns),
    (6, "2.0.16 存储与保留：groups.retention_days", _add_group_retention),
]


def _ensure_history(con: sqlite3.Connection) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS %s ("
        "version INTEGER PRIMARY KEY,"
        "name TEXT NOT NULL DEFAULT '',"
        "applied_at TEXT NOT NULL DEFAULT '',"
        "backup_path TEXT NOT NULL DEFAULT '',"
        "ok INTEGER NOT NULL DEFAULT 1)" % HISTORY_TABLE
    )


def current_version(con: sqlite3.Connection) -> int:
    row = con.execute("PRAGMA user_version").fetchone()
    if not row:
        return 0
    return int(row[0] or 0)


def applied_history(con: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
    """返回已登记迁移的列表（新→旧）；没有表时返回空列表。"""
    own = con is None
    if own:
        con = _connect()
    try:
        _ensure_history(con)
        rows = con.execute(
            "SELECT version, name, applied_at, backup_path, ok FROM %s ORDER BY version DESC"
            % HISTORY_TABLE).fetchall()
    except sqlite3.Error:
        return []
    finally:
        if own:
            con.close()
    return [{"version": r[0], "name": r[1], "applied_at": r[2],
             "backup_path": r[3], "ok": bool(r[4])} for r in rows]


def _db_path() -> str:
    return str(DB_PATH)


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(_db_path(), timeout=15)
    con.row_factory = sqlite3.Row
    return con


def backup_db(version: int) -> str:
    """迁移前备份整库，返回备份文件路径；失败返回空串（不阻断迁移）。"""
    try:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        path = str(BACKUP_DIR / ("db-v%d-%s.sqlite3" % (version, time.strftime("%Y%m%d-%H%M%S"))))
        src = sqlite3.connect(_db_path(), timeout=15)
        try:
            dst = sqlite3.connect(path)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        os.chmod(path, 0o600)
        log.info("迁移前已备份数据库 v%d -> %s", version, path)
        return path
    except Exception:  # noqa: BLE001 - 备份失败不阻断迁移，但必须留痕
        log.exception("迁移前备份数据库失败 v=%d", version)
        return ""


def restore_backup(backup_path: str) -> bool:
    """把备份文件覆盖回主库（同时清掉 -wal / -shm），成功返回 True。"""
    if not backup_path or not os.path.exists(backup_path):
        return False
    try:
        target = _db_path()
        for suffix in ("", "-wal", "-shm"):
            victim = target + suffix
            if suffix and os.path.exists(victim):
                os.remove(victim)
        with open(backup_path, "rb") as src, open(target, "wb") as dst:
            dst.write(src.read())
        log.warning("数据库已回滚到备份 %s", backup_path)
        return True
    except Exception:  # noqa: BLE001
        log.exception("回滚数据库失败 backup=%s", backup_path)
        return False


def upgrade(con: sqlite3.Connection, target: int = SCHEMA_VERSION,
            baseline: Callable[[sqlite3.Connection], None] | None = None,
            db_path: str = "") -> dict[str, Any]:
    """把库升到 target 版本。

    返回 ``{"ok", "from", "to", "applied", "backup", "need_restore", "detail"}``；
    ``need_restore`` 非空表示失败且需要把连接关掉后调用 ``restore_backup`` 复原。
    """
    _ensure_history(con)
    start = current_version(con)
    report: dict[str, Any] = {"ok": True, "from": start, "to": start, "applied": [],
                              "backup": "", "need_restore": "", "detail": ""}
    if start >= target:
        return report
    if start > 0:
        report["backup"] = backup_db(start)
    for version, name, step in STEPS:
        if version <= start or version > target:
            continue
        try:
            if step == "baseline":
                if baseline is None:
                    raise RuntimeError("缺少基线迁移实现")
                baseline(con)
            else:
                step(con)
            con.execute(
                "INSERT INTO %s(version, name, applied_at, backup_path, ok) VALUES(?,?,?,?,1) "
                "ON CONFLICT(version) DO UPDATE SET name=excluded.name, "
                "applied_at=excluded.applied_at, backup_path=excluded.backup_path, ok=1"
                % HISTORY_TABLE,
                (version, name, time.strftime("%Y-%m-%d %H:%M:%S"), report["backup"]))
            con.execute("PRAGMA user_version=%d" % int(version))
            report["applied"].append({"version": version, "name": name})
            report["to"] = version
        except Exception as exc:  # noqa: BLE001
            log.exception("结构迁移失败 v%d %s", version, name)
            try:
                con.rollback()
            except Exception:  # noqa: BLE001
                log.debug("迁移失败后 rollback 异常", exc_info=True)
            report.update({"ok": False, "detail": "%s: %s" % (name, exc),
                           "need_restore": report["backup"]})
            return report
    log.info("数据库结构迁移完成 v%d -> v%d（%d 步）",
             start, report["to"], len(report["applied"]))
    try:
        con.commit()
    except Exception:  # noqa: BLE001
        log.debug("迁移后提交异常", exc_info=True)
    return report


def rollback(target: int = 0) -> dict[str, Any]:
    """回滚到 target 版本：用「升级到 target+1 之前」的那份备份覆盖主库。"""
    path = _db_path()
    if not os.path.exists(path):
        return {"ok": False, "detail": "数据库文件不存在", "to": 0}
    con = _connect()
    try:
        cur = current_version(con)
        rows = applied_history(con)
    finally:
        con.close()
    if cur <= target:
        return {"ok": True, "from": cur, "to": cur, "detail": "已处于目标版本或更低"}
    backup = ""
    for row in rows:
        if row["version"] > target and row["backup_path"]:
            backup = row["backup_path"]
            break
    if not restore_backup(backup):
        return {"ok": False, "from": cur, "to": cur,
                "detail": "找不到可用的迁移前备份，未做任何改动"}
    con = _connect()
    try:
        _ensure_history(con)
        con.execute("DELETE FROM %s WHERE version > ?" % HISTORY_TABLE, (int(target),))
        con.execute("PRAGMA user_version=%d" % int(target))
        con.commit()
    finally:
        con.close()
    return {"ok": True, "from": cur, "to": target, "backup": backup}


def status() -> dict[str, Any]:
    """当前版本、目标版本、待执行步骤与历史记录。"""
    path = _db_path()
    if not os.path.exists(path):
        return {"exists": False, "current": 0, "target": SCHEMA_VERSION,
                "pending": [s[0] for s in STEPS if s[0] <= SCHEMA_VERSION], "history": []}
    con = _connect()
    try:
        cur = current_version(con)
        hist = applied_history(con)
    finally:
        con.close()
    return {"exists": True, "current": cur, "target": SCHEMA_VERSION,
            "pending": [s[0] for s in STEPS if cur < s[0] <= SCHEMA_VERSION],
            "history": hist, "db": path}


def cli(argv: list[str] | None = None) -> int:
    """命令行入口：python -m app.dbmigrate [status|rollback N]。"""
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    action = args[0] if args else "status"
    if action == "status":
        info = status()
        print("数据库：%s" % info.get("db", "(未创建)"))
        print("当前结构版本：v%d，程序要求：v%d" % (info["current"], info["target"]))
        print("待执行步骤：%s" % (info["pending"] or "无"))
        for row in info["history"]:
            print("  v%-3d %s  %s  备份=%s" % (row["version"], row["applied_at"], row["name"],
                                              os.path.basename(row["backup_path"]) or "-"))
        return 0
    if action == "rollback":
        target = int(args[1]) if len(args) > 1 else 0
        result = rollback(target)
        print(("已回滚 v%d -> v%d" % (result.get("from", 0), result.get("to", 0)))
              if result.get("ok") else ("回滚失败：%s" % result.get("detail")))
        return 0 if result.get("ok") else 1
    print("用法：python -m app.dbmigrate status | rollback <目标版本>")
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(cli())
