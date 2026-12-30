# -*- coding: utf-8 -*-
"""2.0.10（安装与升级体验）：就地升级向导、版本回滚、升级后自检。

为什么单独做一层
----------------
在这之前升级的姿势是「卸载旧的、装新的」：配置与数据到底有没有保留，只能靠人工确认；
装完发现起不来，唯一的退路是 2.0.4 的整机备份包，操作门槛高。这一层补三件事：

1. **升级前可回答「会保留什么」**：``plan()`` 把数据目录、账号 / 账号组 / 审计 / 设置
   的去向逐项写清楚，``preflight()`` 在动手前把「磁盘够不够、数据目录能不能写、
   库里结构版本是不是比程序新」这些硬条件先验一遍；
2. **升级前后各留一份快照**：``create_snapshot()`` 把全部设置与版本元信息（含 exe 指纹）
   存到 ``data/upgrade_snapshots/<时间>-<标签>/``，exe 在打包版下也一起留；
   ``rollback()`` 按快照把设置写回去，并把上一版 exe 暂存到 ``restore/`` 供停服务后替换；
3. **升级完自检五项**：库结构版本、主机密钥、端口占用、服务状态、审计写入健康，
   任何一项不过都能在升级后第一眼看到，而不是等用户报「连不上」。

设计取舍
--------
- 所有动作都幂等、可重跑；回滚只写设置，不动账号数据，删账号这类事不该藏在「回滚」里；
- exe 替换在 Windows 上无法对正在运行的进程做，所以只做「暂存 + 明确提示」，不假装已完成；
- 快照只保留最近 ``KEEP_SNAPSHOTS`` 份，避免每次升级都堆几十兆。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Iterable

from . import database as db
from . import dbmigrate
from .config import (APP_VERSION, DATA_DIR, DB_PATH, HOST_KEY_PATH, SECRET_KEY_PATH)

log = logging.getLogger("upgrade")

SNAPSHOT_ROOT = DATA_DIR / "upgrade_snapshots"
JOURNAL_PATH = DATA_DIR / "upgrade_journal.jsonl"
KEEP_SNAPSHOTS = 3
SETTINGS_NAME = "settings.json"
META_NAME = "meta.json"
EXE_NAME = "WeishiFTP.exe"
RESTORE_DIRNAME = "restore"
# 2.1.4：快照里带数据库副本，回退才能连数据一起退；替换在下次启动前完成
DB_NAME = "db.sqlite"
PENDING_DB_NAME = "db-to-restore.sqlite"
LAST_VERSION_NAME = "last_version.txt"

OK, WARN, BAD, UNKNOWN = "ok", "warn", "bad", "unknown"
_STATUS_TEXT = {OK: "正常", WARN: "注意", BAD: "异常", UNKNOWN: "未知"}

SELF_CHECK_STEPS = (
    ("migration", "数据库结构版本"),
    ("login", "管理员可登录"),
    ("accounts", "账号数一致"),
    ("hostkey", "主机密钥"),
    ("ports", "端口占用"),
    ("service", "服务状态"),
    ("audit", "审计写入"),
)

PRESERVED = (
    ("账号与账号组", "账号、密码哈希、公钥、授权目录、配额与限速全部保留"),
    ("权限模板与批量批次", "模板和 batch_jobs 历史（含可回滚快照）保留"),
    ("审计日志", "audit_logs 与哈希链原样保留，不重建、不截断"),
    ("系统设置", "端口、策略、告警、白名单等设置项保留，升级后仍按原值生效"),
    ("主机密钥与审计密钥", "data\\host_key 与 data\\secret.key 保留，客户端不需要重新信任主机"),
    ("回收站与版本快照", "回收站条目与文件版本快照保留"),
)

PLAN_STEPS = (
    {"key": "preflight", "title": "① 环境预检",
     "detail": "检查数据目录可写、剩余空间、库结构版本与程序是否匹配；不通过就不要开始升级。"},
    {"key": "snapshot", "title": "② 升级前快照",
     "detail": "把全部设置、版本与 exe 指纹存成快照（保留最近 5 份），升级后异常可回滚。"},
    {"key": "install", "title": "③ 就地安装",
     "detail": "直接运行新版 Setup 覆盖安装；安装器只替换程序文件，不会动数据目录。"},
    {"key": "selfcheck", "title": "④ 升级后自检",
     "detail": "结构版本、主机密钥、端口、服务状态、审计写入五项逐个确认，异常项直接给处理建议。"},
)


def snapshot_root() -> Path:
    return Path(SNAPSHOT_ROOT)


def journal_path() -> Path:
    return Path(JOURNAL_PATH)


# ---------------------------------------------------------------- 预检

def _item(group: str, name: str, status: str, value: str, hint: str = "") -> dict[str, Any]:
    return {"group": group, "name": name, "status": status,
            "status_text": _STATUS_TEXT.get(status, status), "value": value, "hint": hint}


def _free_mb(path: Path) -> int:
    probe = Path(path)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        return int(shutil.disk_usage(str(probe)).free // (1024 * 1024))
    except Exception:  # noqa: BLE001 - 读不到就按未知处理
        return -1


def _writable(path: Path) -> bool:
    try:
        target = Path(path)
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".upgrade_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:  # noqa: BLE001
        return False


def preflight() -> dict[str, Any]:
    """升级前硬条件检查（只读 + 一个临时文件探写），返回与体检同形状的报告。"""
    items: list[dict[str, Any]] = []
    exists = Path(DB_PATH).exists()
    free = _free_mb(Path(DATA_DIR))
    if free < 0:
        items.append(_item("环境", "数据目录剩余空间", UNKNOWN, "无法读取", "路径不可访问"))
    elif free < 512:
        items.append(_item("环境", "数据目录剩余空间", BAD, "剩余 %d MB" % free,
                           "不足 512 MB，升级与数据库迁移都可能失败，先清理再升级"))
    elif free < 2048:
        items.append(_item("环境", "数据目录剩余空间", WARN, "剩余 %.1f GB" % (free / 1024),
                           "够用但偏紧，建议先做一次全量备份"))
    else:
        items.append(_item("环境", "数据目录剩余空间", OK, "剩余 %.1f GB" % (free / 1024),
                           "空间充足"))
    writable = _writable(Path(DATA_DIR))
    items.append(_item("环境", "数据目录可写", OK if writable else BAD,
                       "可写" if writable else "不可写",
                       "升级要写数据库与快照" if writable else
                       "检查目录权限与杀软拦截，否则迁移与快照都会失败"))
    if not exists:
        items.append(_item("数据库", "库文件", UNKNOWN, "尚未创建",
                           "首次安装无需预检，直接安装即可"))
    else:
        try:
            info = dbmigrate.status()
            cur, target = int(info.get("current") or 0), int(info.get("target") or 0)
            if cur > target:
                items.append(_item("数据库", "结构版本", BAD,
                                   "库 v%d 高于程序 v%d" % (cur, target),
                                   "装的是旧版程序却连着新版库：确认是不是回滚错了包，"
                                   "不要在此状态下启动服务，先装回更新的版本"))
            elif info.get("pending"):
                items.append(_item("数据库", "结构版本", OK, "库 v%d → 程序 v%d" % (cur, target),
                                   "升级后启动会自动迁移，迁移前会自动备份"))
            else:
                items.append(_item("数据库", "结构版本", OK, "v%d（已是最新）" % cur, "无需迁移"))
        except Exception as exc:  # noqa: BLE001
            items.append(_item("数据库", "结构版本", BAD, "读取失败",
                               "%s: %s" % (type(exc).__name__, exc)))
    items.append(_item("版本", "当前程序", OK if APP_VERSION else WARN,
                       APP_VERSION or "未知",
                       "目标版本以 Setup 为准；指南里的步骤与注意事项按同一版本编写"))
    counts = {key: sum(1 for it in items if it["status"] == key) for key in (OK, WARN, BAD, UNKNOWN)}
    overall = BAD if counts[BAD] else (WARN if counts[WARN] else
                                       (UNKNOWN if counts[UNKNOWN] and not counts[OK] else OK))
    groups: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        groups.setdefault(it["group"], []).append(it)
    return {"items": items, "groups": groups, "counts": counts, "overall": overall,
            "overall_text": _STATUS_TEXT.get(overall, overall),
            "ready": counts[BAD] == 0,
            "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}


# ---------------------------------------------------------------- 计划

def plan() -> dict[str, Any]:
    """升级向导页要展示的全部信息：当前版本、保留清单、步骤与快照状态。"""
    installed = ""
    try:
        from . import buildinfo
        installed = str(buildinfo.info().get("build_time") or "")
    except Exception:  # noqa: BLE001 - 构建信息缺失不影响向导
        log.debug("读取构建信息失败", exc_info=True)
    snaps = list_snapshots()
    return {
        "current_version": APP_VERSION,
        "build_time": installed,
        "data_dir": str(DATA_DIR),
        "db_path": str(DB_PATH),
        "frozen": bool(getattr(sys, "frozen", False)),
        "preserved": [{"name": n, "detail": d} for n, d in PRESERVED],
        "steps": [dict(s) for s in PLAN_STEPS],
        "snapshots": snaps,
        "latest": snaps[0] if snaps else None,
        "keep": KEEP_SNAPSHOTS,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------- 快照

def _sha256(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    try:
        with open(str(path), "rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(block)
    except Exception:  # noqa: BLE001
        return ""
    return digest.hexdigest().upper()


def _current_exe() -> Path | None:
    if not getattr(sys, "frozen", False):
        return None
    exe = Path(sys.executable)
    return exe if exe.exists() else None


def _copy_db(dst: Path) -> dict[str, Any]:
    """用 sqlite 在线备份把数据库复制进快照（直接拷运行中的文件会拿到半份库）。"""
    if not Path(DB_PATH).exists():
        return {"size": 0, "sha256": "", "note": "数据库尚不存在"}
    tmp = dst.with_suffix(".tmp")
    try:
        import sqlite3
        src = sqlite3.connect(str(DB_PATH))
        try:
            out = sqlite3.connect(str(tmp))
            try:
                src.backup(out)
            finally:
                out.close()
        finally:
            src.close()
        os.replace(str(tmp), str(dst))
        try:
            os.chmod(str(dst), 0o600)
        except OSError:  # noqa: BLE001 - 只读介质上设权限失败不影响快照可用
            log.debug("设置快照数据库权限失败", exc_info=True)
        return {"size": int(dst.stat().st_size), "sha256": _sha256(dst), "note": ""}
    except Exception as exc:  # noqa: BLE001
        log.exception("复制数据库进快照失败")
        return {"size": 0, "sha256": "", "note": "复制数据库失败：%s: %s" % (type(exc).__name__, exc)}


def apply_pending_db() -> dict[str, Any] | None:
    """启动前替换数据库：回退快照里暂存的库换上来，旧库留在 restore/ 里。"""
    pending = snapshot_root() / RESTORE_DIRNAME / PENDING_DB_NAME
    if not pending.exists():
        return None
    backup_dir = snapshot_root() / RESTORE_DIRNAME
    stamp = time.strftime("%Y%m%d-%H%M%S")
    moved = backup_dir / ("db-before-%s.sqlite" % stamp)
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        if Path(DB_PATH).exists():
            shutil.move(str(DB_PATH), str(moved))
        for suffix in ("-wal", "-shm"):
            side = Path(str(DB_PATH) + suffix)
            if side.exists():
                shutil.move(str(side), str(backup_dir / ("db-before-%s.sqlite%s" % (stamp, suffix))))
        shutil.move(str(pending), str(DB_PATH))
        _journal("db_restore", "已用回退快照里的数据库替换当前库，旧库留在 %s" % moved)
        return {"ok": True, "replaced": str(DB_PATH), "previous": str(moved)}
    except Exception as exc:  # noqa: BLE001
        log.exception("替换数据库失败")
        _journal("db_restore", "替换数据库失败：%s: %s" % (type(exc).__name__, exc), ok=False)
        return {"ok": False, "detail": "%s: %s" % (type(exc).__name__, exc),
                "previous": str(moved)}


def create_snapshot(label: str = "upgrade") -> dict[str, Any]:
    """把设置与版本元信息（打包版含 exe）存成一份快照，返回 {"ok","dir","meta"}。"""
    root = snapshot_root()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe = "".join(ch for ch in str(label or "upgrade") if ch.isalnum() or ch in "-_") or "upgrade"
    target = root / ("%s-%s" % (stamp, safe))
    index = 1
    while target.exists():
        target = root / ("%s-%s-%d" % (stamp, safe, index))
        index += 1
    try:
        target.mkdir(parents=True, exist_ok=True)
        settings = db.get_settings()
        (target / SETTINGS_NAME).write_text(
            json.dumps(settings, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8")
        exe = _current_exe()
        exe_name = ""
        if exe is not None:
            exe_name = exe.name
            shutil.copy2(str(exe), str(target / EXE_NAME))
        try:
            stats = db.stats()
        except Exception:  # noqa: BLE001
            stats = {}
        db_copy = _copy_db(target / DB_NAME)
        meta = {
            "name": target.name,
            "version": APP_VERSION,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "created_us": int(time.time() * 1000000),
            "label": safe,
            "app_frozen": bool(getattr(sys, "frozen", False)),
            "python": "%d.%d.%d" % sys.version_info[:3],
            "data_dir": str(DATA_DIR),
            "db_path": str(DB_PATH),
            "schema_current": int(dbmigrate.status().get("current") or 0),
            "schema_target": int(dbmigrate.SCHEMA_VERSION),
            "settings_count": len(settings),
            "stats": stats,
            "accounts": int((stats or {}).get("users") or 0),
            "groups": int((stats or {}).get("groups") or 0),
            "db": db_copy,
            "exe": {"name": exe_name, "sha256": _sha256(target / EXE_NAME) if exe_name else "",
                    "size": int((target / EXE_NAME).stat().st_size) if exe_name else 0},
        }
        (target / META_NAME).write_text(
            json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        os.chmod(str(target / SETTINGS_NAME), 0o600)
        _journal("snapshot", "创建快照 %s（设置 %d 项，数据库 %s）"
                 % (target.name, len(settings), db_copy.get("size") or "未含"),
                 snapshot=target.name)
        _prune()
        return {"ok": True, "dir": str(target), "meta": meta}
    except Exception as exc:  # noqa: BLE001
        log.exception("创建升级快照失败")
        _journal("snapshot", "创建快照失败：%s: %s" % (type(exc).__name__, exc),
                 ok=False, snapshot=target.name)
        return {"ok": False, "dir": "", "meta": {}, "detail": "%s: %s" % (type(exc).__name__, exc)}


def _meta_of(path: Path) -> dict[str, Any]:
    try:
        data = json.loads((path / META_NAME).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def list_snapshots() -> list[dict[str, Any]]:
    """列出全部快照（新→旧），字段来自 meta.json，坏目录跳过。"""
    root = snapshot_root()
    if not root.exists():
        return []
    rows: list[dict[str, Any]] = []
    for child in root.iterdir():
        if not child.is_dir() or child.name == RESTORE_DIRNAME:
            continue
        meta = _meta_of(child)
        if not meta:
            continue
        meta["has_exe"] = (child / EXE_NAME).exists()
        meta["has_settings"] = (child / SETTINGS_NAME).exists()
        meta["path"] = str(child)
        rows.append(meta)
    rows.sort(key=lambda r: (str(r.get("created_at") or ""),
                             int(r.get("created_us") or 0),
                             str(r.get("name") or "")), reverse=True)
    return rows


def get_snapshot(name: str) -> dict[str, Any] | None:
    if not name:
        return None
    for row in list_snapshots():
        if row.get("name") == name:
            return row
    return None


def latest_snapshot() -> dict[str, Any] | None:
    rows = list_snapshots()
    return rows[0] if rows else None


def _prune(keep: int = KEEP_SNAPSHOTS) -> int:
    rows = list_snapshots()
    removed = 0
    for row in rows[max(0, int(keep)):]:
        try:
            shutil.rmtree(str(row.get("path") or ""), ignore_errors=True)
            removed += 1
        except Exception:  # noqa: BLE001
            log.debug("清理旧快照失败：%s", row.get("path"), exc_info=True)
    return removed


# ---------------------------------------------------------------- 回滚

def _load_settings(path: Path) -> dict[str, str]:
    try:
        data = json.loads((path / SETTINGS_NAME).read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _rollback_failed(detail: str, snapshot: str, evidence: dict[str, Any]) -> dict[str, Any]:
    """回滚失败：台账留一行可读证据，并把「为什么」按结构返回。

    2.1.46：早退分支以前只返回 detail、不记台账，事后翻 `upgrade_journal.jsonl`
    查不到这次回滚尝试——「回滚失败必须留可读证据」就是把这一行补上。
    """
    _journal("rollback", "回滚失败：%s" % detail, snapshot=str(snapshot or ""), ok=False)
    return {"ok": False, "snapshot": str(snapshot or ""), "changed": [],
            "exe_staged": "", "db_staged": "", "note": "",
            "detail": detail, "evidence": dict(evidence or {})}


def rollback(name: str = "", stage_exe: bool = True,
             restore_db: bool = False) -> dict[str, Any]:
    """按快照回滚：写回设置，并把快照里的 exe 暂存到 ``restore/``。

    只回滚设置与程序文件，**不动账号、审计与目录数据**——那些由数据备份负责。
    返回 {"ok","snapshot","changed","exe_staged","note"}；``changed`` 是真被改写的键。
    """
    row = get_snapshot(name) if name else latest_snapshot()
    if not row:
        return _rollback_failed("没有可用快照，先执行「创建快照」", "", {
            "kind": "no_snapshot", "wanted": str(name or ""),
            "snapshot_root": str(snapshot_root())})
    path = Path(str(row.get("path") or ""))
    saved = _load_settings(path)
    if not saved:
        return _rollback_failed("快照里没有可用的设置文件", str(row.get("name") or ""), {
            "kind": "no_settings", "path": str(path),
            "exists": path.exists(), "expected": SETTINGS_NAME})
    current = db.get_settings()
    changed = sorted(k for k, v in saved.items() if str(current.get(k, "")) != str(v))
    if changed:
        db.set_settings({k: saved[k] for k in changed})
    exe_staged = ""
    note = ""
    src = path / EXE_NAME
    if stage_exe and src.exists():
        target_dir = snapshot_root() / RESTORE_DIRNAME
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            staged = target_dir / ("%s-%s" % (str(row.get("version") or "old"), EXE_NAME))
            shutil.copy2(str(src), str(staged))
            exe_staged = str(staged)
            note = ("程序文件已暂存到 %s：当前进程正在运行，无法覆盖自身 exe。"
                    "停止服务后用它替换安装目录里的 WeishiFTP.exe 即可回到 %s。"
                    % (staged, row.get("version") or "上一版"))
        except Exception as exc:  # noqa: BLE001
            note = "程序文件暂存失败（%s），设置已按快照恢复" % exc
    if not note:
        note = "设置已按快照恢复；快照里没有程序文件（源码运行或快照未含 exe）"
    db_staged = ""
    if restore_db:
        src_db = path / DB_NAME
        if src_db.exists():
            try:
                target_dir = snapshot_root() / RESTORE_DIRNAME
                target_dir.mkdir(parents=True, exist_ok=True)
                staged_db = target_dir / PENDING_DB_NAME
                shutil.copy2(str(src_db), str(staged_db))
                db_staged = str(staged_db)
                note += ("数据库也排进了回退队列：下次启动前会用快照里的库替换当前库，"
                         "现在的库会留在 %s 里，随时能翻回来。" % target_dir)
            except Exception as exc:  # noqa: BLE001
                note += "数据库暂存失败（%s），只回退了设置。" % exc
        else:
            note += "快照里没有数据库副本（2.1.4 之前建的快照），只回退了设置。"
    _journal("rollback", "回滚到快照 %s，改写设置 %d 项%s%s"
             % (row.get("name"), len(changed), "，已暂存 exe" if exe_staged else "",
                "，已排入数据库回退" if db_staged else ""),
             snapshot=str(row.get("name") or ""))
    return {"ok": True, "snapshot": str(row.get("name") or ""), "changed": changed,
            "exe_staged": exe_staged, "db_staged": db_staged, "note": note, "detail": ""}


# ---------------------------------------------------------------- 自检

def _check_migration() -> dict[str, Any]:
    try:
        info = dbmigrate.status()
    except Exception as exc:  # noqa: BLE001
        return _item("升级自检", "数据库结构版本", BAD, "读取失败",
                     "%s: %s" % (type(exc).__name__, exc))
    cur, target = int(info.get("current") or 0), int(info.get("target") or 0)
    if not info.get("exists"):
        return _item("升级自检", "数据库结构版本", WARN, "库文件尚未创建",
                     "服务首次启动时会建库并迁移，启动后再看这一项")
    if cur > target:
        return _item("升级自检", "数据库结构版本", BAD, "库 v%d 高于程序 v%d" % (cur, target),
                     "程序比库旧：确认装的是不是目标版本，不要在此状态下对外提供服务")
    if cur < target:
        return _item("升级自检", "数据库结构版本", WARN, "库 v%d，程序要求 v%d" % (cur, target),
                     "还有 %d 步迁移未执行，重启服务后会自动完成（迁移前自动备份）"
                     % len(info.get("pending") or []))
    return _item("升级自检", "数据库结构版本", OK, "v%d" % cur, "已是最新结构")


def _check_login() -> dict[str, Any]:
    """能登录：至少有一个管理员账号，且密码哈希非空（升级不该把凭据弄丢）。"""
    try:
        with db.connect() as con:
            row = con.execute("SELECT COUNT(*) AS n, "
                              "SUM(CASE WHEN TRIM(COALESCE(password_hash, '')) != '' "
                              "THEN 1 ELSE 0 END) AS usable FROM admins").fetchone()
        admins = [{"count": int(row["n"] or 0)}]
        usable = [1] * int(row["usable"] or 0)
    except Exception as exc:  # noqa: BLE001
        return _item("升级自检", "管理员可登录", BAD, "读取账号失败",
                     "%s: %s" % (type(exc).__name__, exc))
    if not admins:
        return _item("升级自检", "管理员可登录", BAD, "没有任何管理员账号",
                     "升级后账号表是空的，先看数据目录是不是被换掉了")
    if not usable:
        return _item("升级自检", "管理员可登录", BAD, "%d 个账号全部没有密码哈希" % len(admins),
                     "凭据列丢失，用 --reset-admin 重置后再排查迁移")
    return _item("升级自检", "管理员可登录", OK,
                 "%d 个管理员账号，%d 个有密码凭据" % (len(admins), len(usable)))


def _check_accounts() -> dict[str, Any]:
    """账号数对：与最近一份快照记下的账号数比对，升级不该增减账号。"""
    try:
        users = int((db.stats() or {}).get("users") or 0)
        groups = int((db.stats() or {}).get("groups") or 0)
    except Exception as exc:  # noqa: BLE001
        return _item("升级自检", "账号数一致", BAD, "读取账号数失败",
                     "%s: %s" % (type(exc).__name__, exc))
    snap = latest_snapshot()
    if not snap:
        return _item("升级自检", "账号数一致", WARN, "账号 %d / 组 %d" % (users, groups),
                     "没有快照可比，升级前先点一次「创建快照」才有基准")
    expect_users = int(snap.get("accounts") or 0)
    expect_groups = int(snap.get("groups") or 0)
    if expect_users and users != expect_users:
        return _item("升级自检", "账号数一致", BAD,
                     "账号 %d（快照 %d）" % (users, expect_users),
                     "快照 %s 之后账号数变了，先确认是不是自己改的" % snap.get("name"))
    if expect_groups and groups < expect_groups:
        return _item("升级自检", "账号数一致", WARN,
                     "组 %d（快照 %d）" % (groups, expect_groups),
                     "账号组比快照少，确认升级有没有丢配置")
    return _item("升级自检", "账号数一致", OK,
                 "账号 %d / 组 %d，与快照 %s 一致" % (users, groups, snap.get("name")))


def _check_hostkey() -> dict[str, Any]:
    key = Path(HOST_KEY_PATH)
    secret = Path(SECRET_KEY_PATH)
    if not key.exists() or key.stat().st_size == 0:
        return _item("升级自检", "主机密钥", BAD, "缺失",
                     "客户端会看到主机指纹变化并告警；从备份包恢复 data\\host_key，"
                     "或确认是全新安装后让服务重新生成")
    if not secret.exists() or secret.stat().st_size == 0:
        return _item("升级自检", "主机密钥", WARN, "主机密钥在，审计密钥缺失",
                     "审计哈希链密钥缺失会导致旧链校验失败，优先从备份恢复 data\\secret.key")
    return _item("升级自检", "主机密钥", OK, "host_key 与 secret.key 均存在",
                 "客户端不需要重新信任主机")


def _port_entries(statuses: dict[str, Any] | None = None,
                  settings: dict[str, str] | None = None) -> list[dict[str, Any]]:
    settings = db.get_settings() if settings is None else settings
    statuses = statuses or {}

    def _int(key: str, fallback: int) -> int:
        try:
            return int(str(settings.get(key) or fallback))
        except (TypeError, ValueError):
            return fallback

    def _status(name: str) -> dict[str, Any]:
        value = statuses.get(name)
        return value if isinstance(value, dict) else {}

    sftp = _status("sftp")
    ftp = _status("ftp")
    return [
        {"label": "SFTP", "host": str(settings.get("sftp_host") or "0.0.0.0"),
         "port": _int("sftp_port", 2222), "running": bool(sftp.get("running"))},
        {"label": "FTP / FTPS", "host": str(settings.get("ftp_host") or "0.0.0.0"),
         "port": _int("ftp_port", 21), "running": bool(ftp.get("running")),
         "soft": str(settings.get("ftp_enabled") or "0") != "1"},
    ]


def _check_ports(statuses: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    from . import health
    try:
        rows = health.check_ports(_port_entries(statuses))
    except Exception as exc:  # noqa: BLE001
        return [_item("升级自检", "端口占用", UNKNOWN, "检查失败",
                      "%s: %s" % (type(exc).__name__, exc))]
    return [dict(row, group="升级自检") for row in rows]


def _check_service(statuses: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    statuses = statuses or {}
    items: list[dict[str, Any]] = []
    for name, label in (("sftp", "SFTP 服务"), ("ftp", "FTP 服务")):
        value = statuses.get(name)
        if not isinstance(value, dict):
            items.append(_item("升级自检", label, UNKNOWN, "未提供运行状态",
                               "升级后启动服务再看这一项"))
            continue
        running = bool(value.get("running"))
        if running:
            items.append(_item("升级自检", label, OK, "运行中",
                               "端口 %s" % (value.get("port") or "-")))
        elif name == "ftp" and str(db.get_setting("ftp_enabled", "1")) != "1":
            items.append(_item("升级自检", label, OK, "已关闭（按设置）",
                               "设置里 FTP 是关闭的，不算故障"))
        else:
            items.append(_item("升级自检", label, BAD, "未运行",
                               "看 data\\app.log 的启动段；常见原因是端口被占或密钥加载失败"))
    return items


def _check_audit() -> dict[str, Any]:
    try:
        info = db.audit_health()
    except Exception as exc:  # noqa: BLE001
        return _item("升级自检", "审计写入", BAD, "读取失败",
                     "%s: %s" % (type(exc).__name__, exc))
    failed = int(info.get("fail_total") or 0)
    pending = int(info.get("pending") or 0)
    if info.get("healthy"):
        return _item("升级自检", "审计写入", OK, "失败 %d · 待补写 %d" % (failed, pending),
                     "审计队列健康")
    return _item("升级自检", "审计写入", WARN, "失败 %d · 待补写 %d" % (failed, pending),
                 "存在写失败，服务会按错峰重试补写；持续不降就查磁盘空间与库锁")


def self_check(statuses: dict[str, Any] | None = None) -> dict[str, Any]:
    """升级后自检七项（2.1.4 起加「能登录」与「账号数对」），返回与 ``preflight()`` 同形状的报告。"""
    items: list[dict[str, Any]] = [_check_migration(), _check_login(), _check_accounts(),
                                    _check_hostkey()]
    items.extend(_check_ports(statuses))
    items.extend(_check_service(statuses))
    items.append(_check_audit())
    counts = {key: sum(1 for it in items if it["status"] == key) for key in (OK, WARN, BAD, UNKNOWN)}
    overall = BAD if counts[BAD] else (WARN if counts[WARN] else
                                       (UNKNOWN if counts[UNKNOWN] and not counts[OK] else OK))
    groups: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        groups.setdefault(it["group"], []).append(it)
    return {"items": items, "groups": groups, "counts": counts, "overall": overall,
            "overall_text": _STATUS_TEXT.get(overall, overall),
            "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "steps": [{"key": k, "name": n} for k, n in SELF_CHECK_STEPS]}


# ---------------------------------------------------------------- 自动回退

def auto_rollback(statuses: dict[str, Any] | None = None) -> dict[str, Any]:
    """升级后自检有异常时自动退回最近一份快照，并把服务降级成只读等人确认。

    只回退设置并按队列暂存数据库与 exe；当前进程不替换自身文件，重启时才生效。
    """
    report = self_check(statuses)
    bad = [it["name"] for it in report.get("items") or [] if it["status"] == BAD]
    if not bad:
        return {"ok": True, "rolled_back": False, "snapshot": "", "detail": "自检无异常"}
    rb = rollback("", restore_db=True)
    if not rb.get("ok"):
        _journal("auto_rollback", "自检异常（%s）但自动回退失败：%s"
                 % ("、".join(bad), rb.get("detail") or ""), ok=False)
        return {"ok": False, "rolled_back": False, "snapshot": "",
                "detail": rb.get("detail") or "", "bad": bad}
    _journal("auto_rollback", "自检异常（%s），已自动回退到快照 %s%s"
             % ("、".join(bad), rb.get("snapshot"),
                "，数据库已排入回退队列" if rb.get("db_staged") else ""),
             snapshot=str(rb.get("snapshot") or ""), ok=False)
    try:
        from . import heartbeat
        heartbeat.set_degrade(
            "升级后自检异常（%s），已自动回退到快照 %s；请重启服务完成替换后解除只读"
            % ("、".join(bad), rb.get("snapshot")), actor="system")
    except Exception:  # noqa: BLE001 - 降级写失败不影响回退结论
        log.debug("自动回退后设置只读降级失败", exc_info=True)
    return {"ok": True, "rolled_back": True, "snapshot": rb.get("snapshot"),
            "db_staged": rb.get("db_staged") or "", "note": rb.get("note") or "",
            "bad": bad}


def on_startup(statuses: dict[str, Any] | None = None) -> dict[str, Any]:
    """启动钩子：版本变了就跑一次自检，有异常立刻自动回退。

    版本没变直接返回 ``{"changed": False}``，不重复跑；标记文件写在数据目录
    ``last_version.txt``，删掉它下次启动会重新判断一遍。
    """
    marker = Path(DATA_DIR) / LAST_VERSION_NAME
    try:
        last = marker.read_text(encoding="utf-8").strip()
    except OSError:
        last = ""
    if last == APP_VERSION:
        return {"changed": False, "version": APP_VERSION, "last": last}
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(APP_VERSION, encoding="utf-8")
    except OSError:  # noqa: BLE001 - 标记写不下不该拦住启动
        log.debug("写版本标记失败", exc_info=True)
    report = self_check(statuses)
    result: dict[str, Any] = {"changed": True, "version": APP_VERSION, "last": last,
                              "check": report, "overall": report.get("overall"),
                              "overall_text": report.get("overall_text")}
    if last and (report.get("counts") or {}).get(BAD):
        result["rollback"] = auto_rollback(statuses)
    _journal("startup", "启动于 %s（上次 %s）：%s"
             % (APP_VERSION, last or "无记录", report.get("overall_text")))
    return result

# ---------------------------------------------------------------- 台账

def _journal(action: str, detail: str, snapshot: str = "", ok: bool = True) -> None:
    """升级台账：一行一条 JSON，写失败只记日志（不能让台账拖垮升级动作）。"""
    record = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "action": action,
              "version": APP_VERSION, "snapshot": snapshot, "ok": bool(ok),
              "detail": str(detail)[:500]}
    path = journal_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(path), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        log.exception("写升级台账失败")
    try:
        db.audit("upgrade_" + action, detail=str(detail)[:300], success=bool(ok))
    except Exception:  # noqa: BLE001 - 审计不可用时台账仍要留痕
        log.debug("升级动作写审计失败", exc_info=True)


def journal(limit: int = 50) -> list[dict[str, Any]]:
    """读最近 ``limit`` 条台账（新→旧）。"""
    path = journal_path()
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(str(path), "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except ValueError as exc:
                    log.debug("升级台账有一行不是 JSON，已跳过：%s", exc)
                    continue
                if isinstance(data, dict):
                    rows.append(data)
    except Exception:  # noqa: BLE001
        log.debug("读取升级台账失败", exc_info=True)
        return []
    rows.reverse()
    return rows[:max(1, int(limit))]
