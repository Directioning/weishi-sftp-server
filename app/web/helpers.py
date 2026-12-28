# -*- coding: utf-8 -*-
"""管理台共用辅助函数（1.9.18 从 app/web.py 拆出，审查意见 #58）。

这些函数依赖 create_app 里的运行期对象（db / cfg / …），由 `bind(ctx)` 注入到
模块命名空间，因此函数体与拆分前逐字一致。
"""
from __future__ import annotations
import logging
import csv
import io
import json
import math
import os
import re
import sqlite3
import tempfile
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from flask import (Response, abort, current_app, flash, g, jsonify, redirect,
                   render_template, request, send_file, send_from_directory, session,
                   url_for)

from .. import (accounts, alerts, autobackup, backup, config as _config, database, diagnostics,
                diskguard, exts, firewall, geo, health, limits, migrate, monitor, mounts,
                pending, policy, protection, security, settings_meta, storage, transfers)

log = logging.getLogger("helpers")

# 这些模块里的公共名字（配置常量、权限判定、容量工具…）在拆分前是 web.py 的导入，
# 辅助函数直接按名字引用，这里同样摊平到本模块命名空间。
# 注意：不能覆盖模块名本身（例如 app.storage 里也有一个叫 pending 的函数），
# 因此跳过与本层导入同名的键。
_MODULE_NAMES = {
    'accounts', 'alerts', 'autobackup', 'backup', 'config', 'database', 'diagnostics',
    'diskguard', 'exts', 'firewall', 'geo', 'health', 'limits', 'migrate', 'monitor',
    'mounts', 'pending', 'policy', 'protection', 'security', 'settings_meta', 'storage',
    'transfers',
}
for _mod in (_config, security, monitor, transfers, storage, database, policy, autobackup):
    globals().update({k: v for k, v in vars(_mod).items()
                      if not k.startswith('__') and k not in _MODULE_NAMES})
del _mod


def bind(ctx):
    """注入运行期对象（db / cfg / sftp_app / guard / runtime …）。"""
    globals().update(ctx)


def kick_user_everywhere(username: str) -> int:
    """2.1.12（审查 P0-5）：SFTP 与 FTP 两侧一起踢，返回断开总数。

    之前删号 / 停用 / 改密只踢 SFTP，FTP 会话照旧能传；这里统一入口，
    路由与生命周期自动停用都调它，保证「停用 = 立刻断开」。
    """
    total = 0
    for name in ("sftp_app", "ftp_app"):
        app_obj = globals().get(name)
        if app_obj is None:
            continue
        try:
            total += int(app_obj.kick_user(username) or 0)
        except Exception:
            log.exception("%s 侧断开账号 %s 会话失败", name, username)
    return total


def _protocol_names(allow_sftp: int | None, allow_ftp: int | None) -> list[str]:
    """账号接入协议显示名；老数据缺列时按“仅 SFTP”处理。"""
    names: list[str] = []
    if int(allow_sftp if allow_sftp is not None else 1):
        names.append("SFTP")
    if int(allow_ftp or 0):
        names.append("FTP")
    return names


def _parse_protocols(text: str) -> tuple[int, int] | None:
    """导入用：把 sftp / ftp / both / SFTP+FTP 解析成 (allow_sftp, allow_ftp)。"""
    raw = re.sub(r"[\s,，/、+|]+", " ", str(text or "")).strip().lower()
    if not raw:
        return None
    if raw in {"both", "all", "两者", "全部", "sftp ftp", "ftp sftp", "sfpt+ftp"}:
        return 1, 1
    allow_sftp = 1 if "sftp" in raw else 0
    allow_ftp = 1 if ("ftp" in raw.replace("sftp", "")) else 0
    if not allow_sftp and not allow_ftp:
        return None
    return allow_sftp, allow_ftp


def admin_password_error(password: str, username: str) -> str | None:
    """管理员密码使用比 SFTP 账号更严格的最小长度，并拒绝常见口令。"""
    min_len = max(ADMIN_PASSWORD_MIN_LEN, db.get_int_setting("min_password_len", 8))
    error = check_password_policy(password, min_len)
    if error:
        return error
    lowered = password.lower()
    if username and username.lower() in lowered:
        return "新密码不能包含管理员账号名"
    if lowered in COMMON_PASSWORDS:
        return "该密码过于常见，请更换更独立的管理员密码"
    return None


EVENT_LABELS = {
    "login": "登录成功", "login_denied": "登录失败", "upload": "上传", "download": "下载",
    "login_denied_summary": "重复拒绝汇总",
    "connect": "连接建立", "connect_summary": "连接汇总",
    "geo_block": "地域拒绝", "geo_block_summary": "地域拒绝汇总",
    "delete": "删除文件", "rmdir": "删除目录", "mkdir": "新建目录", "rename": "重命名",
    "deny": "权限拒绝", "ip_ban": "IP 封禁", "account_lock": "账号锁定",
    "permanent_ban": "永久封禁", "permanent_release": "永久解封",
    "firewall_check": "防火墙校验", "session_kick": "强制下线",
    "virus": "病毒隔离", "virus_scan": "上传扫描", "virus_scan_error": "扫描异常",
    "recycle": "移入回收站", "recycle_restore": "回收站恢复",
    "version_backup_fail": "旧版本备份失败",
    "security_release": "解除封禁", "timeout": "空闲断开", "server_start": "服务启动",
    "server_stop": "服务停止", "admin_login": "管理台登录", "admin_logout": "管理台退出",
    "admin_password": "管理员改密", "admin_identity": "管理员改名",
    "totp_enable": "启用双因素", "totp_disable": "关闭双因素", "settings_update": "修改设置",
    "user_create": "新建账号", "user_update": "更新账号", "user_delete": "删除账号",
    "group_create": "新建账号组", "import": "批量导入", "export": "导出账号",
    "log_archive": "日志归档",
}


def event_label(event: str) -> str:
    return EVENT_LABELS.get(event, event or "—")


def _human_size(size: int) -> str:
    value = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def csv_safe(value: Any) -> Any:
    """阻止 Excel/CSV 公式注入：危险前缀统一加单引号。"""
    if value is None:
        return ""
    text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def parse_public_keys(text: str) -> list[dict[str, str]]:
    """解析 authorized_keys 文本，只接受 RSA/Ed25519/ECDSA 公钥。"""
    import base64
    import paramiko
    allowed = {
        "ssh-rsa": paramiko.RSAKey,
        "ssh-ed25519": paramiko.Ed25519Key,
        "ecdsa-sha2-nistp256": paramiko.ECDSAKey,
        "ecdsa-sha2-nistp384": paramiko.ECDSAKey,
        "ecdsa-sha2-nistp521": paramiko.ECDSAKey,
    }
    keys: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2 or parts[0] not in allowed:
            raise ValueError(f"不支持的密钥行：{line[:40]}")
        try:
            blob = base64.b64decode(parts[1], validate=True)
            key = allowed[parts[0]](data=blob)
        except Exception:
            raise ValueError(f"公钥内容无效：{line[:40]}")
        if key.get_base64() != parts[1]:
            raise ValueError(f"公钥编码不一致：{line[:40]}")
        if key.get_base64() in seen:
            continue
        seen.add(key.get_base64())
        keys.append({"key_type": parts[0], "key_data": key.get_base64(),
                     "comment": " ".join(parts[2:])[:100]})
    return keys


def ip_allowed_by_settings(ip: str) -> bool:
    """管理台来源白名单；空配置表示不限制。"""
    raw = (db.get_setting("web_allowed_ips", "") or "").strip()
    if not raw:
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for token in re.split(r"[,;\s]+", raw):
        token = token.strip()
        if not token:
            continue
        try:
            if addr in ipaddress.ip_network(token, strict=False):
                return True
        except ValueError:
            log.debug("helpers.py:185 except ValueError:", exc_info=True)
            continue
    return False


class _HashingWriter:
    """1.9.5 归档用：写文件的同时累计 sha256 与字节数，完成后即可给出校验值。"""

    def __init__(self, fh):
        self._fh = fh
        self.sha256 = hashlib.sha256()
        self.bytes = 0

    def write(self, data: bytes) -> int:
        self.sha256.update(data)
        self.bytes += len(data)
        return self._fh.write(data)

    def close(self) -> None:
        try:
            self._fh.close()
        except OSError:
            log.debug("helpers.py:206 except OSError:", exc_info=True)

    def hexdigest(self) -> str:
        return self.sha256.hexdigest()


def attachment_header(filename: str, ascii_fallback: str) -> dict[str, str]:
    """HTTP 头只允许 latin-1，中文文件名用 RFC 5987 编码。"""
    return {"Content-Disposition":
            f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quote(filename)}"}


def format_remaining(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}小时{minutes:02d}分{secs:02d}秒"
    if minutes:
        return f"{minutes}分{secs:02d}秒"
    return f"{secs}秒"


def format_timestamp(value: float) -> str:
    if not value:
        return "—"
    return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M:%S")


def decorate_bans(entries: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """给封禁明细补上页面展示用的时间文本，不改动 guard 内部状态。"""
    for group in ("ips", "accounts"):
        for item in entries.get(group, []):
            if item.get("permanent"):
                item["remaining_text"] = "永久"
                item["until_text"] = "—"
            else:
                item["remaining_text"] = format_remaining(item.get("remaining", 0))
                item["until_text"] = format_timestamp(item.get("until", 0))
            item["banned_at_text"] = format_timestamp(item.get("banned_at", 0))
    return entries


# ---------------------------------------------------------------- 辅助函数

def _client_ip() -> str:
    return request.remote_addr or ""


def _speed_label(user: dict) -> str:
    """1.9.7：账号列表用的限速文字，如「上 512 / 下 —」表示只限上传。"""
    up = int(user.get("upload_kbps") or 0)
    down = int(user.get("download_kbps") or 0)
    if not up and not down:
        return "不限速"
    return "上 %s / 下 %s" % ("%d KB/s" % up if up else "—",
                            "%d KB/s" % down if down else "—")


def _form_int(name: str, default: int = 0, source=None) -> int:
    src = source if source is not None else request.form
    try:
        return int(str(src.get(name, default)).strip())
    except (TypeError, ValueError):
        return default


def _form_perms() -> int:
    if request.form.get("full"):
        return 7
    bits = 0
    if request.form.get("read"):
        bits |= 1
    if request.form.get("write"):
        bits |= 2
    if request.form.get("delete"):
        bits |= 4
    return bits


GIB = 1024 ** 3
LOW_SPACE_BYTES = 10 * GIB


def _format_gib(value: int) -> str:
    gib = value / GIB
    if gib >= 100:
        return f"{gib:.0f} GB"
    if gib >= 10:
        return f"{gib:.1f} GB"
    return f"{gib:.2f} GB"


def _is_low_space(free_bytes: int) -> bool:
    """剩余空间小于 10 GiB 视为不足；等于 10 GiB 仍为绿色。"""
    return int(free_bytes) < LOW_SPACE_BYTES


def _volume_info(path: str) -> dict[str, Any] | None:
    """返回路径所在磁盘的容量信息；网络盘或权限不足时安静降级。"""
    try:
        absolute = os.path.abspath(path)
        drive = os.path.splitdrive(absolute)[0]
        if not drive:
            return None
        root = drive if drive.endswith(("\\", "/")) else drive + "\\"
        usage = shutil.disk_usage(root)
    except (OSError, ValueError):
        return None
    total = int(usage.total)
    free = int(usage.free)
    used = max(0, total - free)
    return {
        "drive": root,
        "total": total,
        "used": used,
        "free": free,
        "free_gib": round(free / GIB, 1),
        "total_gib": round(total / GIB, 1),
        "free_text": _format_gib(free),
        "total_text": _format_gib(total),
        "used_percent": round((used / total) * 100, 1) if total else 0,
        "free_percent": round((free / total) * 100, 1) if total else 0,
        "low": _is_low_space(free),
    }


def _list_drives() -> list[dict[str, Any]]:
    drives = []
    for letter in string.ascii_uppercase:
        path = f"{letter}:\\"
        if os.path.isdir(path):
            drives.append({"name": path, "path": path, "volume": _volume_info(path)})
    return drives


def _parent_dir(path: str) -> str | None:
    parent = os.path.dirname(os.path.normpath(path))
    if not parent or os.path.normcase(parent) == os.path.normcase(os.path.normpath(path)):
        return None
    return parent


def _list_dirs(path: str) -> list[dict[str, str]]:
    out = []
    try:
        with os.scandir(path) as it:
            for entry in it:
                try:
                    if entry.is_dir() and not entry.name.startswith("$"):
                        out.append({"name": entry.name, "path": os.path.join(path, entry.name)})
                except OSError:
                    log.debug("helpers.py:358 except OSError:", exc_info=True)
                    continue
    except OSError:
        return []
    out.sort(key=lambda x: x["name"].lower())
    return out


def _create_folder(parent: str, name: str) -> tuple[str | None, str, bool]:
    """在 parent 下新建文件夹。返回 (目标路径, 错误, 是否已存在同名目录)。"""
    if not parent or not os.path.isabs(parent) or not os.path.isdir(parent):
        return None, "请先进入一个有效的目录，再新建文件夹。", False
    if not name or name in {".", ".."} or len(name) > 80:
        return None, "文件夹名称不能为空，且长度不能超过 80 个字符。", False
    if any(ch in name for ch in '\\/:*?"<>|') or any(ord(ch) < 32 for ch in name):
        return None, "文件夹名称不能包含 \\ / : * ? \" < > | 等字符。", False
    if name.endswith((".", " ")):
        return None, "文件夹名称不能以点或空格结尾。", False
    target = os.path.join(parent, name)
    if os.path.isdir(target):
        return target, "同名文件夹已存在。", True
    if os.path.exists(target):
        return None, "同名文件已存在，请换一个名称。", False
    try:
        os.mkdir(target)
    except OSError as exc:
        return None, f"创建文件夹失败：{exc}", False
    return target, "", False


def _root_warnings() -> list[str]:
    warnings = []
    for group in db.list_groups():
        root = group["root_dir"]
        if not os.path.isdir(root):
            warnings.append(f"账号组「{group['name']}」的目录不存在：{root}")
    return warnings


COLUMN_ALIASES = {
    "username": {"用户名", "账号", "帐号", "username", "user"},
    "password": {"密码", "口令", "password", "pass"},
    "group": {"账号组", "组", "组名", "用户组", "group", "groupname"},
    "permissions": {"权限", "permissions", "perm", "permission"},
    "enabled": {"启用", "状态", "enabled", "enable"},
    "ip_allowlist": {"ip白名单", "白名单", "允许ip", "ip_allowlist", "ipwhitelist"},
    "max_sessions": {"最大并发", "并发", "max_sessions", "maxsessions"},
    "deny_delete": {"禁止删除", "禁删", "deny_delete"},
    "deny_rename": {"禁止重命名", "禁改名", "deny_rename"},
    "deny_overwrite": {"禁止覆盖", "禁覆盖", "deny_overwrite"},
    "protocols": {"协议", "接入协议", "protocols", "protocol"},
    "note": {"备注", "说明", "note", "remark"},
}


def _read_table(file) -> list[dict[str, str]]:
    filename = (file.filename or "").lower()
    if filename.endswith(".csv") or filename.endswith(".txt"):
        raw = file.read()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("gbk", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        return [dict(row) for row in reader]
    if filename.endswith(".xlsx") or filename.endswith(".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(file, read_only=True, data_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            return []
        header = [str(cell or "").strip() for cell in rows[0]]
        result = []
        for row in rows[1:]:
            if not any(row):
                continue
            result.append({header[i]: ("" if row[i] is None else str(row[i]).strip())
                           for i in range(min(len(header), len(row)))})
        wb.close()
        return result
    raise ValueError("仅支持 .csv / .xlsx 文件")


def _normalize_row(row: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, aliases in COLUMN_ALIASES.items():
        for header, value in row.items():
            if header is None:
                continue
            if str(header).strip().lower() in aliases:
                out[key] = str(value or "").strip()
                break
    return out


def _import_flag(value: str) -> int:
    raw = str(value or "").strip().lower()
    if not raw:
        return 0
    return 0 if raw in {"0", "false", "否", "不", "no", "off"} else 1


def _import_users(rows: list[dict[str, str]]) -> dict[str, Any]:
    result = {"created": 0, "updated": 0, "skipped": 0, "errors": []}
    groups = {g["name"]: g for g in db.list_groups()}
    seen: set[str] = set()
    for index, raw in enumerate(rows, start=2):
        row = _normalize_row(raw)
        username = row.get("username", "")
        if not username and not any(row.values()):
            continue
        if not valid_username(username):
            result["errors"].append(f"第 {index} 行：账号名不合法（{username or '空'}）")
            continue
        if username.lower() in seen:
            result["errors"].append(f"第 {index} 行：文件内账号重复（{username}）")
            continue
        seen.add(username.lower())
        group_name = row.get("group", "")
        group = groups.get(group_name)
        if not group:
            result["errors"].append(f"第 {index} 行：账号组不存在（{group_name or '空'}）")
            continue
        perm_raw = row.get("permissions", "").strip()
        perm_mode = "inherit"
        perms = 0
        if perm_raw and perm_raw not in {"继承", "继承账号组", "inherit"}:
            try:
                perms = parse_permissions(perm_raw)
            except ValueError:
                result["errors"].append(f"第 {index} 行：权限无法识别（{perm_raw}）")
                continue
            perm_mode = "custom"
        enabled_raw = row.get("enabled", "").strip().lower()
        enabled = 0 if enabled_raw in {"0", "false", "停用", "禁用", "no"} else 1
        ip_allowlist = row.get("ip_allowlist", "")
        if ip_allowlist:
            for token in re.split(r"[,，;；\s]+", ip_allowlist):
                if not token:
                    continue
                try:
                    ipaddress.ip_network(token, strict=False)
                except ValueError:
                    result["errors"].append(f"第 {index} 行：IP 白名单不合法（{token}）")
                    ip_allowlist = None
                    break
            if ip_allowlist is None:
                continue
        try:
            max_sessions = int(row.get("max_sessions") or 0)
        except ValueError:
            max_sessions = 0
        note = row.get("note", "")
        deny_delete = _import_flag(row.get("deny_delete", ""))
        deny_rename = _import_flag(row.get("deny_rename", ""))
        deny_overwrite = _import_flag(row.get("deny_overwrite", ""))
        proto_raw = (row.get("protocols") or "").strip()
        protocols = _parse_protocols(proto_raw)
        if proto_raw and protocols is None:
            result["errors"].append(f"第 {index} 行：协议无法识别（{proto_raw}），"
                                    f"可填 SFTP、FTP 或 SFTP+FTP")
            continue
        password = row.get("password", "")
        existing = db.get_user_by_name(username)
        if existing:
            fields: dict[str, Any] = dict(group_id=group["id"], perm_mode=perm_mode,
                                          permissions=perms, enabled=enabled,
                                          ip_allowlist=ip_allowlist,
                                          max_sessions=max_sessions,
                                          deny_delete=deny_delete,
                                          deny_rename=deny_rename,
                                          deny_overwrite=deny_overwrite, note=note)
            if protocols is not None:
                fields["allow_sftp"], fields["allow_ftp"] = protocols
            if password:
                policy = check_password_policy(password, db.get_int_setting("min_password_len", 8))
                if policy:
                    result["errors"].append(f"第 {index} 行：{policy}")
                    continue
                fields["password_hash"] = hash_password(password)
            db.update_user(int(existing["id"]), **fields)
            result["updated"] += 1
        else:
            if not password:
                result["errors"].append(f"第 {index} 行：新账号缺少密码（{username}）")
                continue
            policy = check_password_policy(password, db.get_int_setting("min_password_len", 8))
            if policy:
                result["errors"].append(f"第 {index} 行：{policy}")
                continue
            allow_sftp, allow_ftp = protocols if protocols is not None else (1, 0)
            db.create_user(username, hash_password(password), group["id"], perm_mode, perms,
                           enabled, ip_allowlist, max_sessions, note,
                           deny_delete, deny_rename, deny_overwrite,
                           allow_sftp, allow_ftp)
            result["created"] += 1
    return result
