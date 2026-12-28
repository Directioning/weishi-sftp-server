"""数据备份与恢复（1.9.0）。

备份产物是一个 zip（后缀 `.wftpbackup`），内含：

    manifest.json        版本、时间、各文件 SHA256、账号/组/审计条数
    sftp.db              SQLite 在线备份（backup API，不是直接拷文件，避免写坏）
    host_key             SSH 主机私钥（客户端信任锚，丢了所有客户端都会告警）
    secret.key           审计哈希链与 Web 会话密钥（丢了历史哈希链无法再校验；
                         自动备份 -key 包**不含**它，见下）

加密形态（2.1.14）：自动备份是 `-key` 信封包（KEK 来自本机 secret.key、包内不含该密钥），
手工导出是 `-enc` 口令包，明文 `-plain` 仅保留兼容。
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
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .config import (APP_NAME, APP_VERSION, DATA_DIR, DB_PATH, HOST_KEY_PATH,
                     SECRET_KEY_PATH)
from . import backupcrypto as _crypto

log = logging.getLogger("backup")

FORMAT = "weishi-sftp-backup"
# 2.0.4：包里多了 inventory（账号目录清单）、audit_summary 与 SHA256SUMS.txt；
# 旧包（v1）只少这几样，仍然可读可恢复，所以只拒「比本机更高」的版本。
FORMAT_VERSION = 2
SUFFIX = ".wftpbackup"
MANIFEST_NAME = "manifest.json"
SUMS_NAME = "SHA256SUMS.txt"

PENDING_DIR = DATA_DIR / "restore_pending"
PENDING_ZIP = PENDING_DIR / "payload.zip"
PENDING_META = PENDING_DIR / "meta.json"
LAST_BACKUP = DATA_DIR / "last_backup.json"
LAST_RESTORE = DATA_DIR / "last_restore.json"
LAST_DRILL = DATA_DIR / "last_drill.json"
LAST_MIGRATION = DATA_DIR / "last_migration_plan.json"
GEO_ALLOW = DATA_DIR / "geo_allow.txt"

REQUIRED = ("sftp.db", "host_key", "secret.key")
OPTIONAL = ("geo_allow.txt", "web_cert.pem", "web_key.pem",
            "ftp_cert.pem", "ftp_key.pem")
# 2.1.12（审查 P0-1）：包内只允许这份白名单，清单或包内出现别的名字一律拒绝整包。
ALLOWED_NAMES = frozenset(REQUIRED + OPTIONAL + (MANIFEST_NAME, SUMS_NAME))
MAX_ENTRY_MB = 4096          # 单个成员上限（库再大也够；防压缩炸弹）
MAX_TOTAL_MB = 8192          # 解包总量上限
CHUNK = 1024 * 256


class BackupError(Exception):
    """备份文件格式错误、校验失败或不可恢复。"""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _hash_zip_member(zf: zipfile.ZipFile, name: str) -> tuple[int, str]:
    """2.1.12：分块读包内成员算大小与 SHA256，不再整文件读进内存。"""
    h = hashlib.sha256()
    size = 0
    with zf.open(name) as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            size += len(chunk)
            h.update(chunk)
    return size, h.hexdigest()


def _source_path(name: str) -> Path:
    return DATA_DIR / name


def _unsafe_name(name: str) -> bool:
    """2.1.12（审查 P0-1）：只接受「纯文件名」，拒绝路径分隔符、盘符、绝对路径与控制字符。"""
    text = "" if name is None else str(name)
    if not text or text != text.strip():
        return True
    if text in (".", ".."):
        return True
    if "/" in text or "\\" in text:
        return True
    if os.path.isabs(text):
        return True
    if len(text) >= 2 and text[1] == ":":
        return True
    return any(ord(ch) < 32 for ch in text)


def _target_path(name: str) -> Path:
    """把包内名字落到数据目录下，并确认最终路径仍在数据目录内。"""
    if _unsafe_name(name) or name not in ALLOWED_NAMES:
        raise BackupError(f"备份包含不允许的文件名：{name!r}")
    target = _source_path(name)
    try:
        root = DATA_DIR.resolve()
        resolved = target.resolve()
        if os.path.commonpath([str(resolved), str(root)]) != str(root):
            raise BackupError(f"文件 {name!r} 的落盘路径超出数据目录，已拒绝整包。")
    except BackupError:
        raise
    except (OSError, ValueError) as exc:
        raise BackupError(f"文件 {name!r} 路径无法校验：{exc}")
    return target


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


def _inventory() -> dict[str, Any]:
    """账号 / 账号组 / 目录清单，跨机迁移时用来逐项对照能不能落地。"""
    inv: dict[str, Any] = {"groups": [], "users_by_group": {}, "orphan_users": 0}
    if not DB_PATH.exists():
        return inv
    try:
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            for row in con.execute(
                    "SELECT name, root_dir, quota_mb, permissions FROM groups ORDER BY name"):
                inv["groups"].append({"name": row["name"], "root_dir": row["root_dir"],
                                      "quota_mb": int(row["quota_mb"] or 0),
                                      "permissions": int(row["permissions"] or 0)})
            for row in con.execute(
                    "SELECT g.name AS gname, COUNT(u.id) AS c FROM groups g "
                    "LEFT JOIN users u ON u.group_id = g.id GROUP BY g.id"):
                inv["users_by_group"][row["gname"]] = int(row["c"] or 0)
            inv["orphan_users"] = int(con.execute(
                "SELECT COUNT(*) AS c FROM users WHERE group_id IS NULL").fetchone()["c"])
        finally:
            con.close()
    except sqlite3.Error:
        log.debug("backup.py inventory except sqlite3.Error:", exc_info=True)
    return inv


def _audit_summary(days: int = 30) -> dict[str, Any]:
    """最近 N 天的审计摘要：总量、失败量、事件构成前 10，进包方便对方一眼看清底数。"""
    out: dict[str, Any] = {"days": days, "total": 0, "failed": 0, "by_event": []}
    if not DB_PATH.exists():
        return out
    try:
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
            row = con.execute(
                "SELECT COUNT(*) AS c, SUM(CASE WHEN success = 0 THEN 1 ELSE 0 END) AS f "
                "FROM audit_logs WHERE ts >= ?", (since,)).fetchone()
            out["total"] = int(row["c"] or 0)
            out["failed"] = int(row["f"] or 0)
            for r in con.execute(
                    "SELECT event, COUNT(*) AS c FROM audit_logs WHERE ts >= ? "
                    "GROUP BY event ORDER BY c DESC LIMIT 10", (since,)):
                out["by_event"].append({"event": r["event"], "count": int(r["c"] or 0)})
        finally:
            con.close()
    except sqlite3.Error:
        log.debug("backup.py audit summary except sqlite3.Error:", exc_info=True)
    return out


def _sums_text(entries: list[dict[str, Any]]) -> str:
    return "".join(f"{item['sha256']}  {item['name']}\n" for item in entries)


def _secret_material() -> bytes:
    """本机 `secret.key` 的内容，用作密钥模式封包/解包的 KEK 材料（2.1.14）。

    **不要**把它的内容写进日志、审计或错误信息——它等同于解密自动备份的钥匙。
    """
    try:
        data = SECRET_KEY_PATH.read_bytes()
    except OSError:
        raise BackupError(
            "本机缺少 secret.key，无法用本机密钥解包自动备份；"
            "请用此前在原机「导出加密包」得到、并记下口令的那份备份恢复。")
    if not data:
        raise BackupError("本机的 secret.key 是空文件，无法用密钥模式处理备份包。")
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


def create_backup(passphrase: str | None = None,
                  envelope: bool = False) -> tuple[bytes, dict[str, Any]]:
    """生成备份字节流与 manifest。

    三种形态（2.1.14）：
    - `envelope=True`：**自动备份用**。DEK 加密整包、KEK 由本机 `secret.key` 派生，
      包内**不含** `secret.key`（它就是钥匙），保留 `host_key`（被 DEK 保护，
      恢复后主机指纹不变）。文件名带 `-key`。
    - `passphrase` 非空：手工导出用，口令派生 KEK，异地可恢复，文件名带 `-enc`。
    - 都不传：明文 zip，文件名带 `-plain`（仅保留给老流程与兼容，管理台挂红条）。
    """
    if not DB_PATH.exists():
        raise BackupError("数据库不存在，无法备份。")
    _ensure_credentials()
    entries: list[dict[str, Any]] = []
    payloads: dict[str, bytes] = {}

    db_bytes = _snapshot_db_bytes()
    payloads["sftp.db"] = db_bytes
    entries.append({"name": "sftp.db", "size": len(db_bytes),
                    "sha256": _sha256_bytes(db_bytes)})

    skip = ("secret.key",) if envelope else ()
    for name in ("host_key", "secret.key") + OPTIONAL:
        if name in skip:
            continue
        path = _source_path(name)
        if not path.exists():
            continue
        data = path.read_bytes()
        payloads[name] = data
        entries.append({"name": name, "size": len(data),
                        "sha256": _sha256_bytes(data)})

    created = datetime.now()
    mode = "key" if envelope else ("passphrase" if passphrase else "none")
    manifest = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "app": APP_NAME,
        "app_version": APP_VERSION,
        "created_at": created.strftime("%Y-%m-%d %H:%M:%S"),
        "data_dir": str(DATA_DIR),
        "counts": _db_counts(),
        "files": entries,
        "encryption": {"mode": mode,
                       "host_key_included": "host_key" in payloads,
                       "secret_key_included": "secret.key" in payloads},
        # 2.0.4：清单与摘要进包，换机时不用先装回旧机就知道要准备哪些目录
        "inventory": _inventory(),
        "audit_summary": _audit_summary(),
        "note": ("包含 SSH 主机私钥，等同管理员凭证，请按密级保管。"
                 if mode == "none" else
                 "整包已加密；自动备份（-key）只能用本机 secret.key 解开，"
                 "异地恢复请先在原机导出带口令的 -enc 包。"),
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        for name, data in payloads.items():
            zf.writestr(name, data)
        # 与 Release 的 SHA256SUMS 同格式，拿到包先核对再恢复
        zf.writestr(SUMS_NAME, _sums_text(entries))
    blob = buf.getvalue()

    if envelope:
        try:
            blob = _crypto.encrypt_blob_with_key(blob, _secret_material(),
                                                app_version=APP_VERSION,
                                                created_at=manifest["created_at"])
        except _crypto.BackupCryptoError as exc:
            raise BackupError(f"自动备份加密失败：{exc}")
        manifest["encrypted"] = True
    elif passphrase:
        try:
            blob = _crypto.encrypt_blob(blob, str(passphrase), app_version=APP_VERSION,
                                        created_at=manifest["created_at"])
        except _crypto.BackupCryptoError as exc:
            raise BackupError(f"备份加密失败：{exc}")
        manifest["encrypted"] = True

    try:
        LAST_BACKUP.write_text(json.dumps(
            {"created_at": manifest["created_at"], "size": len(blob),
             "sha256": _sha256_bytes(blob), "counts": manifest["counts"]},
            ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        log.debug("backup.py:180 except OSError:", exc_info=True)
    return blob, manifest


def backup_filename(when: datetime | None = None, encrypted: bool = False,
                    mode: str = "") -> str:
    """备份文件名。

    `-enc` 口令保护；`-key` 本机密钥（自动备份，2.1.14 起）；`-plain` 明文
    （内含 host_key，等同管理员凭证）。三档必须在文件名上能看出来，
    避免拿到包的人误判成「随便能开」或「必须找口令」。
    """
    stamp = (when or datetime.now()).strftime("%Y%m%d-%H%M%S")
    if mode == "key":
        mark = "-key"
    elif encrypted or mode == "passphrase":
        mark = "-enc"
    else:
        mark = "-plain"
    return f"WeishiFTP-backup-{stamp}{mark}{SUFFIX}"


def is_encrypted(blob: bytes) -> bool:
    """这个包是不是加密封装容器。"""
    return _crypto.is_encrypted(blob)


def encryption_mode(blob: bytes) -> str:
    """`key` / `passphrase` / `""`（明文包）。"""
    return _crypto.mode_of(blob)


def _plain_blob(blob: bytes, passphrase: str | None = None) -> bytes:
    """加密包先解开；明文包原样返回。口令错统一转成 BackupError。

    2.1.14：`-key` 包（自动备份）用本机 `secret.key` 自动解，不需要口令；
    本机密钥对不上（包来自别的机器、或 secret.key 被换过/删掉）时给出
    明确的分支提示，不允许悄悄降级。
    """
    if not _crypto.is_encrypted(blob):
        return blob
    mode = _crypto.mode_of(blob)
    if mode == _crypto.MODE_KEY:
        try:
            return _crypto.decrypt_blob_with_key(blob, _secret_material())
        except _crypto.BackupCryptoError as exc:
            raise BackupError(
                f"{exc} 如果这份自动备份来自另一台机器（或本机 secret.key 被替换过），"
                "只能用在原机导出的口令包（-enc）恢复，本机会拒绝解开。")
        except BackupError as exc:
            raise BackupError(
                f"{exc}（自动备份 -key 包的解包钥匙是本机 secret.key，"
                "不在包内，这是设计如此。）")
    if not passphrase:
        raise BackupError("这是口令保护的备份包，请填写导出时设置的口令。")
    try:
        return _crypto.decrypt_blob(blob, str(passphrase))
    except _crypto.BackupCryptoError as exc:
        raise BackupError(str(exc))


def inspect_backup(blob: bytes, passphrase: str | None = None) -> dict[str, Any]:
    """校验备份文件，返回 manifest；任一项不符抛 BackupError。"""
    blob = _plain_blob(blob, passphrase)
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
        # 2.1.14：自动备份（-key）按设计不含 secret.key，只要求数据库与主机密钥
        enc = manifest.get("encryption") or {}
        required = [n for n in REQUIRED
                    if not (n == "secret.key" and enc.get("secret_key_included") is False)]
        for name in required:
            if name not in listed:
                raise BackupError(f"备份内容不完整：缺少 {name}。")
        # 2.1.12（审查 P0-1）：清单里的名字与包内的名字都必须落在白名单内
        for name in names:
            if name not in ALLOWED_NAMES:
                raise BackupError(f"备份包含清单外文件 {name!r}，已拒绝整包。")
        # 2.1.14：自动备份声明「不含 secret.key」，包内却出现 → 视为篡改
        if enc.get("secret_key_included") is False and "secret.key" in names:
            raise BackupError("清单声明不含 secret.key，包内却出现了该文件，已拒绝整包。")
        total = 0
        for item in files:
            name = item.get("name") or ""
            _target_path(name)
            if name not in names:
                raise BackupError(f"备份内容缺失：{name}。")
            info = zf.getinfo(name)
            if info.file_size > MAX_ENTRY_MB * 1024 * 1024:
                raise BackupError(f"{name} 超过单文件上限 {MAX_ENTRY_MB} MB，已拒绝整包。")
            total += info.file_size
            if total > MAX_TOTAL_MB * 1024 * 1024:
                raise BackupError(f"解包总量超过 {MAX_TOTAL_MB} MB 上限，已拒绝整包。")
            size, digest = _hash_zip_member(zf, name)
            if int(item.get("size") or -1) != size:
                raise BackupError(f"{name} 大小与清单不符，文件可能被截断。")
            if item.get("sha256") and item["sha256"] != digest:
                raise BackupError(f"{name} 校验失败（SHA256 不匹配），文件已损坏或被篡改。")
        if SUMS_NAME in names:
            try:
                sums = zf.read(SUMS_NAME).decode("utf-8")
            except UnicodeDecodeError:
                raise BackupError(f"{SUMS_NAME} 编码损坏。")
            listed_sums = {}
            for line in sums.splitlines():
                parts = line.split()
                if len(parts) == 2:
                    listed_sums[parts[1]] = parts[0]
            for item in files:
                name = item.get("name") or ""
                if name in listed_sums and listed_sums[name] != item.get("sha256"):
                    raise BackupError(f"{name} 在 {SUMS_NAME} 与清单中的哈希不一致。")
    return manifest


def stage_restore(blob: bytes, passphrase: str | None = None) -> dict[str, Any]:
    """校验并暂存备份，服务下次启动时生效。

    加密包在这里解成明文再暂存：暂存目录本身就在数据目录里（旁边就是 secret.key），
    没有额外暴露面；口令本身不落盘，重启生效时不需要再输入。
    """
    manifest = inspect_backup(blob, passphrase)
    plain = _plain_blob(blob, passphrase)
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    PENDING_ZIP.write_bytes(plain)
    PENDING_META.write_text(json.dumps(
        {"staged_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
         "manifest": manifest, "size": len(plain),
         "encrypted_input": _crypto.is_encrypted(blob),
         "sha256": _sha256_bytes(plain)}, ensure_ascii=False, indent=2),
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


def last_drill_info() -> dict[str, Any] | None:
    try:
        return json.loads(LAST_DRILL.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def last_migration_info() -> dict[str, Any] | None:
    try:
        return json.loads(LAST_MIGRATION.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _free_mb(path: Path) -> int | None:
    try:
        return int(shutil.disk_usage(str(path)).free / (1024 * 1024))
    except OSError:
        return None


def plan_migration(blob: bytes, passphrase: str | None = None) -> dict[str, Any]:
    """跨机迁移前检查：这台机器能不能把备份里的账号 / 目录 / 配额原样落地。

    只做只读判断，不改任何文件。结论分三级：
      ok    — 可以直接迁
      warn  — 能迁，但有一项需要人工决定（例如目录不存在、配额比盘余量大）
      block — 迁不了（包坏了、结构版本比本机高）
    """
    checks: list[dict[str, Any]] = []

    def add(item: str, status: str, detail: str) -> None:
        checks.append({"item": item, "status": status, "detail": detail})

    try:
        manifest = inspect_backup(blob, passphrase)
    except BackupError as exc:
        add("备份包校验", "block", str(exc))
        result = {"ok": False, "checks": checks, "conflicts": [str(exc)],
                  "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        _write_json(LAST_MIGRATION, result)
        return result

    add("备份包校验", "ok", f"{len(blob)} 字节，生成于 {manifest.get('created_at', '—')}")

    backup_ver = str(manifest.get("app_version") or "")
    if backup_ver and backup_ver != APP_VERSION:
        add("程序版本", "warn",
            f"备份来自 {backup_ver}，本机是 {APP_VERSION}；恢复后按本机版本结构升级")
    else:
        add("程序版本", "ok", f"{APP_VERSION}（与本机一致）")

    inv = manifest.get("inventory") or {}
    groups = inv.get("groups") or []
    if "inventory" not in manifest:
        add("账号组与目录清单", "warn",
            "备份里没有目录清单（2.0.4 之前打的旧包），只能按数据库里的路径人工核对")
    elif not groups:
        add("账号组与目录清单", "ok", "备份里没有账号组（空服务器），无需准备目录")
    else:
        add("账号组与目录清单", "ok", f"{len(groups)} 个账号组、{len(inv.get('users_by_group') or {})} 个分组统计")

    conflicts: list[str] = []
    missing_dirs: list[str] = []
    for g in groups:
        root = Path(str(g.get("root_dir") or ""))
        if not root.exists():
            missing_dirs.append(g["name"])
            conflicts.append(f"账号组「{g['name']}」的目录 {root} 在本机不存在")
            continue
        quota = int(g.get("quota_mb") or 0)
        free = _free_mb(root)
        if quota and free is not None and quota > free:
            conflicts.append(f"账号组「{g['name']}」配额 {quota} MB，目录所在盘仅剩 {free} MB")
    if missing_dirs:
        add("账号目录落地", "warn",
            f"{len(missing_dirs)} 个组的目录不存在：{'、'.join(missing_dirs[:5])}"
            + (" 等" if len(missing_dirs) > 5 else "")
            + "；先建目录或迁移后改路径")
    elif groups:
        add("账号目录落地", "ok", "全部组目录在本机存在")

    if inv.get("users_by_group"):
        add("账号归属", "ok",
            f"{sum(inv['users_by_group'].values())} 个账号分布在 {len(inv['users_by_group'])} 个组"
            + (f"，另有 {inv['orphan_users']} 个未分组账号" if inv.get("orphan_users") else ""))
    else:
        add("账号归属", "ok", f"按数据库统计 {manifest.get('counts', {}).get('users', 0)} 个账号")

    audit = manifest.get("audit_summary") or {}
    if audit:
        add("审计底数", "ok",
            f"最近 {audit.get('days', 30)} 天 {audit.get('total', 0)} 条"
            f"（失败 {audit.get('failed', 0)} 条）")
    files = {item.get("name") for item in manifest.get("files") or []}
    for name, label in (("host_key", "SSH 主机密钥"), ("secret.key", "审计链密钥")):
        add(label, "ok" if name in files else "warn",
            "在包内" if name in files else "缺失；恢复后客户端信任锚与会话会变")

    ok = not any(c["status"] == "block" for c in checks)
    result = {
        "ok": ok,
        "target_data_dir": str(DATA_DIR),
        "backup_created_at": manifest.get("created_at", ""),
        "backup_version": backup_ver,
        "counts": manifest.get("counts", {}),
        "checks": checks,
        "conflicts": conflicts,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    _write_json(LAST_MIGRATION, result)
    return result


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        log.debug("backup.py 写 %s 失败", path, exc_info=True)


DRILL_TABLES = ("groups", "users", "audit_logs", "db_migrations")


def drill_restore(blob: bytes, passphrase: str | None = None) -> dict[str, Any]:
    """恢复演练：把包解到临时目录里真恢复一遍并验证，生产数据完全不动。"""
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    checks: list[dict[str, Any]] = []

    def add(item: str, ok: bool, detail: str) -> None:
        checks.append({"item": item, "ok": bool(ok), "detail": detail})

    try:
        manifest = inspect_backup(blob, passphrase)
        plain = _plain_blob(blob, passphrase)
    except BackupError as exc:
        add("备份包校验", False, str(exc))
        result = {"ok": False, "checks": checks, "drilled_at": stamp, "workdir": ""}
        _write_json(LAST_DRILL, result)
        return result
    add("备份包校验", True, f"{len(plain)} 字节，逐文件 SHA256 通过")

    workdir = Path(tempfile.mkdtemp(prefix="wftp-drill-"))
    kept = True
    try:
        with zipfile.ZipFile(io.BytesIO(plain)) as zf:
            # 2.1.12（审查 P0-1）：不再 extractall，逐成员按白名单落盘（杜绝 ../ 与绝对路径）
            for item in manifest.get("files", []):
                name = item["name"]
                if _unsafe_name(name):
                    raise BackupError(f"演练遇到非法文件名 {name!r}")
                dest = workdir / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(name) as src, dest.open("wb") as out:
                    for chunk in iter(lambda: src.read(CHUNK), b""):
                        out.write(chunk)
        add("解包到临时目录", True, str(workdir))

        db_file = workdir / "sftp.db"
        add("数据库文件落地", db_file.exists(),
            f"{db_file.stat().st_size} 字节" if db_file.exists() else "缺失")

        if db_file.exists():
            con = sqlite3.connect(str(db_file))
            try:
                con.row_factory = sqlite3.Row
                names = {r["name"] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'")}
                missing = [t for t in DRILL_TABLES if t not in names]
                add("核心表齐全", not missing,
                    "groups / users / audit_logs / db_migrations 都在" if not missing
                    else "缺表：" + "、".join(missing))
                ver = int(con.execute("PRAGMA user_version").fetchone()[0])
                from .dbmigrate import SCHEMA_VERSION
                add("结构版本可读", 0 < ver <= SCHEMA_VERSION,
                    f"备份结构 v{ver}，本机支持到 v{SCHEMA_VERSION}")
                for table in ("groups", "users", "audit_logs"):
                    if table not in names:
                        continue
                    count = int(con.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"])
                    expect = (manifest.get("counts") or {}).get(
                        "audit" if table == "audit_logs" else table)
                    same = expect is None or int(expect) == count
                    add(f"{table} 条数", same, f"备份 {count} 条，清单 {expect}")
            finally:
                con.close()

        host_key = workdir / "host_key"
        if host_key.exists():
            try:
                import paramiko
                paramiko.RSAKey.from_private_key_file(str(host_key))
                add("主机密钥可加载", True, "RSA 私钥解析通过")
            except Exception as exc:  # noqa: BLE001
                add("主机密钥可加载", False, f"{type(exc).__name__}")
        else:
            add("主机密钥可加载", False, "包内没有 host_key")

        secret = workdir / "secret.key"
        if secret.exists():
            add("审计链密钥存在", True,
                f"{secret.stat().st_size} 字节（包内自带）")
        elif (manifest.get("encryption") or {}).get("secret_key_included") is False:
            # 2.1.14：自动备份按设计不含 secret.key，恢复后沿用本机那份
            add("审计链密钥存在", True,
                "包内不含 secret.key（本机密钥加密，属设计），恢复后沿用本机密钥")
        else:
            add("审计链密钥存在", False, "缺失")

        # 演练结论写回生产数据目录的 last_drill.json，包里不带这些运行时文件
        add("生产数据未被改动", True, f"演练目录独立：{workdir}")
    except Exception as exc:  # noqa: BLE001
        add("演练执行", False, f"{type(exc).__name__}: {exc}")
    finally:
        ok = all(c["ok"] for c in checks)
        if ok:
            shutil.rmtree(workdir, ignore_errors=True)
            kept = False
        result = {
            "ok": ok,
            "drilled_at": stamp,
            "backup_created_at": manifest.get("created_at", ""),
            "backup_version": manifest.get("app_version", ""),
            "workdir": str(workdir),
            "kept": kept,
            "checks": checks,
        }
        if kept:
            result["note"] = "演练有失败项，临时目录已保留供排查，可手工删除。"
        _write_json(LAST_DRILL, result)
        log.info("恢复演练完成：ok=%s，目录 %s", ok, workdir)
    return result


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
                # 2.1.12（审查 P0-1）：名字与落盘路径都必须是白名单内的纯文件名
                target = _target_path(name)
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
