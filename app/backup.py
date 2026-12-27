"""数据备份与恢复（1.9.0）。

备份产物是一个 zip（后缀 `.wftpbackup`），内含：

    manifest.json        版本、时间、各文件 SHA256、账号/组/审计条数
    sftp.db              SQLite 在线备份（backup API，不是直接拷文件，避免写坏）
    host_key             SSH 主机私钥（客户端信任锚，丢了所有客户端都会告警）
    secret.key           审计哈希链与 Web 会话密钥（丢了历史哈希链无法再校验）
    geo_allow.txt        来源白名单（存在时）
    web_cert.pem / web_key.pem / ftp_cert.pem / ftp_key.pem（存在时）

恢复采用「先暂存、下次启动生效」：管理台在上传校验后只落地 pending 标记，
服务重启时由 `apply_pending_restore()` 原子替换，并把旧文件整体移入
`restore_rollback_<时间戳>\`，保证可以回退。
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import (APP_NAME, APP_VERSION, DATA_DIR, DB_PATH, HOST_KEY_PATH,
                     SECRET_KEY_PATH)

log = logging.getLogger("backup")

FORMAT = "weishi-sftp-backup"
FORMAT_VERSION = 1
SUFFIX = ".wftpbackup"
MANIFEST_NAME = "manifest.json"

PENDING_DIR = DATA_DIR / "restore_pending"
PENDING_ZIP = PENDING_DIR / "payload.zip"
PENDING_META = PENDING_DIR / "meta.json"
LAST_BACKUP = DATA_DIR / "last_backup.json"
LAST_RESTORE = DATA_DIR / "last_restore.json"
GEO_ALLOW = DATA_DIR / "geo_allow.txt"

REQUIRED = ("sftp.db", "host_key", "secret.key")
OPTIONAL = ("geo_allow.txt", "web_cert.pem", "web_key.pem",
            "ftp_cert.pem", "ftp_key.pem")


class BackupError(Exception):
    """备份文件格式错误、校验失败或不可恢复。"""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 256), b""):
            h.update(chunk)
    return h.hexdigest()


def _source_path(name: str) -> Path:
    return DATA_DIR / name


def _db_counts() -> dict[str, int]:
    counts = {"groups": 0, "users": 0, "audit": 0}
    if not DB_PATH.exists():
        return counts
    try:
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            for key, sql in (("groups", "SELECT COUNT(*) AS c FROM groups"),
                             ("users", "SELECT COUNT(*) AS c FROM users"),
                             ("audit", "SELECT COUNT(*) AS c FROM audit_logs")):
                counts[key] = int(con.execute(sql).fetchone()["c"])
        finally:
            con.close()
    except sqlite3.Error:
        log.debug("backup.py:87 except sqlite3.Error:", exc_info=True)
    return counts


def _snapshot_db_bytes() -> bytes:
    """用 SQLite 在线备份 API 取一致快照，避免 WAL 下拷出半截文件。"""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
    tmp.close()
    try:
        src = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        dst = sqlite3.connect(tmp.name)
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
            src.close()
        data = Path(tmp.name).read_bytes()
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            log.debug("backup.py:109 except OSError:", exc_info=True)
    return data


def _ensure_credentials() -> None:
    """确保凭证文件存在，避免备份缺少主机密钥/审计链密钥。"""
    from .security import load_or_create_secret
    load_or_create_secret(SECRET_KEY_PATH)
    if HOST_KEY_PATH.exists():
        return
    try:
        import paramiko
        HOST_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
        key = paramiko.RSAKey.generate(2048)
        key.write_private_key_file(str(HOST_KEY_PATH))
        if os.name != "nt":
            os.chmod(HOST_KEY_PATH, 0o600)
        log.warning("已生成缺失的 SSH 主机密钥用于备份：%s", HOST_KEY_PATH)
    except Exception as exc:
        raise BackupError(
            f"SSH 主机密钥不存在且无法生成（{type(exc).__name__}），请先启动一次 SFTP 服务后再备份。")


def create_backup() -> tuple[bytes, dict[str, Any]]:
    """生成备份字节流与 manifest。"""
    if not DB_PATH.exists():
        raise BackupError("数据库不存在，无法备份。")
    _ensure_credentials()
    entries: list[dict[str, Any]] = []
    payloads: dict[str, bytes] = {}

    db_bytes = _snapshot_db_bytes()
    payloads["sftp.db"] = db_bytes
    entries.append({"name": "sftp.db", "size": len(db_bytes),
                    "sha256": _sha256_bytes(db_bytes)})

    for name in ("host_key", "secret.key") + OPTIONAL:
        path = _source_path(name)
        if not path.exists():
            continue
        data = path.read_bytes()
        payloads[name] = data
        entries.append({"name": name, "size": len(data),
                        "sha256": _sha256_bytes(data)})

    created = datetime.now()
    manifest = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "app": APP_NAME,
        "app_version": APP_VERSION,
        "created_at": created.strftime("%Y-%m-%d %H:%M:%S"),
        "data_dir": str(DATA_DIR),
        "counts": _db_counts(),
        "files": entries,
        "note": "包含 SSH 主机私钥与审计链密钥，等同管理员凭证，请按密级保管。",
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        for name, data in payloads.items():
            zf.writestr(name, data)
    blob = buf.getvalue()

    try:
        LAST_BACKUP.write_text(json.dumps(
            {"created_at": manifest["created_at"], "size": len(blob),
             "sha256": _sha256_bytes(blob), "counts": manifest["counts"]},
            ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        log.debug("backup.py:180 except OSError:", exc_info=True)
    return blob, manifest


def backup_filename(when: datetime | None = None) -> str:
    stamp = (when or datetime.now()).strftime("%Y%m%d-%H%M%S")
    return f"WeishiFTP-backup-{stamp}{SUFFIX}"


def inspect_backup(blob: bytes) -> dict[str, Any]:
    """校验备份文件，返回 manifest；任一项不符抛 BackupError。"""
    if not blob:
        raise BackupError("备份文件为空。")
    try:
        zf = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        raise BackupError("不是有效的备份文件（zip 解析失败）。")
    with zf:
        names = set(zf.namelist())
        if MANIFEST_NAME not in names:
            raise BackupError("备份文件缺少 manifest.json，可能不是本产品的备份。")
        try:
            manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise BackupError("manifest.json 内容损坏。")
        if manifest.get("format") != FORMAT:
            raise BackupError("备份格式标识不匹配，无法恢复。")
        if int(manifest.get("format_version") or 0) > FORMAT_VERSION:
            raise BackupError("备份来自更高版本的程序，请先升级再恢复。")
        files = manifest.get("files") or []
        listed = {item.get("name") for item in files}
        for name in REQUIRED:
            if name not in listed:
                raise BackupError(f"备份内容不完整：缺少 {name}。")
        for item in files:
            name = item.get("name") or ""
            if name not in names:
                raise BackupError(f"备份内容缺失：{name}。")
            data = zf.read(name)
            if int(item.get("size") or -1) != len(data):
                raise BackupError(f"{name} 大小与清单不符，文件可能被截断。")
            if item.get("sha256") and item["sha256"] != _sha256_bytes(data):
                raise BackupError(f"{name} 校验失败（SHA256 不匹配），文件已损坏或被篡改。")
    return manifest


def stage_restore(blob: bytes) -> dict[str, Any]:
    """校验并暂存备份，服务下次启动时生效。"""
    manifest = inspect_backup(blob)
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    PENDING_ZIP.write_bytes(blob)
    PENDING_META.write_text(json.dumps(
        {"staged_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
         "manifest": manifest, "size": len(blob),
         "sha256": _sha256_bytes(blob)}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    log.warning("已暂存恢复包：%s（服务重启后生效）", manifest.get("created_at"))
    return manifest


def pending_info() -> dict[str, Any] | None:
    if not PENDING_ZIP.exists():
        return None
    try:
        return json.loads(PENDING_META.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"staged_at": "", "manifest": {}, "size": PENDING_ZIP.stat().st_size}


def cancel_pending_restore() -> None:
    shutil.rmtree(PENDING_DIR, ignore_errors=True)


def last_backup_info() -> dict[str, Any] | None:
    try:
        return json.loads(LAST_BACKUP.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def last_restore_info() -> dict[str, Any] | None:
    try:
        return json.loads(LAST_RESTORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def apply_pending_restore() -> dict[str, Any] | None:
    """在服务启动、数据库初始化之前调用：把暂存的恢复包落盘。"""
    if not PENDING_ZIP.exists():
        return None
    result: dict[str, Any] = {"ok": False, "detail": ""}
    try:
        blob = PENDING_ZIP.read_bytes()
        manifest = inspect_backup(blob)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        rollback = DATA_DIR / f"restore_rollback_{stamp}"
        rollback.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            for item in manifest.get("files", []):
                name = item["name"]
                target = _source_path(name)
                if target.exists():
                    shutil.move(str(target), str(rollback / name))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(name))
        # 旧的 -wal/-shm 属于已替换的库，必须一并清掉，否则恢复库会被旧 WAL 覆盖
        for suffix in ("-wal", "-shm"):
            stale = Path(str(DB_PATH) + suffix)
            if stale.exists():
                try:
                    shutil.move(str(stale), str(rollback / stale.name))
                except OSError:
                    stale.unlink(missing_ok=True)

        result = {
            "ok": True,
            "applied_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "backup_created_at": manifest.get("created_at", ""),
            "backup_version": manifest.get("app_version", ""),
            "from_data_dir": manifest.get("data_dir", ""),
            "rollback_dir": str(rollback),
            "files": [item["name"] for item in manifest.get("files", [])],
            "counts": manifest.get("counts", {}),
        }
        LAST_RESTORE.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                encoding="utf-8")
        log.warning("已从备份恢复数据：%s，回滚目录 %s",
                    manifest.get("created_at"), rollback)
    except Exception as exc:  # 恢复失败必须保留现场，不能半途删包
        result = {"ok": False, "detail": f"{type(exc).__name__}: {exc}",
                  "failed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        log.exception("恢复备份失败")
        try:
            LAST_RESTORE.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
        except OSError:
            log.debug("backup.py:318 except OSError:", exc_info=True)
        PENDING_ZIP.replace(PENDING_ZIP.with_name("payload.failed.zip"))
        return result
    shutil.rmtree(PENDING_DIR, ignore_errors=True)
    return result
