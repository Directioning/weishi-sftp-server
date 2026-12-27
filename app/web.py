"""Web 管理控制台：账号组、账号、批量导入导出、审计、服务控制。"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import hmac
import ipaddress
import logging
import os
import re
import secrets
import shutil
import string
import tarfile
import threading
import time
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Any
from urllib.parse import quote

from flask import (Flask, Response, flash, jsonify, redirect, render_template, request,
                   send_file, session, url_for)

from . import database as db
from . import firewall
from . import alerts
from . import (accounts, autobackup, diagnostics, diskguard, exts, geo, health, limits,
               migrate, mounts, pending, policy, protection, settings_meta, transfers)
from .config import APP_NAME, APP_VERSION, DATA_DIR, SECRET_KEY_PATH, STATIC_DIR, TEMPLATE_DIR
from .monitor import (METRICS, build_storage_history, local_drives, volume_info)
from .security import (LoginGuard, check_password_policy, decrypt_secret, encrypt_secret,
                       effective_perms, generate_totp_secret,
                       hash_password, ip_allowed, load_or_create_secret, parse_permissions,
                       perm_badges, perm_text, totp_step, totp_uri, valid_username,
                       verify_password, verify_totp)

PAGE_SIZE = 40
log = logging.getLogger(__name__)
# 1.9.0 数据恢复上传上限（备份含数据库，需比普通导入宽）
RESTORE_MAX_BYTES = 128 * 1024 * 1024
PUBLIC_ENDPOINTS = {"login", "healthz", "static"}
# 只读审计员仍允许的写操作：仅限本人账号的自助操作
AUDITOR_SELF_ENDPOINTS = {"login", "logout", "change_password",
                          "account_profile", "account_totp"}
# 只读审计员允许访问的查看类页面
AUDITOR_READ_PAGES = {"dashboard", "logs", "logs_export", "security_bans", "help_page", "templates",
                      "static"}
SESSION_IDLE_SECONDS = 4 * 60 * 60
ADMIN_PASSWORD_MIN_LEN = 12
# 账号不存在时也执行一次等成本校验，降低通过响应时间枚举账号的风险
DUMMY_PASSWORD_HASH = ("scrypt$16384$8$1$hvazwPOk4sAdxj8tuLrGFg==$"
                       "nwaOG9CiEbEus8VSTVMsXzIbk+fWgzMXAMzgJMTtK3M=")
COMMON_PASSWORDS = {
    "password", "password1", "password123", "password1234", "admin", "admin123", "admin1234",
    "12345678", "123456789", "1234567890", "qwerty123", "abc12345", "p@ssw0rd",
    "passw0rd", "welcome123", "letmein123", "iloveyou", "changeme",
}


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
            pass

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


def create_app(sftp_app, guard: LoginGuard, web_guard: LoginGuard, runtime=None,
               ftp_app=None) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(TEMPLATE_DIR),
        static_folder=str(STATIC_DIR),
        static_url_path="/static",
    )
    app.secret_key = load_or_create_secret(SECRET_KEY_PATH)
    if ftp_app is None:
        from .ftp_server import FTPServerApp
        ftp_app = FTPServerApp(guard)
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_NAME="weishi_sftp_session",
        PERMANENT_SESSION_LIFETIME=60 * 60 * 8,
        MAX_CONTENT_LENGTH=RESTORE_MAX_BYTES,
        JSON_AS_ASCII=False,
    )

    # ------------------------------------------------------------ 模板辅助
    def _csrf_token() -> str:
        if "_csrf" not in session:
            session["_csrf"] = secrets.token_urlsafe(32)
        return session["_csrf"]

    def _csrf_valid() -> bool:
        token = request.form.get("_csrf") or request.headers.get("X-CSRF-Token", "")
        expected = session.get("_csrf") or ""
        return bool(token and expected and secrets.compare_digest(str(token), str(expected)))

    app.jinja_env.filters["perm_text"] = perm_text
    app.jinja_env.filters["perm_badges"] = perm_badges
    app.jinja_env.filters["eff_perm"] = effective_perms
    app.jinja_env.filters["has_bit"] = lambda value, bit: bool(int(value or 0) & bit)
    app.jinja_env.filters["event_label"] = event_label
    # 1.9.12：流量统计页把字节数换成可读单位
    app.jinja_env.filters["human_size"] = _human_size
    app.jinja_env.filters["protocols"] = (
        lambda u: _protocol_names((u or {}).get("allow_sftp"), (u or {}).get("allow_ftp")))
    app.jinja_env.globals.update(
        APP_NAME=APP_NAME,
        APP_VERSION=APP_VERSION,
        DATA_DIR=str(DATA_DIR),
        csrf_token=_csrf_token,
        now=lambda: datetime.now().strftime("%Y-%m-%d %H:%M"),
        # 1.9.17（审查意见 #55 / #56）：设置页的生效方式与中文说明来自同一个元数据表
        settings_meta=settings_meta,
        fx=settings_meta.effect_label,
    )

    def _brand() -> dict[str, str]:
        """品牌信息：允许客户换成自己的公司名/产品名，默认沿用唯识科技。"""
        settings = db.get_settings()
        product = (settings.get("brand_product") or APP_NAME).strip()[:40] or APP_NAME
        company = (settings.get("brand_company") or "").strip()[:40]
        tagline = (settings.get("brand_tagline") or "").strip()[:60]
        kicker = (settings.get("brand_kicker") or "").strip()[:60] or "SECURE TRANSFER"
        return {
            "product": product,
            "company": company,
            "tagline": tagline,
            "kicker": kicker.upper(),
            "logo": (company or product)[:1],
        }

    @app.context_processor
    def _inject_status():
        admin = db.get_admin(session.get("admin", "")) if session.get("admin") else None
        role = (admin or {}).get("role") or "owner"
        return {"server_status": sftp_app.status(), "current_admin": admin, "brand": _brand(),
                "admin_role": role, "is_auditor": role == "auditor"}

    def login_required(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if not session.get("admin"):
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)
        return wrapper

    # ------------------------------------------------------------ 请求钩子
    @app.before_request
    def _guard_request():
        if request.endpoint == "static":
            return None
        ip = _client_ip()
        if not ip_allowed_by_settings(ip):
            db.audit("deny", username="", ip=ip, detail="管理台来源 IP 不在白名单",
                     success=False)
            if request.path.startswith("/api/"):
                return jsonify({"error": "forbidden"}), 403
            return render_template("error.html", code=403,
                                   message="当前来源 IP 不在管理台白名单内。"), 403
        if request.endpoint in PUBLIC_ENDPOINTS:
            return None
        if not session.get("admin"):
            if request.path.startswith("/api/"):
                return jsonify({"error": "unauthorized"}), 401
            return redirect(url_for("login", next=request.path))

        # 空闲超时：状态轮询不续期，避免页面整夜开着导致会话永不失效
        now = time.time()
        if request.path != "/api/status":
            last_seen = session.get("last_seen")
            try:
                last_seen = float(last_seen) if last_seen is not None else now
            except (TypeError, ValueError):
                last_seen = now
            if now - last_seen > SESSION_IDLE_SECONDS:
                db.audit("admin_logout", username=session.get("admin", ""),
                         ip=_client_ip(), detail="会话空闲超时")
                session.clear()
                if request.path.startswith("/api/"):
                    return jsonify({"error": "session expired"}), 401
                flash("登录状态已超时，请重新登录。", "error")
                return redirect(url_for("login", next=request.path))
            session["last_seen"] = now

        # 管理员密码变更后，旧会话中的密码指纹不再匹配，立即失效
        admin_row = db.get_admin(session["admin"])
        stamp = (admin_row or {}).get("password_changed_at") or ""
        if not admin_row or session.get("pwd_stamp", "") != stamp:
            db.audit("admin_logout", username=session.get("admin", ""),
                     ip=_client_ip(), detail="密码已变更或账号不可用，会话失效")
            session.clear()
            if request.path.startswith("/api/"):
                return jsonify({"error": "session expired"}), 401
            flash("登录状态已失效，请使用最新密码重新登录。", "error")
            return redirect(url_for("login", next=request.path))

        if request.method == "POST" and not _csrf_valid():
            return render_template("error.html", code=400,
                                   message="表单校验失败（CSRF），请返回页面重试。"), 400

        # 1.9.0 只读审计员：只放行查看类页面与本人自助操作，其余一律拒绝
        if (admin_row or {}).get("role") == "auditor":
            endpoint = request.endpoint or ""
            readonly_ok = (request.method in ("GET", "HEAD")
                           and (endpoint in AUDITOR_READ_PAGES or endpoint.startswith("api_")))
            if endpoint not in AUDITOR_SELF_ENDPOINTS and not readonly_ok:
                db.audit("deny", username=request.form.get("username", "") or session.get("admin", ""),
                         ip=_client_ip(), detail=f"只读审计员尝试执行写操作：{request.path}",
                         success=False)
                if request.path.startswith("/api/"):
                    return jsonify({"error": "readonly"}), 403
                return render_template(
                    "error.html", code=403,
                    message="当前账号为「只读审计员」，只能查看与导出，不能修改任何配置。"), 403
        return None

    @app.after_request
    def _security_headers(resp):
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Permissions-Policy",
                                "camera=(), microphone=(), geolocation=(), payment=()")
        resp.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        resp.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        resp.headers.setdefault("X-Robots-Tag", "noindex, nofollow, noarchive")
        resp.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
        if request.is_secure:
            resp.headers.setdefault("Strict-Transport-Security",
                                    "max-age=31536000; includeSubDomains")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; object-src 'none'; frame-src 'none'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )
        if request.endpoint != "static":
            resp.headers["Cache-Control"] = "no-store, max-age=0"
            resp.headers["Pragma"] = "no-cache"
            resp.headers["Expires"] = "0"
        return resp

    # ------------------------------------------------------------ 登录
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("admin"):
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            if not _csrf_valid():
                flash("页面已过期，请刷新后重新登录。", "error")
                return render_template("login.html"), 400
            ip = _client_ip()
            banned, remain = web_guard.is_banned(ip)
            if banned:
                flash(f"尝试过于频繁，请 {remain} 秒后再试。", "error")
                return render_template("login.html"), 429
            username = (request.form.get("username") or "").strip()[:64]
            password = (request.form.get("password") or "")[:128]
            totp_code = (request.form.get("totp") or "").strip()[:12]
            locked, lock_remain = web_guard.account_locked(username, ip)
            if locked:
                flash(f"该账号暂时锁定，请 {lock_remain} 秒后再试，或到「安全封禁」页解除。", "error")
                return render_template("login.html"), 429
            admin = db.get_admin(username)
            if admin:
                password_ok = verify_password(password, admin["password_hash"])
            else:
                verify_password(password, DUMMY_PASSWORD_HASH)
                password_ok = False
            totp_error = ""
            if admin and password_ok and int(admin.get("totp_enabled") or 0):
                step = verify_totp(decrypt_secret(str(admin.get("totp_secret") or "")), totp_code)
                if step is None or (int(admin.get("totp_last_step") or 0) and
                                    step < int(admin.get("totp_last_step") or 0)):
                    password_ok = False
                    totp_error = "动态口令错误或已使用，请重新输入。" if totp_code else "该账号已启用双因素，请填写 6 位动态码。"
                    db.audit("admin_login", username=username, ip=ip,
                             detail="动态口令错误或已使用", success=False)
                else:
                    db.set_admin_last_step(username, step)
            if admin and password_ok:
                web_guard.record_success(ip, username)
                session.clear()
                session.permanent = True
                session["admin"] = username
                session["_csrf"] = secrets.token_urlsafe(32)
                session["last_seen"] = time.time()
                session["pwd_stamp"] = admin.get("password_changed_at") or ""
                db.touch_admin_login(username)
                db.audit("admin_login", username=username, ip=ip, detail="管理界面登录")
                next_url = request.args.get("next") or ""
                if (not next_url.startswith("/") or next_url.startswith("//")
                        or "\\" in next_url or "\r" in next_url or "\n" in next_url):
                    next_url = url_for("dashboard")
                return redirect(next_url)
            web_guard.record_failure(ip, username)
            db.audit("admin_login", username=username, ip=ip, detail=totp_error or "管理界面登录失败",
                     success=False)
            flash(totp_error or "账号或密码错误。", "error")
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    def logout():
        db.audit("admin_logout", username=session.get("admin", ""), ip=_client_ip())
        session.clear()
        return redirect(url_for("login"))

    # ------------------------------------------------------------ 概览
    @app.route("/")
    @login_required
    def dashboard():
        data = db.stats()
        status = sftp_app.status()
        ftp_status = ftp_app.status()
        sessions = health.session_rows(sftp_app.online_sessions() + ftp_app.online_sessions())
        logs, _total = db.list_logs(page=1, per_page=10)
        guard_stats = guard.snapshot()
        data.update(status)
        data["guard"] = guard_stats
        # 1.9.4：审计写库是否可靠，直接在总览暴露，不再静默丢事件
        data["audit_health"] = db.audit_health()
        # 1.9.10：数据库文件/WAL/空闲页与告警出口状态（审查意见 #16 / #17）
        data["db_health"] = db.db_health()
        try:
            from . import alerts
            data["alert_health"] = alerts.health()
        except Exception:  # noqa: BLE001 - 告警状态取不到不影响总览
            data["alert_health"] = None
        # 1.9.6：维护线程在干什么、磁盘还剩多少、自动备份有没有落下，总览页一眼可见
        data["maintenance"] = (runtime.maintenance_status() if runtime is not None else
                               {"running": False, "healthy": True, "tasks": {}})
        disk_paths = [("数据目录", str(DATA_DIR))]
        try:
            for group in db.list_groups():
                disk_paths.append((f"账号组「{group['name']}」", str(group["root_dir"])))
        except Exception:  # noqa: BLE001
            pass
        data["low_disks"] = diskguard.low_disk_report(disk_paths)
        data["min_free_mb"] = diskguard.threshold_bytes() // 1024 ** 2
        data["auto_backups"] = autobackup.list_backups()[-3:]
        data["auto_backup_dir"] = str(autobackup.backup_dir())
        # 1.9.7：实时传输与即将到期账号
        data["transfers"] = transfers.snapshot()
        data["transfer_summary"] = transfers.summary()
        expiring = []
        for user in db.list_users():
            value = (user.get("expires_at") or "").strip()
            if not value:
                continue
            text, style = accounts.status_text(user)
            if style in ("badge-warn", "badge-delete"):
                expiring.append({"username": user["username"], "text": text,
                                 "style": style, "enabled": int(user.get("enabled") or 0)})
        data["expiring_accounts"] = expiring[:5]
        root_warning = _root_warnings()
        drives = [item["volume"] for item in local_drives()]
        return render_template("dashboard.html", stats=data, sessions=sessions, logs=logs,
                               root_warnings=root_warning, active="dashboard",
                               metrics=METRICS.snapshot(), drives=drives,
                               ftp=ftp_status, ftp_enabled=db.get_setting("ftp_enabled", "0") == "1")

    @app.route("/health")
    @login_required
    def health_page():
        """1.9.13（#43/#44/#45/#42）：运行体检页——端口、存储、数据库、证书与在线连接明细。"""
        sftp_status = sftp_app.status()
        ftp_status = ftp_app.status()
        roots = []
        try:
            for group in db.list_groups():
                roots.append((f"账号组「{group['name']}」", str(group["root_dir"])))
        except Exception:  # noqa: BLE001 - 组目录读不到不影响体检
            log.debug("读取账号组目录失败", exc_info=True)
        web_host, web_port = "0.0.0.0", 0
        if runtime is not None:
            web_host = str(getattr(runtime, "web_host", "0.0.0.0") or "0.0.0.0")
            web_port = int(getattr(runtime, "web_port", 0) or 0)
        if not web_port:
            host_text, _, port_text = str(request.host or "").rpartition(":")
            web_host = host_text or "0.0.0.0"
            web_port = int(port_text) if port_text.isdigit() else 0
        report = health.snapshot(sftp_status, ftp_status, web_host, web_port,
                                 db.get_setting("web_https", "0") == "1",
                                 group_roots=roots, runtime=runtime)
        sessions = health.session_rows(sftp_app.online_sessions() + ftp_app.online_sessions())
        return render_template("health.html", report=report, sessions=sessions,
                               active="health", sftp=sftp_status, ftp=ftp_status,
                               ftp_enabled=db.get_setting("ftp_enabled", "0") == "1")

    @app.route("/pending")
    @login_required
    def pending_page():
        """1.9.14（审查意见 #38）：未完成上传清单与清理入口。"""
        rows = pending.rows(include_running=True)
        stats = pending.stats()
        keep_days = db.get_int_setting("pending_keep_days", 7)
        auto_delete = db.get_setting("pending_auto_delete", "0") == "1"
        return render_template("pending.html", rows=rows, stats=stats, keep_days=keep_days,
                               auto_delete=auto_delete, active="pending")

    @app.route("/pending/<int:pending_id>/dismiss", methods=["POST"])
    @login_required
    def pending_dismiss(pending_id: int):
        item = db.pending_get(pending_id)
        if not item:
            flash("记录不存在或已被清理。", "error")
        else:
            pending.dismiss(pending_id)
            db.audit("pending_dismiss", username=session["admin"],
                     path=str(item.get("vpath") or ""),
                     detail=f"仅删除未完成上传记录（账号 {item.get('username')}）")
            flash("已删除记录，磁盘上的残留文件保留。", "ok")
        return redirect(url_for("pending_page"))

    @app.route("/pending/<int:pending_id>/delete", methods=["POST"])
    @login_required
    def pending_delete_file(pending_id: int):
        ok, message = pending.delete_file(pending_id, recycle=True)
        db.audit("pending_delete", username=session["admin"], success=ok,
                 detail=f"清理未完成上传 id={pending_id}：{message}")
        flash(message, "ok" if ok else "error")
        return redirect(url_for("pending_page"))

    @app.route("/pending/cleanup", methods=["POST"])
    @login_required
    def pending_cleanup_now():
        """按当前保留天数立即清理一次（与后台维护任务同一套逻辑）。"""
        days = db.get_int_setting("pending_keep_days", 7)
        auto = db.get_setting("pending_auto_delete", "0") == "1"
        result = pending.cleanup(days, delete_files=auto)
        db.audit("pending_cleanup", username=session["admin"],
                 detail=f"手动清理未完成上传：记录 {result['records']} 条、"
                        f"文件 {result['files']} 个（保留 {days} 天"
                        f"{'，自动删文件' if auto else '，只删记录'}）")
        if result["records"] or result["files"]:
            flash(f"已清理记录 {result['records']} 条、残留文件 {result['files']} 个。", "ok")
        else:
            flash(f"没有超过 {days} 天的记录需要清理。", "ok")
        return redirect(url_for("pending_page"))

    @app.route("/diagnostics")
    @login_required
    def diagnostics_page():
        """1.9.14（审查意见 #48）：诊断包说明页。"""
        db_info = db.db_health()
        try:
            audit_rows = db.scalar("SELECT COUNT(*) FROM audit_logs") or 0
        except Exception:  # noqa: BLE001
            audit_rows = 0
        return render_template("diagnostics.html", db_health=db_info, active="diagnostics",
                               pending_stats=pending.stats(), audit_rows=audit_rows,
                               data_dir=str(DATA_DIR))

    @app.route("/diagnostics/export", methods=["POST"])
    @login_required
    def diagnostics_export():
        """生成脱敏诊断包并直接下载（不落盘）。"""
        payload = diagnostics.build_zip(runtime, sftp_app.status(), ftp_app.status())
        name = diagnostics.filename()
        db.audit("diagnostics_export", username=session["admin"],
                 detail=f"导出诊断包 {name}（{len(payload)} 字节，已脱敏）")
        return Response(payload, mimetype="application/zip",
                        headers={"Content-Disposition": f"attachment; filename={name}"})

    @app.route("/api/status")
    @login_required
    def api_status():
        status = sftp_app.status()
        status["sessions"] = len(sftp_app.online_sessions()) + len(ftp_app.online_sessions())
        status["guard"] = guard.snapshot()
        status["ftp"] = ftp_app.status()
        return jsonify(status)

    @app.route("/api/transfers")
    @login_required
    def api_transfers():
        """1.9.7：正在传输的文件列表，总览页每 2 秒轮询一次。"""
        return jsonify({"items": transfers.snapshot(), "summary": transfers.summary()})

    @app.route("/api/system/stats")
    @login_required
    def api_system_stats():
        """后台线程每 2 秒采样一次；接口只读缓存，避免多个页面互相干扰采样间隔。"""
        return jsonify(METRICS.snapshot())

    @app.route("/api/storage/history")
    @login_required
    def api_storage_history():
        kind = (request.args.get("range") or "day").strip().lower()
        if kind not in {"day", "week", "month", "year"}:
            kind = "day"
        return jsonify(build_storage_history(kind))

    @app.route("/api/quick-search")
    @login_required
    def api_quick_search():
        """1.9.17（审查意见 #54）：顶部全局搜索，一次查账号、账号组与常用页面。

        只返回「去哪」需要的最小信息（名称、补充说明、链接），不返回密码、
        公钥等敏感字段；模糊匹配用大小写无关的子串，账号优先。
        """
        keyword = (request.args.get("q") or "").strip()[:48]
        if not keyword:
            return jsonify({"query": "", "groups": [], "total": 0})
        needle = keyword.lower()

        def hit(text):
            return needle in (text or "").lower()

        user_items = []
        for user in db.list_users():
            if not (hit(user["username"]) or hit(user.get("group_name")) or hit(user.get("note"))):
                continue
            parts = [user.get("group_name") or "未分组"]
            parts.append("启用中" if user.get("enabled") else "已禁用")
            if user.get("expires_at"):
                parts.append("有效期至 %s" % str(user["expires_at"])[:10])
            if user.get("note"):
                parts.append(str(user["note"])[:24])
            user_items.append({
                "label": user["username"],
                "sub": " · ".join(parts),
                "url": url_for("user_edit", user_id=user["id"]),
            })
            if len(user_items) >= 8:
                break

        group_items = []
        for group in db.list_groups():
            if not hit(group["name"]):
                continue
            group_items.append({
                "label": group["name"],
                "sub": "账号组 · %s" % (group.get("root_dir") or "未设置目录"),
                "url": url_for("group_edit", group_id=group["id"]),
            })
            if len(group_items) >= 4:
                break

        page_items = []
        for label, words, endpoint in [
            ("账号管理", "账号 用户 users", "users"),
            ("账号组", "组 目录 groups", "groups"),
            ("审计日志", "日志 审计 事件 logs", "logs"),
            ("系统设置", "设置 配置 端口 settings", "settings"),
            ("安全封禁", "封禁 ip 锁定 bans security", "security_bans"),
            ("未完成上传", "续传 半截 上传 pending", "pending_page"),
            ("数据备份", "备份 backup", "backup_page"),
            ("流量统计", "流量 带宽 traffic", "traffic"),
        ]:
            if hit(label) or any(hit(word) for word in words.split()):
                page_items.append({"label": label, "sub": "页面", "url": url_for(endpoint)})

        groups = []
        if user_items:
            groups.append({"name": "账号", "items": user_items})
        if group_items:
            groups.append({"name": "账号组", "items": group_items})
        if page_items:
            groups.append({"name": "页面", "items": page_items[:4]})
        total = len(user_items) + len(group_items) + len(page_items[:4])
        return jsonify({"query": keyword, "groups": groups, "total": total})

    @app.route("/help")
    @login_required
    def help_page():
        """功能说明：集中说明 1.6.9/1.6.9.x 新增安全能力与操作路径。"""
        return render_template("help.html", active="help")

    @app.route("/security/bans")
    @login_required
    def security_bans():
        sftp_bans = decorate_bans(guard.entries())
        web_bans = decorate_bans(web_guard.entries())
        limits = {
            "sftp_ip_threshold": db.get_int_setting("ban_threshold", 5),
            "sftp_ip_minutes": db.get_int_setting("ban_minutes", 15),
            "sftp_account_threshold": db.get_int_setting("account_lock_threshold", 8),
            "sftp_account_minutes": db.get_int_setting("account_lock_minutes", 15),
            "account_scope": db.get_setting("account_lock_scope", "account_ip"),
            "web_ip_threshold": db.get_int_setting("web_ban_threshold", 5),
            "web_ip_minutes": db.get_int_setting("web_ban_minutes", 10),
            "web_account_threshold": db.get_int_setting("web_account_lock_threshold", 5),
            "web_account_minutes": db.get_int_setting("web_account_lock_minutes", 10),
        }
        return render_template(
            "security_bans.html",
            sftp_bans=sftp_bans, web_bans=web_bans, limits=limits,
            permanent_bans=guard.permanent_entries(), active="security",
        )

    @app.route("/security/bans/release", methods=["POST"])
    @login_required
    def security_bans_release():
        scope = (request.form.get("scope") or "").strip()
        kind = (request.form.get("kind") or "").strip()
        target = (request.form.get("target") or "").strip()[:128]
        selected = {"sftp": guard, "web": web_guard}.get(scope)
        if selected is None:
            flash("无效的解封范围。", "error")
            return redirect(url_for("security_bans"))

        scope_label = "SFTP 登录" if scope == "sftp" else "管理台登录"
        if kind == "ip":
            if not target:
                flash("缺少要解除的 IP。", "error")
                return redirect(url_for("security_bans"))
            selected.reset_ip(target)
            detail = f"解除{scope_label} IP 封禁：{target}"
            audit_ip = _client_ip()
            message = f"已解除 IP 封禁：{target}"
        elif kind == "account":
            if not target:
                flash("缺少要解除的账号。", "error")
                return redirect(url_for("security_bans"))
            selected.reset_account(target)
            detail = f"解除{scope_label}账号锁定：{target}"
            audit_ip = _client_ip()
            message = f"已解除账号锁定：{target}"
        elif kind == "ip_all":
            count = selected.clear_ips()
            detail = f"全部解除{scope_label} IP 封禁，共 {count} 个"
            audit_ip = _client_ip()
            message = (f"已全部解除 {count} 个 IP 封禁。" if count
                       else "当前没有有效的 IP 封禁。")
        elif kind == "account_all":
            count = selected.clear_accounts()
            detail = f"全部解除{scope_label}账号锁定，共 {count} 个"
            audit_ip = _client_ip()
            message = (f"已全部解除 {count} 个账号锁定。" if count
                       else "当前没有有效的账号锁定。")
        else:
            flash("无效的解封类型。", "error")
            return redirect(url_for("security_bans"))

        db.audit("security_release", username=session["admin"], ip=audit_ip, detail=detail)
        flash(message + " 已即时生效，无需重启服务。", "success")
        return redirect(url_for("security_bans"))

    @app.route("/security/permanent/add", methods=["POST"])
    @login_required
    def security_permanent_add():
        ip = (request.form.get("ip") or "").strip()[:64]
        reason = (request.form.get("reason") or "").strip()[:200]
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            flash("IP 地址格式不正确。", "error")
            return redirect(url_for("security_bans"))
        ok, msg = guard.add_permanent(ip, reason, session["admin"])
        flash(msg if ok else msg, "success" if ok else "error")
        return redirect(url_for("security_bans"))

    @app.route("/security/permanent/release", methods=["POST"])
    @login_required
    def security_permanent_release():
        ip = (request.form.get("ip") or "").strip()[:64]
        ok, msg = guard.remove_permanent(ip, session["admin"])
        flash(msg, "success" if ok else "error")
        return redirect(url_for("security_bans"))

    @app.route("/security/session/kick", methods=["POST"])
    @login_required
    def security_session_kick():
        sid = (request.form.get("sid") or "").strip()[:64]
        ok = sftp_app.kick_session(sid) or ftp_app.kick_session(sid)
        flash("已强制下线该会话。" if ok else "会话不存在或已断开。",
              "success" if ok else "error")
        return redirect(request.referrer or url_for("dashboard"))

    @app.route("/server/<action>", methods=["POST"])
    @login_required
    def server_control(action: str):
        if action == "start":
            ok, msg = sftp_app.start()
        elif action == "stop":
            ok, msg = sftp_app.stop()
        elif action == "restart":
            sftp_app.stop()
            ok, msg = sftp_app.start()
        else:
            ok, msg = False, "未知操作"
        flash(msg, "success" if ok else "error")
        return redirect(url_for("dashboard"))

    @app.route("/server/ftp/<action>", methods=["POST"])
    @login_required
    def ftp_control(action: str):
        if action == "start":
            db.set_settings({"ftp_enabled": "1"})
            ok, msg = ftp_app.start()
        elif action == "stop":
            db.set_settings({"ftp_enabled": "0"})
            ok, msg = ftp_app.stop()
        elif action == "restart":
            db.set_settings({"ftp_enabled": "1"})
            ftp_app.stop()
            ok, msg = ftp_app.start()
        else:
            ok, msg = False, "未知操作"
        flash(msg, "success" if ok else "error")
        return redirect(url_for("dashboard"))

    # ------------------------------------------------------------ 账号组
    @app.route("/groups")
    @login_required
    def groups():
        items = db.list_groups()
        for item in items:
            item["usage"] = sftp_app.group_usage(item["root_dir"]) if os.path.isdir(item["root_dir"]) else 0
            item["volume"] = volume_info(item["root_dir"])
        return render_template("groups.html", groups=items, active="groups")

    @app.route("/groups/new")
    @login_required
    def group_new():
        return render_template("group_form.html", group=None, active="groups")

    @app.route("/groups/<int:group_id>/edit")
    @login_required
    def group_edit(group_id: int):
        group = db.get_group(group_id)
        if not group:
            flash("账号组不存在。", "error")
            return redirect(url_for("groups"))
        return render_template("group_form.html", group=group, active="groups")

    @app.route("/groups/save", methods=["POST"])
    @login_required
    def group_save():
        group_id = _form_int("group_id", 0)
        name = (request.form.get("name") or "").strip()
        root_dir = (request.form.get("root_dir") or "").strip().strip('"')
        quota_mb = _form_int("quota_mb", 0)
        group_max_sessions = max(0, _form_int("group_max_sessions", 0))
        description = (request.form.get("description") or "").strip()
        # 1.9.16（#37）：上传扩展名白 / 黑名单，规范化后入库
        allow_text, deny_text = exts.split_policy(
            request.form.get("upload_allow_exts") or "",
            request.form.get("upload_deny_exts") or "")
        allow_raw, deny_raw = ",".join(allow_text), ",".join(deny_text)
        perms = _form_perms()
        errors: list[str] = []
        if not name or len(name) > 40:
            errors.append("账号组名称必填，且不超过 40 个字符。")
        if not re.match(r"^[\w\u4e00-\u9fa5 ._-]{1,40}$", name):
            errors.append("账号组名称只能包含中文、字母、数字、空格、点、下划线或短横线。")
        if not root_dir or not os.path.isabs(root_dir):
            errors.append("访问文件夹必须是绝对路径，例如 D:\\SFTP\\人事部。")
        else:
            root_dir = os.path.normpath(root_dir)
            if not os.path.isdir(root_dir):
                if request.form.get("create_dir"):
                    try:
                        os.makedirs(root_dir, exist_ok=True)
                    except OSError as exc:
                        errors.append(f"无法创建目录：{exc}")
                else:
                    errors.append("文件夹不存在，请勾选“自动创建”或重新选择。")
        if perms == 0:
            errors.append("请至少为账号组选择一项默认权限。")
        if quota_mb < 0:
            errors.append("配额不能为负数。")
        if group_max_sessions > 1000:
            errors.append("组并发上限不能超过 1000（0 表示不限）。")
        existing = db.get_group_by_name(name)
        if existing and int(existing["id"]) != group_id:
            errors.append("账号组名称已存在。")
        if errors:
            for err in errors:
                flash(err, "error")
            group = {"id": group_id, "name": name, "root_dir": root_dir,
                     "permissions": perms, "quota_mb": quota_mb, "description": description,
                     "max_sessions": group_max_sessions,
                     "upload_allow_exts": allow_raw, "upload_deny_exts": deny_raw}
            return render_template("group_form.html", group=group, active="groups"), 400

        if group_id:
            old = db.get_group(group_id)
            db.update_group(group_id, name=name, root_dir=root_dir, permissions=perms,
                            quota_mb=quota_mb, description=description,
                            max_sessions=group_max_sessions,
                            upload_allow_exts=allow_raw, upload_deny_exts=deny_raw)
            db.audit("group_update", username=session["admin"], detail=f"更新账号组 {name}")
            flash("账号组已更新。", "success")
        else:
            db.create_group(name, root_dir, perms, quota_mb, description,
                            max_sessions=group_max_sessions,
                            upload_allow_exts=allow_raw, upload_deny_exts=deny_raw)
            db.audit("group_create", username=session["admin"], detail=f"新建账号组 {name}")
            flash("账号组已创建。", "success")
        return redirect(url_for("groups"))

    @app.route("/groups/<int:group_id>/migrate", methods=["POST"])
    @login_required
    def group_migrate(group_id):
        """1.9.16（#40）：账号组存储目录迁移 + 结果校验。"""
        group = db.get_group(group_id)
        if not group:
            flash("账号组不存在。", "error")
            return redirect(url_for("groups"))
        target = (request.form.get("migrate_target") or "").strip()
        if not target:
            flash("请填写目标目录。", "error")
            return redirect(url_for("group_edit", group_id=group_id))
        report = migrate.run(group_id, target, actor=session["admin"])
        db.audit("group_migrate_request", username=session["admin"],
                 path=str(group.get("name") or ""),
                 detail="迁移请求 %s → %s：%s" % (group.get("root_dir"), target, report.get("message")),
                 success=bool(report.get("ok")))
        flash(report.get("message") or "迁移结束", "success" if report.get("ok") else "error")
        sftp_app.invalidate_usage(str(group.get("root_dir") or ""))
        return redirect(url_for("group_edit", group_id=group_id))

    @app.route("/groups/<int:group_id>/delete", methods=["POST"])
    @login_required
    def group_delete(group_id: int):
        group = db.get_group(group_id)
        if not group:
            flash("账号组不存在。", "error")
            return redirect(url_for("groups"))
        in_use = db.group_user_count(group_id)
        if in_use:
            flash(f"该账号组下仍有 {in_use} 个账号，请先迁移或删除账号。", "error")
            return redirect(url_for("groups"))
        db.delete_group(group_id)
        db.audit("group_delete", username=session["admin"], detail=f"删除账号组 {group['name']}")
        flash("账号组已删除（服务器上的文件夹未删除）。", "success")
        return redirect(url_for("groups"))

    # ------------------------------------------------------------ 账号
    @app.route("/users")
    @login_required
    def users():
        keyword = (request.args.get("q") or "").strip()
        items = db.list_users(keyword)
        sessions = sftp_app.online_sessions()
        online_counts: dict[str, int] = {}
        for s in sessions:
            online_counts[s["username"]] = online_counts.get(s["username"], 0) + 1
        # 1.9.7：列表直接给每行算好有效期徽标，模板不再自己解析时间
        for item in items:
            item["expire_text"], item["expire_class"] = accounts.status_text(item)
            item["speed_text"] = _speed_label(item)
        return render_template("users.html", users=items, keyword=keyword, active="users",
                               sessions=sessions, online_counts=online_counts,
                               presets=accounts.PRESETS, groups=db.list_groups(),
                               templates=db.list_perm_templates())

    @app.route("/users/new")
    @login_required
    def user_new():
        # 1.9.7：新建时 user=None，模板对 user 为空的判断保持原样；
        # 有效期与限速字段在空值下显示为空 / 0（不限速）。
        return render_template("user_form.html", user=None, groups=db.list_groups(),
                               active="users")

    def _user_roots(user):
        """1.9.15（#33）：账号的额外授权目录，附带「目录是否还在」。"""
        if not user:
            return []
        out = []
        for row in mounts.list_for_user(int(user.get("id") or 0)):
            item = dict(row)
            item["available"] = os.path.isdir(str(row.get("path") or ""))
            out.append(item)
        return out

    @app.route("/users/<int:user_id>/roots/add", methods=["POST"])
    @login_required
    def user_root_add(user_id):
        user = db.get_user(user_id)
        if not user:
            flash("账号不存在。", "error")
            return redirect(url_for("users"))
        group = db.get_group(int(user.get("group_id") or 0)) if user.get("group_id") else None
        primary = str((group or {}).get("root_dir") or "")
        name = request.form.get("mount_name") or ""
        path = request.form.get("mount_path") or ""
        ok, message = mounts.reserve(user_id, name, path, primary)
        db.audit("user_root_add", username=session["admin"],
                 path=str(user.get("username") or ""),
                 detail="额外授权目录 %s → %s：%s" % (name, path, message), success=ok)
        flash(message, "ok" if ok else "error")
        return redirect(url_for("user_edit", user_id=user_id))

    @app.route("/users/<int:user_id>/roots/<int:root_id>/delete", methods=["POST"])
    @login_required
    def user_root_delete(user_id, root_id):
        row = db.get_user_root(root_id)
        if not row or int(row.get("user_id") or 0) != int(user_id):
            flash("挂载记录不存在。", "error")
            return redirect(url_for("user_edit", user_id=user_id))
        db.delete_user_root(root_id)
        db.audit("user_root_delete", username=session["admin"],
                 path=str(row.get("name") or ""),
                 detail="解除挂载 %s（%s），目录与文件均保留" % (row.get("name"), row.get("path")))
        flash("已解除挂载，目录与文件都保留在原处。", "ok")
        return redirect(url_for("user_edit", user_id=user_id))

    @app.route("/users/<int:user_id>/edit")
    @login_required
    def user_edit(user_id: int):
        user = db.get_user(user_id)
        if not user:
            flash("账号不存在。", "error")
            return redirect(url_for("users"))
        user = dict(user)
        user["public_keys_text"] = "\n".join(
            f"{item['key_type']} {item['key_data']} {item.get('comment','')}".strip()
            for item in db.list_user_public_keys(user_id))
        # 1.9.12：账号编辑页显示该账号今日 / 本月流量（先把内存账本落库再查）
        try:
            limits.flush(force=True)
        except Exception:  # noqa: BLE001
            pass
        traffic = limits.user_summary(str(user["username"]))
        return render_template("user_form.html", user=user, groups=db.list_groups(), active="users",
                               templates=db.list_perm_templates(), traffic=traffic,
                               user_roots=_user_roots(user))

    @app.route("/users/save", methods=["POST"])
    @login_required
    def user_save():
        user_id = _form_int("user_id", 0)
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        group_id = _form_int("group_id", 0)
        perm_mode = request.form.get("perm_mode") or "inherit"
        custom_perms = _form_perms()
        enabled = 1 if request.form.get("enabled") else 0
        ip_allowlist = (request.form.get("ip_allowlist") or "").strip()
        max_sessions = _form_int("max_sessions", 0)
        deny_delete = 1 if request.form.get("deny_delete") else 0
        deny_rename = 1 if request.form.get("deny_rename") else 0
        deny_overwrite = 1 if request.form.get("deny_overwrite") else 0
        pubkey_only = 1 if request.form.get("pubkey_only") else 0
        allow_sftp = 1 if request.form.get("allow_sftp") else 0
        allow_ftp = 1 if request.form.get("allow_ftp") else 0
        public_keys_text = (request.form.get("public_keys") or "").strip()
        note = (request.form.get("note") or "").strip()
        # 1.9.7：有效期与上传/下载限速
        expires_at, expires_error = accounts.normalize_expires(
            request.form.get("expires_at") or "")
        upload_kbps = _form_int("upload_kbps", 0)
        download_kbps = _form_int("download_kbps", 0)
        try:
            public_keys = parse_public_keys(public_keys_text)
        except ValueError as exc:
            public_keys = []
            errors_public_key = str(exc)
        else:
            errors_public_key = ""

        errors: list[str] = []
        if expires_error:
            errors.append(expires_error)
        if upload_kbps < 0 or upload_kbps > 1048576:
            errors.append("上传限速需在 0-1048576 KB/s 之间（0 表示不限速）。")
        if download_kbps < 0 or download_kbps > 1048576:
            errors.append("下载限速需在 0-1048576 KB/s 之间（0 表示不限速）。")
        if errors_public_key:
            errors.append(errors_public_key)
        if pubkey_only and not public_keys:
            errors.append("启用“仅公钥登录”前至少配置一把公钥。")
        if pubkey_only:
            allow_ftp = 0
        if not allow_sftp and not allow_ftp:
            errors.append("至少开启一种接入协议（SFTP 或 FTP）。")
        if not valid_username(username):
            errors.append("账号名需为 1-32 位字母、数字、点、下划线或短横线，且以字母或数字开头。")
        if user_id:
            current = db.get_user(user_id)
            if not current:
                errors.append("账号不存在。")
            elif current["username"].lower() != username.lower():
                existing = db.get_user_by_name(username)
                if existing:
                    errors.append("账号名已存在。")
        else:
            if db.get_user_by_name(username):
                errors.append("账号名已存在。")
        if not group_id or not db.get_group(group_id):
            errors.append("请选择有效的账号组。")
        if password:
            policy = check_password_policy(password, db.get_int_setting("min_password_len", 8))
            if policy:
                errors.append(policy)
        elif not user_id:
            errors.append("新账号必须设置密码。")
        if ip_allowlist:
            for token in re.split(r"[,，;；\s]+", ip_allowlist):
                if not token:
                    continue
                try:
                    ipaddress.ip_network(token, strict=False)
                except ValueError:
                    errors.append(f"IP 白名单格式不正确：{token}")
                    break
        if max_sessions < 0:
            errors.append("并发上限不能为负数。")
        if perm_mode not in {"inherit", "custom"}:
            perm_mode = "inherit"

        if errors:
            for err in errors:
                flash(err, "error")
            user = {"id": user_id, "username": username, "group_id": group_id,
                    "perm_mode": perm_mode, "permissions": custom_perms, "enabled": enabled,
                    "ip_allowlist": ip_allowlist, "max_sessions": max_sessions,
                    "deny_delete": deny_delete, "deny_rename": deny_rename,
                    "deny_overwrite": deny_overwrite, "pubkey_only": pubkey_only,
                    "allow_sftp": allow_sftp, "allow_ftp": allow_ftp,
                    "note": note, "public_keys_text": public_keys_text,
                    "expires_at": expires_at, "upload_kbps": upload_kbps,
                    "download_kbps": download_kbps,
                    "group_permissions": None, "last_login": ""}
            return render_template("user_form.html", user=user, groups=db.list_groups(),
                                   active="users"), 400

        try:
            if user_id:
                fields: dict[str, Any] = dict(group_id=group_id, perm_mode=perm_mode,
                                              permissions=custom_perms, enabled=enabled,
                                              ip_allowlist=ip_allowlist,
                                              max_sessions=max_sessions,
                                              deny_delete=deny_delete,
                                              deny_rename=deny_rename,
                                              deny_overwrite=deny_overwrite,
                                              pubkey_only=pubkey_only,
                                              allow_sftp=allow_sftp, allow_ftp=allow_ftp,
                                              note=note, expires_at=expires_at,
                                              upload_kbps=upload_kbps,
                                              download_kbps=download_kbps)
                if password:
                    fields["password_hash"] = hash_password(password)
                db.update_user(user_id, **fields)
                db.replace_user_public_keys(user_id, public_keys)
                db.audit("user_update", username=session["admin"],
                         detail=f"更新账号 {username}，公钥 {len(public_keys)} 把")
                flash("账号已更新。", "success")
            else:
                new_id = db.create_user(username, hash_password(password), group_id, perm_mode,
                                        custom_perms, enabled, ip_allowlist, max_sessions, note,
                                        deny_delete, deny_rename, deny_overwrite,
                                        allow_sftp, allow_ftp, expires_at,
                                        upload_kbps, download_kbps)
                db.update_user(new_id, pubkey_only=pubkey_only)
                db.replace_user_public_keys(new_id, public_keys)
                db.audit("user_create", username=session["admin"],
                         detail=f"新建账号 {username}，协议 {', '.join(_protocol_names(allow_sftp, allow_ftp))}，"
                                f"公钥 {len(public_keys)} 把")
                flash("账号已创建。", "success")
        except Exception as exc:
            flash(f"保存失败：{exc}", "error")
            return redirect(url_for("users"))
        return redirect(url_for("users"))

    @app.route("/users/temp", methods=["POST"])
    @login_required
    def user_temp():
        """1.9.7：一键生成临时账号（默认 1 / 7 / 30 天有效，到期自动失效）。"""
        days = _form_int("days", 7)
        if days not in accounts.PRESETS:
            days = 7
        group_id = _form_int("group_id", 0)
        group = db.get_group(group_id) if group_id else None
        if not group:
            flash("请先选择有效的账号组。", "error")
            return redirect(url_for("users"))
        username = accounts.temp_username()
        password = accounts.temp_password()
        expires_at = (datetime.now() + timedelta(days=days)).strftime(accounts.EXPIRE_FORMAT)
        try:
            new_id = db.create_user(
                username, hash_password(password), group_id, "inherit",
                int(group.get("permissions") or 0), 1, "", 0,
                f"{days} 天临时账号（{session['admin']} 创建）", 0, 0, 0,
                1, 0,
                expires_at)
        except Exception as exc:  # noqa: BLE001
            flash(f"临时账号创建失败：{exc}", "error")
            return redirect(url_for("users"))
        db.audit("user_temp", username=session["admin"], ip=_client_ip(),
                 detail=f"创建 {days} 天临时账号 {username}，有效期至 {expires_at[:16]}，"
                        f"账号组「{group['name']}」")
        flash(f"临时账号已创建：{username} / {password}，有效期至 {expires_at[:16]}"
              f"（{days} 天）。账号组「{group['name']}」，密码只显示这一次，请立即交给使用者。",
              "success")
        return redirect(url_for("users"))

    @app.route("/users/<int:user_id>/delete", methods=["POST"])
    @login_required
    def user_delete(user_id: int):
        user = db.get_user(user_id)
        if not user:
            flash("账号不存在。", "error")
        else:
            sftp_app.kick_user(user["username"])
            db.delete_user(user_id)
            db.audit("user_delete", username=session["admin"],
                     detail=f"删除账号 {user['username']}")
            flash(f"账号 {user['username']} 已删除。", "success")
        return redirect(url_for("users"))

    @app.route("/users/<int:user_id>/kick", methods=["POST"])
    @login_required
    def user_kick(user_id: int):
        user = db.get_user(user_id)
        if user:
            n = sftp_app.kick_user(user["username"])
            flash(f"已断开 {n} 个在线会话。" if n else "该账号当前没有在线会话。", "success")
        return redirect(url_for("users"))

    # ------------------------------------------------------------ 1.9.11 批量操作与权限模板
    def _batch_user_ids() -> list[int]:
        ids: list[int] = []
        for raw in request.form.getlist("user_ids"):
            try:
                value = int(str(raw).strip())
            except (TypeError, ValueError):
                continue
            if value > 0 and value not in ids:
                ids.append(value)
        return ids

    def _apply_template_to_user(user: dict, template: dict) -> list[str]:
        """把模板字段拷到账号上；不能生效的字段跳过并返回提示，绝不半途改一半。"""
        fields = db.template_payload(template)
        warns: list[str] = []
        if "perm_mode" in fields:
            fields["perm_mode"] = "custom" if fields["perm_mode"] == "custom" else "inherit"
        if not int(fields.get("allow_sftp") or 0) and not int(fields.get("allow_ftp") or 0):
            fields["allow_sftp"] = 1
            warns.append("模板没开任何协议，已保留 SFTP")
        if int(fields.get("pubkey_only") or 0) and not db.list_user_public_keys(user["id"]):
            fields.pop("pubkey_only", None)
            warns.append("模板要求仅公钥登录，但该账号没有公钥，已跳过该字段")
        if fields:
            db.update_user(int(user["id"]), **fields)
        return warns

    @app.route("/users/batch", methods=["POST"])
    @login_required
    def users_batch():
        action = (request.form.get("action") or "").strip()
        ids = _batch_user_ids()
        if not ids:
            flash("请先勾选要操作的账号。", "error")
            return redirect(url_for("users"))
        users = [u for u in (db.get_user(i) for i in ids) if u]
        if not users:
            flash("勾选的账号已不存在。", "error")
            return redirect(url_for("users"))

        labels = {
            "enable": "批量启用", "disable": "批量禁用", "kick": "批量断开在线",
            "group": "批量改分组", "perm": "批量改权限", "template": "批量套用权限模板",
        }
        if action not in labels:
            flash("未知的批量操作。", "error")
            return redirect(url_for("users"))

        fields: dict[str, Any] = {}
        detail_extra = ""
        if action == "enable":
            fields = {"enabled": 1}
        elif action == "disable":
            fields = {"enabled": 0}
        elif action == "group":
            group_id = _form_int("group_id", 0)
            group = db.get_group(group_id) if group_id else None
            if not group:
                flash("请选择有效的目标账号组。", "error")
                return redirect(url_for("users"))
            fields = {"group_id": group_id}
            detail_extra = f" → 「{group['name']}」"
        elif action == "perm":
            mode = (request.form.get("perm_mode") or "inherit").strip()
            if mode == "custom":
                fields = {"perm_mode": "custom", "permissions": _form_perms()}
                detail_extra = " → 自定义 " + perm_text(int(fields["permissions"]))
            else:
                fields = {"perm_mode": "inherit", "permissions": 0}
                detail_extra = " → 继承账号组"
        elif action == "template":
            template = db.get_perm_template(_form_int("template_id", 0))
            if not template:
                flash("请选择有效的权限模板。", "error")
                return redirect(url_for("users"))
            detail_extra = f" → 模板「{template['name']}」"

        done: list[str] = []
        skipped: list[str] = []
        for user in users:
            try:
                if action == "kick":
                    sftp_app.kick_user(user["username"])
                elif action == "template":
                    _apply_template_to_user(user, template)
                else:
                    db.update_user(int(user["id"]), **fields)
                done.append(user["username"])
            except Exception as exc:  # noqa: BLE001
                log.warning("批量操作失败 action=%s user=%s：%s", action, user["username"], exc)
                skipped.append(user["username"])
        if action == "disable":
            for user in users:
                if user["username"] in done:
                    sftp_app.kick_user(user["username"])

        detail = f"{labels[action]}{detail_extra}：成功 {len(done)} 个" + (
            f"，失败 {len(skipped)} 个（{'、'.join(skipped)}）" if skipped else "")
        db.audit("user_batch", username=session["admin"], ip=_client_ip(),
                 detail=(detail + "：" + "、".join(done[:30]))[:500], success=not skipped)
        if skipped:
            flash(f"{labels[action]}完成 {len(done)} 个，失败 {len(skipped)} 个："
                  f"{'、'.join(skipped)}", "error")
        else:
            flash(f"{labels[action]}完成，共 {len(done)} 个账号{detail_extra}", "success")
        return redirect(url_for("users", q=request.form.get("q", "")))

    @app.route("/users/<int:user_id>/apply_template", methods=["POST"])
    @login_required
    def user_apply_template(user_id: int):
        user = db.get_user(user_id)
        template = db.get_perm_template(_form_int("template_id", 0))
        if not user:
            flash("账号不存在。", "error")
        elif not template:
            flash("请选择有效的权限模板。", "error")
        else:
            warns = _apply_template_to_user(user, template)
            db.audit("template_apply", username=session["admin"], ip=_client_ip(),
                     detail=f"账号 {user['username']} 套用模板「{template['name']}」"
                            + ("；" + "；".join(warns) if warns else ""))
            flash(f"已把模板「{template['name']}」应用到 {user['username']}。"
                  + ("注意：" + "；".join(warns) if warns else ""),
                  "error" if warns else "success")
        return redirect(url_for("users"))

    @app.route("/traffic")
    @login_required
    def traffic():
        """1.9.12：账号流量统计（今日 / 本月 / 近 30 天趋势）。"""
        try:
            limits.flush(force=True)
        except Exception:  # noqa: BLE001 - 统计刷新失败不该让页面 500
            pass
        try:
            days = int(request.args.get("days") or 30)
        except (TypeError, ValueError):
            days = 30
        if days not in (7, 30, 90):
            days = 30
        keyword = (request.args.get("q") or "").strip()
        today = datetime.now().strftime("%Y-%m-%d")
        month_start = datetime.now().strftime("%Y-%m-01")
        today_map = limits.overview(today, today)
        month_map = limits.overview(month_start, today)
        rows = []
        for item in db.list_users(keyword):
            name = str(item["username"])
            t_row = today_map.get(name) or {"up": 0, "down": 0}
            m_row = month_map.get(name) or {"up": 0, "down": 0}
            rows.append({"username": name, "group": item.get("group_name") or "",
                         "today_up": t_row["up"], "today_down": t_row["down"],
                         "month_up": m_row["up"], "month_down": m_row["down"]})
        rows.sort(key=lambda r: (r["today_up"] + r["today_down"],
                                 r["month_up"] + r["month_down"]), reverse=True)
        series = limits.daily_series(days=days)
        totals = {"today_up": sum(r["today_up"] for r in rows),
                  "today_down": sum(r["today_down"] for r in rows),
                  "month_up": sum(r["month_up"] for r in rows),
                  "month_down": sum(r["month_down"] for r in rows)}
        busy = sum(1 for r in rows if r["today_up"] or r["today_down"])
        return render_template("traffic.html", rows=rows, keyword=keyword, days=days,
                               series=series, totals=totals, busy=busy, active="traffic",
                               concurrency=limits.counts(),
                               max_global=sftp_app.max_sessions_global,
                               pending_rows=limits.pending_rows())

    @app.route("/templates")
    @login_required
    def templates():
        return render_template("templates.html", items=db.list_perm_templates(),
                               users=db.list_users(), active="templates")

    @app.route("/templates/save", methods=["POST"])
    @login_required
    def template_save():
        name = (request.form.get("name") or "").strip()
        template_id = _form_int("template_id", 0)
        from_user = _form_int("from_user_id", 0)
        if not name:
            flash("请填写模板名称。", "error")
            return redirect(url_for("templates"))
        if not template_id and db.get_perm_template_by_name(name):
            flash(f"模板「{name}」已存在，请换个名称或直接改用它。", "error")
            return redirect(url_for("templates"))
        if from_user:
            user = db.get_user(from_user)
            if not user:
                flash("要复制的账号不存在。", "error")
                return redirect(url_for("templates"))
            payload: dict[str, Any] = {k: int(user.get(k) or 0)
                                       for k in db.TEMPLATE_FIELDS if k != "perm_mode"}
            payload["perm_mode"] = "custom" if user.get("perm_mode") == "custom" else "inherit"
            payload["permissions"] = int(user.get("permissions") or 0)
        else:
            mode = "custom" if (request.form.get("perm_mode") or "inherit") == "custom" else "inherit"
            payload = {
                "perm_mode": mode,
                "permissions": _form_perms() if mode == "custom" else 0,
                "deny_delete": 1 if request.form.get("deny_delete") else 0,
                "deny_rename": 1 if request.form.get("deny_rename") else 0,
                "deny_overwrite": 1 if request.form.get("deny_overwrite") else 0,
                "pubkey_only": 1 if request.form.get("pubkey_only") else 0,
                "allow_sftp": 1 if request.form.get("allow_sftp") else 0,
                "allow_ftp": 1 if request.form.get("allow_ftp") else 0,
                "max_sessions": max(0, _form_int("max_sessions", 0)),
                "upload_kbps": max(0, _form_int("upload_kbps", 0)),
                "download_kbps": max(0, _form_int("download_kbps", 0)),
            }
            if not payload["allow_sftp"] and not payload["allow_ftp"]:
                payload["allow_sftp"] = 1
                flash("模板至少要开一种协议，已默认保留 SFTP。", "error")
        try:
            db.save_perm_template(name, template_id, **payload)
        except Exception as exc:  # noqa: BLE001
            flash(f"保存模板失败：{exc}", "error")
            return redirect(url_for("templates"))
        db.audit("template_save", username=session["admin"], ip=_client_ip(),
                 detail=f"{'更新' if template_id else '新建'}权限模板「{name}」"
                        f"（{'复制自账号 ' + str(from_user) if from_user else '手工配置'}）")
        flash(f"权限模板「{name}」已保存。", "success")
        return redirect(url_for("templates"))

    @app.route("/templates/<int:template_id>/delete", methods=["POST"])
    @login_required
    def template_delete(template_id: int):
        template = db.get_perm_template(template_id)
        if template and db.delete_perm_template(template_id):
            db.audit("template_delete", username=session["admin"], ip=_client_ip(),
                     detail=f"删除权限模板「{template['name']}」")
            flash(f"模板「{template['name']}」已删除（已套用的账号不受影响）。", "success")
        else:
            flash("模板不存在。", "error")
        return redirect(url_for("templates"))

    # ------------------------------------------------------------ 导入导出
    @app.route("/users/export.csv")
    @login_required
    def users_export():
        items = db.list_users()
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["用户名", "密码", "账号组", "权限模式", "权限", "启用", "协议",
                         "IP白名单", "最大并发", "禁止删除", "禁止重命名", "禁止覆盖",
                         "备注", "最近登录"])
        for u in items:
            writer.writerow([
                csv_safe(u["username"]), "", csv_safe(u.get("group_name") or ""),
                "继承账号组" if u["perm_mode"] == "inherit" else "自定义",
                perm_text(effective_perms(u)),
                "启用" if u["enabled"] else "停用",
                "+".join(_protocol_names(u.get("allow_sftp"), u.get("allow_ftp"))),
                csv_safe(u["ip_allowlist"]), u["max_sessions"] or "",
                "是" if u.get("deny_delete") else "否",
                "是" if u.get("deny_rename") else "否",
                "是" if u.get("deny_overwrite") else "否",
                csv_safe(u["note"]), csv_safe(u["last_login"] or ""),
            ])
        data = "\ufeff" + out.getvalue()
        filename = f"SFTP账号_{datetime.now():%Y%m%d_%H%M}.csv"
        db.audit("export", username=session["admin"], detail=f"导出 {len(items)} 个账号")
        return Response(data, mimetype="text/csv; charset=utf-8",
                        headers=attachment_header(filename, "sftp-users.csv"))

    @app.route("/users/template.csv")
    @login_required
    def users_template():
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["用户名", "密码", "账号组", "权限", "启用", "协议", "IP白名单",
                         "最大并发", "禁止删除", "禁止重命名", "禁止覆盖", "备注"])
        writer.writerow(["zhangsan", "Abc123456", "财务组", "完全控制", "启用", "SFTP", "",
                         "2", "是", "是", "是", "财务备份同步账号"])
        writer.writerow(["lisi", "Abc123456", "财务组", "读", "启用", "SFTP+FTP", "192.168.1.0/24",
                         "1", "否", "否", "否", "只读，老设备走 FTP"])
        data = "\ufeff" + out.getvalue()
        return Response(data, mimetype="text/csv; charset=utf-8",
                        headers=attachment_header("SFTP账号导入模板.csv", "sftp-import-template.csv"))

    @app.route("/users/import", methods=["GET", "POST"])
    @login_required
    def users_import():
        result = None
        if request.method == "POST":
            file = request.files.get("file")
            if not file or not file.filename:
                flash("请选择 CSV 或 XLSX 文件。", "error")
            else:
                try:
                    rows = _read_table(file)
                except Exception as exc:
                    flash(f"文件解析失败：{exc}", "error")
                    return render_template("import_users.html", result=None, active="users")
                if len(rows) > 3000:
                    flash("单次导入不能超过 3000 行。", "error")
                    return render_template("import_users.html", result=None, active="users")
                result = _import_users(rows)
                db.audit("import", username=session["admin"],
                         detail=f"导入完成：成功 {result['created'] + result['updated']}，"
                                f"失败 {len(result['errors'])}")
        return render_template("import_users.html", result=result, active="users")

    # ------------------------------------------------ 数据备份与恢复（1.9.0）
    def _owner_only():
        row = db.get_admin(session["admin"]) or {}
        if (row.get("role") or "owner") != "owner":
            return render_template(
                "error.html", code=403,
                message="当前账号为「只读审计员」，无权进行此操作。"), 403
        return None

    @app.route("/backup")
    @login_required
    def backup_page():
        denied = _owner_only()
        if denied:
            return denied
        from . import backup as backup_mod
        db_file = DATA_DIR / "sftp.db"
        return render_template(
            "backup.html",
            last_backup=backup_mod.last_backup_info(),
            last_restore=backup_mod.last_restore_info(),
            pending=backup_mod.pending_info(),
            db_size=db_file.stat().st_size if db_file.exists() else 0,
            data_dir=str(DATA_DIR),
            active="backup")

    @app.route("/backup/create", methods=["POST"])
    @login_required
    def backup_create():
        denied = _owner_only()
        if denied:
            return denied
        from . import backup as backup_mod
        try:
            blob, manifest = backup_mod.create_backup()
        except backup_mod.BackupError as exc:
            flash(str(exc), "error")
            return redirect(url_for("backup_page"))
        db.audit("backup_create", username=session["admin"], ip=_client_ip(),
                 detail=(f"生成备份 {len(blob)} 字节，程序 {manifest['app_version']}，"
                         f"账号 {manifest['counts']['users']}、组 {manifest['counts']['groups']}、"
                         f"审计 {manifest['counts']['audit']} 条"))
        return Response(
            blob, mimetype="application/zip",
            headers=attachment_header(backup_mod.backup_filename(),
                                      "WeishiFTP-backup.wftpbackup"))

    @app.route("/backup/restore", methods=["POST"])
    @login_required
    def backup_restore():
        denied = _owner_only()
        if denied:
            return denied
        from . import backup as backup_mod
        upload = request.files.get("file")
        if not upload or not upload.filename:
            flash("请选择备份文件。", "error")
            return redirect(url_for("backup_page"))
        blob = upload.read()
        if len(blob) > RESTORE_MAX_BYTES:
            flash(f"备份文件超过 {RESTORE_MAX_BYTES // (1024 * 1024)} MB，无法上传。", "error")
            return redirect(url_for("backup_page"))
        if (request.form.get("confirm") or "").strip().upper() != "RESTORE":
            flash("请输入 RESTORE 以确认恢复操作。", "error")
            return redirect(url_for("backup_page"))
        try:
            manifest = backup_mod.stage_restore(blob)
        except backup_mod.BackupError as exc:
            db.audit("backup_restore_stage", username=session["admin"], ip=_client_ip(),
                     detail=f"备份校验失败：{exc}", success=False)
            flash(f"备份文件校验失败：{exc}", "error")
            return redirect(url_for("backup_page"))
        db.audit("backup_restore_stage", username=session["admin"], ip=_client_ip(),
                 detail=(f"已暂存恢复包（备份时间 {manifest.get('created_at', '')}，"
                         f"程序 {manifest.get('app_version', '')}），待服务重启后生效"))
        flash("备份已通过校验并暂存。重启服务后生效（会自动备份当前数据到回滚目录）。", "success")
        return redirect(url_for("backup_page"))

    @app.route("/backup/cancel", methods=["POST"])
    @login_required
    def backup_cancel():
        denied = _owner_only()
        if denied:
            return denied
        from . import backup as backup_mod
        backup_mod.cancel_pending_restore()
        db.audit("backup_cancel", username=session["admin"], ip=_client_ip(),
                 detail="已取消待生效的数据恢复")
        flash("已取消待生效的恢复。", "success")
        return redirect(url_for("backup_page"))

    # ------------------------------------------------ 管理员与角色（1.9.0）
    @app.route("/admins")
    @login_required
    def admins_page():
        denied = _owner_only()
        if denied:
            return denied
        return render_template("admins.html", admins=db.list_admins(),
                               roles=db.ADMIN_ROLES, active="admins")

    @app.route("/admins/create", methods=["POST"])
    @login_required
    def admins_create():
        denied = _owner_only()
        if denied:
            return denied
        username = (request.form.get("username") or "").strip()[:64]
        display_name = (request.form.get("display_name") or "").strip()[:64]
        password = request.form.get("password") or ""
        role = (request.form.get("role") or "auditor").strip()
        if not valid_username(username):
            flash("账号名不合法：3-32 位小写字母开头，可含数字、下划线、点、横线。", "error")
            return redirect(url_for("admins_page"))
        if db.get_admin(username):
            flash("该账号已存在。", "error")
            return redirect(url_for("admins_page"))
        error = check_password_policy(password, max(12, db.get_int_setting("min_password_len", 8)))
        if error:
            flash(error, "error")
            return redirect(url_for("admins_page"))
        admin_id = db.create_admin(username, hash_password(password), display_name, role)
        db.audit("admin_create", username=session["admin"], ip=_client_ip(),
                 detail=f"新建管理员 {username}（{role}），id={admin_id}")
        flash(f"已创建管理员 {username}。", "success")
        return redirect(url_for("admins_page"))

    @app.route("/admins/<int:admin_id>/role", methods=["POST"])
    @login_required
    def admins_role(admin_id: int):
        denied = _owner_only()
        if denied:
            return denied
        target = db.get_admin_by_id(admin_id)
        if not target:
            flash("管理员不存在。", "error")
            return redirect(url_for("admins_page"))
        role = (request.form.get("role") or "").strip()
        if role not in db.ADMIN_ROLES:
            flash("角色不合法。", "error")
            return redirect(url_for("admins_page"))
        if target.get("role") == "owner" and role != "owner" and db.count_owners(exclude_id=admin_id) == 0:
            flash("必须至少保留一个拥有者，不能降级最后一个拥有者。", "error")
            return redirect(url_for("admins_page"))
        db.update_admin_role(admin_id, role)
        db.audit("admin_role", username=session["admin"], ip=_client_ip(),
                 detail=f"管理员 {target['username']} 角色 {target.get('role')} → {role}")
        flash("角色已更新，立即生效。", "success")
        return redirect(url_for("admins_page"))

    @app.route("/admins/<int:admin_id>/password", methods=["POST"])
    @login_required
    def admins_reset_password(admin_id: int):
        denied = _owner_only()
        if denied:
            return denied
        target = db.get_admin_by_id(admin_id)
        if not target:
            flash("管理员不存在。", "error")
            return redirect(url_for("admins_page"))
        password = request.form.get("password") or ""
        error = check_password_policy(password, max(12, db.get_int_setting("min_password_len", 8)))
        if error:
            flash(error, "error")
            return redirect(url_for("admins_page"))
        db.update_admin_password(target["username"], hash_password(password))
        db.audit("admin_password_reset", username=session["admin"], ip=_client_ip(),
                 detail=f"重置管理员 {target['username']} 的密码")
        flash(f"已重置 {target['username']} 的密码，其旧会话立即失效。", "success")
        return redirect(url_for("admins_page"))

    @app.route("/admins/<int:admin_id>/delete", methods=["POST"])
    @login_required
    def admins_delete(admin_id: int):
        denied = _owner_only()
        if denied:
            return denied
        target = db.get_admin_by_id(admin_id)
        if not target:
            flash("管理员不存在。", "error")
            return redirect(url_for("admins_page"))
        if target["username"] == session["admin"]:
            flash("不能删除当前登录的账号。", "error")
            return redirect(url_for("admins_page"))
        if target.get("role") == "owner" and db.count_owners(exclude_id=admin_id) == 0:
            flash("必须至少保留一个拥有者，不能删除最后一个拥有者。", "error")
            return redirect(url_for("admins_page"))
        db.delete_admin(admin_id)
        db.audit("admin_delete", username=session["admin"], ip=_client_ip(),
                 detail=f"删除管理员 {target['username']}（{target.get('role')}）")
        flash(f"已删除管理员 {target['username']}。", "success")
        return redirect(url_for("admins_page"))

    # ------------------------------------------------------------ 日志
    def _clean_date(value: str | None) -> str:
        text = (value or "").strip()
        if not text:
            return ""
        try:
            datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            return ""
        return text

    def _log_filters() -> dict[str, Any]:
        return {
            "event": (request.args.get("event") or "").strip(),
            "username": (request.args.get("username") or "").strip(),
            "only_failed": request.args.get("failed") == "1",
            "ip": (request.args.get("ip") or "").strip()[:64],
            "path": (request.args.get("path") or "").strip()[:128],
            "date_from": _clean_date(request.args.get("date_from")),
            "date_to": _clean_date(request.args.get("date_to")),
        }

    @app.route("/logs")
    @login_required
    def logs():
        """1.9.5：改为按 id 游标翻页，百万级日志深翻页不再随页码变慢。"""
        filters = _log_filters()
        before_id = max(0, _form_int("before_id", 0, request.args))
        after_id = max(0, _form_int("after_id", 0, request.args))
        items, has_more = db.list_logs_cursor(limit=PAGE_SIZE, before_id=before_id,
                                              after_id=after_id, **filters)
        total = db.count_logs(**filters)
        return render_template("logs.html", logs=items, total=total, has_more=has_more,
                               has_newer=after_id > 0,
                               newest_id=(int(items[0]["id"]) if items else 0),
                               oldest_id=(int(items[-1]["id"]) if items else 0),
                               cursor_mode=(before_id > 0 or after_id > 0),
                               **filters, active="logs")

    @app.route("/logs/export.csv")
    @login_required
    def logs_export():
        """1.9.5：按筛选条件流式导出全部记录（原实现只导前 5000 条）。"""
        filters = _log_filters()
        total = db.count_logs(**filters)

        def _stream():
            buf = io.StringIO()
            writer = csv.writer(buf)
            yield "\ufeff"
            writer.writerow(["时间", "事件", "账号", "来源IP", "路径", "详情", "结果"])
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate()
            for item in db.iter_logs(batch_size=2000, ascending=True, **filters):
                writer.writerow([csv_safe(item["ts"]), csv_safe(item["event"]),
                                 csv_safe(item["username"]), csv_safe(item["ip"]),
                                 csv_safe(item["path"]), csv_safe(item["detail"]),
                                 "成功" if item["success"] else "失败"])
                if buf.tell() > 32768:
                    yield buf.getvalue()
                    buf.seek(0)
                    buf.truncate()
            tail = buf.getvalue()
            if tail:
                yield tail

        headers = attachment_header(f"SFTP审计日志-{total}条.csv", "sftp-audit-logs.csv")
        headers["X-Audit-Rows"] = str(total)
        return Response(_stream(), mimetype="text/csv; charset=utf-8", headers=headers)

    @app.route("/logs/prune", methods=["POST"])
    @login_required
    def logs_prune():
        days = db.get_int_setting("log_retention_days", 90)
        removed = db.prune_logs(days)
        flash(f"已清理 {removed} 条超过 {days} 天的日志。", "success")
        return redirect(url_for("logs"))

    @app.route("/logs/clear", methods=["POST"])
    @login_required
    def logs_clear():
        total = db.clear_audit_logs()
        db.audit("log_clear", username=session["admin"], ip=_client_ip(),
                 detail=f"手动清空审计日志 {total} 条")
        flash(f"已清空 {total} 条审计日志（本次清空操作本身已记入新的日志）。", "success")
        return redirect(url_for("logs"))

    @app.route("/logs/geo-allow", methods=["POST"])
    @login_required
    def logs_geo_allow():
        """1.9.3：审计日志里的 geo_block 行一键把来源加入服务级白名单。"""
        ip = (request.form.get("ip") or "").strip()
        scope = (request.form.get("scope") or "ip").strip().lower()
        back = request.form.get("next") or url_for("logs")
        if not back.startswith("/") or back.startswith("//"):
            back = url_for("logs")
        # 容忍粘贴成 1.2.3.4/32 这种写法，统一取网络地址再处理
        if "/" in ip:
            try:
                ip = str(ipaddress.ip_network(ip, strict=False).network_address)
            except ValueError:
                pass

        def _fail(msg):
            db.audit("settings_update", username=session["admin"], ip=_client_ip(),
                     detail=f"审计日志加入来源白名单失败：{ip} — {msg}"[:400], success=False)
            flash(msg, "error")
            return redirect(back)

        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return _fail(f"「{ip}」不是有效的 IP 地址，未做任何修改。")
        if addr.version != 4:
            flash("IPv6 来源目前不参与地域过滤，本来就会被放行，不需要加入白名单。", "info")
            return redirect(back)
        if geo.is_local(addr):
            flash(f"{ip} 是内网 / 回环 / 链路本地地址，本来就不受地域限制影响，"
                  "不需要加入白名单。", "info")
            return redirect(back)
        mode = policy.net()["geo_mode"]
        if mode == "off":
            flash("地域限制当前是关闭的（off），所有来源都放行，不需要加入白名单。", "info")
            return redirect(back)

        if scope == "cidr24":
            entry = str(ipaddress.ip_network(f"{ip}/24", strict=False))
        elif scope == "ip":
            entry = f"{ip}/32"
        else:
            return _fail(f"未知的添加范围「{scope}」，未做任何修改。")

        note = (f"从审计日志加入 {datetime.now():%Y-%m-%d %H:%M} "
                f"（操作人 {session['admin']}）")
        res = geo.add_entry(entry, note=note)
        if not res["ok"]:
            return _fail(f"白名单写入失败：{res['error']}，未做任何修改。")
        if not res["added"]:
            db.audit("settings_update", username=session["admin"], ip=_client_ip(),
                     detail=f"审计日志加入来源白名单未变更：{entry} 已被 {res['existing']} 覆盖")
            flash(f"{entry} 已被现有条目 {res['existing']} 覆盖，没有重复写入"
                  f"（当前共 {res['count']} 条）。", "info")
            return redirect(back)
        db.audit("settings_update", username=session["admin"], ip=_client_ip(),
                 detail=f"从审计日志加入来源白名单：{entry}（共 {res['count']} 条，即时生效）")
        flash(f"已把 {entry} 加入来源白名单，共 {res['count']} 条，立即生效。"
              f"提示：固定 IP 变了以后需要重新加入，长期使用建议按网段添加。", "success")
        return redirect(back)

    @app.route("/logs/verify", methods=["POST"])
    @login_required
    def logs_verify():
        result = db.verify_audit_chain()
        if result.get("ok"):
            flash(f"审计哈希链校验通过，共校验 {result.get('checked', 0)} 条。", "success")
        else:
            flash(f"审计链在记录 #{result.get('bad_id')} 处校验失败，可能存在篡改。", "error")
        return redirect(url_for("logs"))

    ARCHIVE_HEADER = ["时间", "事件", "账号", "来源IP", "路径", "详情", "结果", "行哈希"]
    archive_state: dict[str, Any] = {"state": "idle"}
    archive_lock = threading.Lock()

    def _archive_chunk(buf: io.StringIO) -> bytes:
        data = buf.getvalue().encode("utf-8")
        buf.seek(0)
        buf.truncate()
        return data

    def _run_archive(job: dict[str, Any], total: int, archive_dir: Path, base: str,
                     part_rows: int, actor: str, filters: dict[str, Any]) -> None:
        parts = 1 if part_rows <= 0 else max(1, (total + part_rows - 1) // part_rows)
        done = 0
        files: list[str] = []
        fh = None
        buf = io.StringIO()
        writer = csv.writer(buf)
        written_in_part = 0

        def _open_part(index: int) -> tuple[Any, str]:
            name = (f"{base}.csv.gz" if parts == 1
                    else f"{base}.part{index:02d}of{parts:02d}.csv.gz")
            target = archive_dir / name
            handle = _HashingWriter(gzip.open(target, "wb"))
            head = io.StringIO()
            csv.writer(head).writerow(ARCHIVE_HEADER)
            handle.write(("\ufeff" + head.getvalue()).encode("utf-8"))
            return handle, name

        def _close_part(handle, name: str) -> None:
            handle.write(_archive_chunk(buf))
            handle.close()
            # gzip 的尾部校验字节由压缩器在 close 时写出，不经过 _HashingWriter，
            # 所以校验值必须读回成品文件再算，保证和 .sha256 旁文件严格对应。
            digest = hashlib.sha256()
            with open(archive_dir / name, "rb") as fh_in:
                for chunk in iter(lambda: fh_in.read(1 << 20), b""):
                    digest.update(chunk)
            (archive_dir / (name + ".sha256")).write_text(
                f"{digest.hexdigest()}  {name}\n", encoding="utf-8")
            files.append(name)
            job["files"] = list(files)

        try:
            part_index = 1
            fh, part_name = _open_part(part_index)
            for item in db.iter_logs(batch_size=1000, ascending=True, **filters):
                writer.writerow([csv_safe(item["ts"]), csv_safe(item["event"]),
                                 csv_safe(item["username"]), csv_safe(item["ip"]),
                                 csv_safe(item["path"]), csv_safe(item["detail"]),
                                 "成功" if item["success"] else "失败",
                                 csv_safe(item.get("row_hash", ""))])
                done += 1
                written_in_part += 1
                job["done"] = done
                if buf.tell() > 32768:
                    fh.write(_archive_chunk(buf))
                if part_rows > 0 and written_in_part >= part_rows and done < total:
                    _close_part(fh, part_name)
                    part_index += 1
                    written_in_part = 0
                    fh, part_name = _open_part(part_index)
            _close_part(fh, part_name)
            fh = None
            job["state"] = "done"
            job["finished"] = f"{datetime.now():%Y-%m-%d %H:%M:%S}"
            db.audit("log_archive", username=actor,
                     detail=(f"归档 {done}/{total} 条日志到 {archive_dir}"
                             f"（{len(files)} 个文件，sha256 已写入 .sha256 旁文件）"))
        except Exception as exc:  # noqa: BLE001
            if fh is not None:
                try:
                    fh.close()
                except Exception:  # noqa: BLE001
                    pass
            job["state"] = "error"
            job["error"] = f"{type(exc).__name__}: {exc}"[:200]
            job["finished"] = f"{datetime.now():%Y-%m-%d %H:%M:%S}"
            try:
                db.audit("log_archive", username=actor, success=False,
                         detail=f"归档失败（已写入 {done}/{total} 条）：{job['error']}")
            except Exception:  # noqa: BLE001
                pass

    @app.route("/logs/archive", methods=["POST"])
    @login_required
    def logs_archive():
        """1.9.5：后台线程流式归档，可按日期范围、可分卷，结束写 sha256 并留痕。"""
        with archive_lock:
            running = archive_state.get("state") == "running"
        if running:
            flash("上一次归档仍在进行，请等它完成后再发起。", "info")
            return redirect(url_for("logs"))
        date_from = _clean_date(request.form.get("date_from"))
        date_to = _clean_date(request.form.get("date_to"))
        part_rows = max(0, _form_int("part_rows", 0))
        if 0 < part_rows < 100:
            part_rows = 100
        filters = {"date_from": date_from, "date_to": date_to}
        total = db.count_logs(**filters)
        if total <= 0:
            flash("当前范围内没有可归档的日志（0 条），未生成文件。", "info")
            return redirect(url_for("logs"))
        archive_dir = DATA_DIR / (db.get_setting("log_archive_dir", "archive") or "archive")
        archive_dir.mkdir(parents=True, exist_ok=True)
        base = f"sftp-audit-{datetime.now():%Y%m%d-%H%M%S}"
        job = {"state": "running", "total": total, "done": 0, "files": [],
               "base": base, "dir": str(archive_dir),
               "started": f"{datetime.now():%Y-%m-%d %H:%M:%S}", "error": "",
               "parts": 1 if part_rows <= 0 else max(1, (total + part_rows - 1) // part_rows)}
        with archive_lock:
            archive_state.clear()
            archive_state.update(job)
        actor = session["admin"]
        threading.Thread(target=_run_archive, name="audit-archive", daemon=True,
                         args=(archive_state, total, archive_dir, base, part_rows, actor,
                               filters)).start()
        db.audit("log_archive_start", username=actor, ip=_client_ip(),
                 detail=(f"开始归档 {total} 条日志"
                         f"（{job['parts']} 个文件，范围 {date_from or '最早'}~{date_to or '最新'}）"))
        flash(f"已开始后台归档 {total} 条日志（{job['parts']} 个文件），进度见下方提示。", "success")
        return redirect(url_for("logs"))

    @app.route("/logs/archive/status")
    @login_required
    def logs_archive_status():
        with archive_lock:
            job = dict(archive_state)
        job["percent"] = (round(job.get("done", 0) * 100.0 / job["total"], 1)
                          if job.get("total") else 0)
        return jsonify(job)

    # ------------------------------------------------------------ 设置
    @app.route("/maintenance/run", methods=["POST"])
    @login_required
    def maintenance_run():
        """1.9.6：手动触发一轮维护（回收站清理 / 日志保留 / 自动备份 / 磁盘检查）。"""
        if runtime is None:
            flash("当前运行方式不支持手动维护。", "error")
            return redirect(url_for("settings"))
        result = runtime.maintenance.run_now(timeout=60)
        if not result:
            flash("维护任务执行超时，请查看服务日志。", "error")
            return redirect(url_for("settings"))
        failed = [name for name, item in result.items() if not item["ok"]]
        summary = "；".join(f"{name}: {item['result'] or item['error']}"
                           for name, item in result.items())
        db.audit("maintenance_run", username=session["admin"], ip=_client_ip(),
                 detail=("手动执行维护 " + summary)[:400], success=not failed)
        if failed:
            flash(f"维护完成，但 {len(failed)} 项失败：{summary}", "error")
        else:
            flash(f"维护完成：{summary}", "success")
        return redirect(url_for("settings"))

    @app.route("/settings", methods=["GET", "POST"])
    @login_required
    def settings():
        if request.method == "POST":
            errors = []
            sftp_port = _form_int("sftp_port", 2222)
            if not (1 <= sftp_port <= 65535):
                errors.append("SFTP 端口需在 1-65535 之间。")
            max_tries = _form_int("max_auth_tries", 3)
            ban_threshold = _form_int("ban_threshold", 5)
            ban_minutes = _form_int("ban_minutes", 15)
            ban_escalate = "1" if request.form.get("ban_escalate") else "0"
            firewall_auto_block = "1" if request.form.get("firewall_auto_block") else "0"
            max_preauth_ip = _form_int("max_preauth_per_ip", 8)
            max_preauth_global = _form_int("max_preauth_global", 64)
            max_new_conn = _form_int("max_new_conn_per_min", 60)
            max_channels = _form_int("max_channels_per_conn", 4)
            auth_timeout = _form_int("auth_timeout_sec", 10)
            max_threads = _form_int("max_server_threads", 128)
            acct_threshold = _form_int("account_lock_threshold", 8)
            acct_minutes = _form_int("account_lock_minutes", 15)
            acct_scope = (request.form.get("account_lock_scope") or "account_ip").strip()
            if acct_scope not in {"account_ip", "account"}:
                acct_scope = "account_ip"
            bulk_threshold = _form_int("bulk_op_threshold", 50)
            bulk_window = _form_int("bulk_op_window_sec", 600)
            log_connect = (request.form.get("log_connect") or "summary").strip().lower()
            if log_connect not in {"off", "summary", "all"}:
                log_connect = "summary"
            geo_mode = (request.form.get("geo_mode") or "off").strip().lower()
            if geo_mode not in {"off", "cn", "ip"}:
                geo_mode = "off"
            geo_log_policy = (request.form.get("geo_log_policy") or "summary").strip().lower()
            if geo_log_policy not in {"off", "summary", "all"}:
                geo_log_policy = "summary"
            web_ban_threshold = _form_int("web_ban_threshold", 5)
            web_ban_minutes = _form_int("web_ban_minutes", 10)
            web_acct_threshold = _form_int("web_account_lock_threshold", 5)
            web_acct_minutes = _form_int("web_account_lock_minutes", 10)
            idle_timeout = _form_int("idle_timeout", 900)
            max_sessions = _form_int("max_sessions_per_user", 3)
            max_sessions_global = max(0, _form_int("max_sessions_global", 0))
            upload_limit = _form_int("upload_limit_mb", 10240)
            min_password = _form_int("min_password_len", 8)
            retention = _form_int("log_retention_days", 90)
            sftp_host = (request.form.get("sftp_host") or "0.0.0.0").strip()
            ftp_host = (request.form.get("ftp_host") or "0.0.0.0").strip()
            ftp_port = _form_int("ftp_port", 21)
            ftp_plain = "1" if request.form.get("ftp_plain_enabled") else "0"
            ftp_passive_start = _form_int("ftp_passive_start", 30000)
            ftp_passive_end = _form_int("ftp_passive_end", 30009)
            ftp_masq = (request.form.get("ftp_masquerade_address") or "").strip()[:100]
            ftp_max_conn = _form_int("ftp_max_conn", 200)
            ftp_max_conn_per_ip = _form_int("ftp_max_conn_per_ip", 10)
            web_host = (request.form.get("web_host") or "127.0.0.1").strip()
            web_port = _form_int("web_port", 8080)
            web_https = "1" if request.form.get("web_https") else "0"
            web_allowed = (request.form.get("web_allowed_ips") or "").strip()[:500]
            alert_webhook = (request.form.get("alert_webhook_url") or "").strip()[:500]
            alert_secret = (request.form.get("alert_webhook_secret") or "").strip()[:200]
            smtp_host = (request.form.get("alert_smtp_host") or "").strip()[:200]
            smtp_to = (request.form.get("alert_smtp_to") or "").strip()[:200]
            smtp_user = (request.form.get("alert_smtp_user") or "").strip()[:200]
            smtp_password = (request.form.get("alert_smtp_password") or "")[:200]
            smtp_port = _form_int("alert_smtp_port", 587)
            smtp_tls = (request.form.get("alert_smtp_tls") or "starttls").strip().lower()
            if smtp_tls not in {"starttls", "ssl", "none"}:
                smtp_tls = "starttls"
            alert_interval = _form_int("alert_min_interval", 300)
            recycle_enabled = "1" if request.form.get("recycle_enabled") else "0"
            recycle_days = _form_int("recycle_retention_days", 30)
            recycle_max = _form_int("recycle_single_max_mb", 2048)
            # 1.9.14（审查意见 #38）：未完成上传记录的保留天数与是否连残留文件一起删
            pending_keep_days = _form_int("pending_keep_days", 7)
            pending_auto_delete = "1" if request.form.get("pending_auto_delete") else "0"
            version_backup = "1" if request.form.get("version_backup") else "0"
            version_keep = _form_int("version_keep", 10)
            version_strict = "1" if request.form.get("version_strict") else "0"
            # 1.9.6：磁盘保护阈值与每日自动备份
            min_free_mb = _form_int("min_free_mb", 2048)
            auto_backup_enabled = "1" if request.form.get("auto_backup_enabled") else "0"
            auto_backup_hour = _form_int("auto_backup_hour", 3)
            auto_backup_keep = _form_int("auto_backup_keep", 7)
            auto_backup_dir = (request.form.get("auto_backup_dir") or "backups").strip()[:40]
            upload_scan = "1" if request.form.get("upload_scan") else "0"
            upload_action = (request.form.get("upload_scan_action") or "quarantine").strip()
            brand_product = (request.form.get("brand_product") or APP_NAME).strip()[:40] or APP_NAME
            brand_company = (request.form.get("brand_company") or "").strip()[:40]
            brand_tagline = (request.form.get("brand_tagline") or "").strip()[:60]
            brand_kicker = (request.form.get("brand_kicker") or "").strip()[:60]
            if web_allowed:
                for token in re.split(r"[,;\s]+", web_allowed):
                    token = token.strip()
                    if not token:
                        continue
                    try:
                        ipaddress.ip_network(token, strict=False)
                    except ValueError:
                        errors.append(f"管理台白名单格式不正确：{token}")
            if web_host not in {"127.0.0.1", "0.0.0.0", "::1"}:
                errors.append("管理台监听地址只能是 127.0.0.1、::1 或 0.0.0.0。")
            if not (1 <= web_port <= 65535):
                errors.append("管理台端口需在 1-65535 之间。")
            if max_tries < 1 or max_tries > 10:
                errors.append("认证尝试次数需在 1-10 之间。")
            for label, value, low, high in [
                ("单 IP 未认证并发", max_preauth_ip, 1, 50),
                ("全局未认证并发", max_preauth_global, 1, 1000),
                ("单 IP 每分钟新连接", max_new_conn, 1, 600),
                ("单连接通道上限", max_channels, 1, 64),
                ("认证超时", auth_timeout, 3, 120),
                ("TCP 线程上限", max_threads, 16, 1024),
                ("SMTP 端口", smtp_port, 1, 65535),
                ("告警抑制间隔", alert_interval, 30, 86400),
                ("回收站保留天数", recycle_days, 1, 3650),
                ("回收站单文件上限", recycle_max, 0, 102400),
                ("未完成上传保留天数", pending_keep_days, 1, 365),
                ("版本保留份数", version_keep, 1, 100),
                ("磁盘保护阈值", min_free_mb, 0, 1048576),
                ("自动备份小时", auto_backup_hour, 0, 23),
                ("自动备份保留份数", auto_backup_keep, 1, 365),
                ("FTP 端口", ftp_port, 1, 65535),
                ("FTP 被动起始端口", ftp_passive_start, 1024, 65535),
                ("FTP 被动结束端口", ftp_passive_end, 1024, 65535),
                ("FTP 连接总数上限", ftp_max_conn, 1, 2048),
                ("FTP 单 IP 连接上限", ftp_max_conn_per_ip, 0, 512),
            ]:
                if value < low or value > high:
                    errors.append(f"{label}需在 {low}-{high} 之间。")
            if ftp_passive_start > ftp_passive_end:
                errors.append("FTP 被动端口起始值不能大于结束值。")
            elif ftp_passive_end - ftp_passive_start + 1 > 200:
                errors.append("FTP 被动端口范围建议不超过 200 个，当前过多。")
            for label, value in [("FTP 监听地址", ftp_host), ("FTP 外网映射地址", ftp_masq)]:
                if value and value not in {"0.0.0.0"}:
                    try:
                        ipaddress.ip_address(value)
                    except ValueError:
                        errors.append(f"{label}需填写合法的 IP 地址，例如 0.0.0.0 或 192.168.0.111。")
            if ban_threshold < 1:
                errors.append("封禁阈值至少为 1。")
            if acct_threshold < 1:
                errors.append("账号锁定阈值至少为 1。")
            if bulk_threshold < 1 or bulk_threshold > 10000:
                errors.append("批量操作告警阈值需在 1-10000 之间。")
            if bulk_window < 60 or bulk_window > 86400:
                errors.append("批量操作统计窗口需在 60-86400 秒之间。")
            if min_password < 6:
                errors.append("最小密码长度至少 6 位。")
            for label, value in [("管理台 IP 封禁阈值", web_ban_threshold),
                                 ("管理台账号锁定阈值", web_acct_threshold)]:
                if value < 1 or value > 100:
                    errors.append(f"{label}需在 1-100 之间。")
            for label, value in [("管理台 IP 封禁时长", web_ban_minutes),
                                 ("管理台账号锁定时长", web_acct_minutes)]:
                if value < 1 or value > 1440:
                    errors.append(f"{label}需在 1-1440 分钟之间。")
            for label, value in [("空闲超时", idle_timeout), ("并发上限", max_sessions),
                                 ("全站并发上限", max_sessions_global),
                                 ("上传上限", upload_limit), ("日志保留", retention)]:
                if value < 0:
                    errors.append(f"{label}不能为负数。")
            if max_sessions_global > 1000:
                errors.append("全站并发上限需在 0-1000 之间（0 表示不限）。")
            if errors:
                for err in errors:
                    flash(err, "error")
                return redirect(url_for("settings"))
            old_values = db.get_settings()
            saved = {
                "sftp_host": sftp_host, "sftp_port": str(sftp_port),
                "ftp_host": ftp_host, "ftp_port": str(ftp_port),
                "ftp_plain_enabled": ftp_plain,
                "ftp_passive_start": str(ftp_passive_start),
                "ftp_passive_end": str(ftp_passive_end),
                "ftp_masquerade_address": ftp_masq,
                "ftp_max_conn": str(ftp_max_conn),
                "ftp_max_conn_per_ip": str(ftp_max_conn_per_ip),
                "max_auth_tries": str(max_tries), "ban_threshold": str(ban_threshold),
                "ban_minutes": str(ban_minutes), "ban_escalate": ban_escalate,
                "firewall_auto_block": firewall_auto_block,
                "max_preauth_per_ip": str(max_preauth_ip),
                "max_preauth_global": str(max_preauth_global),
                "max_new_conn_per_min": str(max_new_conn),
                "max_channels_per_conn": str(max_channels),
                "auth_timeout_sec": str(auth_timeout),
                "max_server_threads": str(max_threads),
                "account_lock_threshold": str(acct_threshold),
                "account_lock_minutes": str(acct_minutes),
                "account_lock_scope": acct_scope,
                "bulk_op_threshold": str(bulk_threshold),
                "bulk_op_window_sec": str(bulk_window),
                "idle_timeout": str(idle_timeout),
                "web_ban_threshold": str(web_ban_threshold),
                "web_ban_minutes": str(web_ban_minutes),
                "web_account_lock_threshold": str(web_acct_threshold),
                "web_account_lock_minutes": str(web_acct_minutes),
                "max_sessions_per_user": str(max_sessions),
                "max_sessions_global": str(max_sessions_global),
                "upload_limit_mb": str(upload_limit), "min_password_len": str(min_password),
                "log_retention_days": str(retention),
                "web_host": web_host, "web_port": str(web_port),
                "web_https": web_https, "web_allowed_ips": web_allowed,
                "alert_webhook_url": alert_webhook, "alert_webhook_secret": alert_secret,
                "alert_smtp_host": smtp_host, "alert_smtp_to": smtp_to,
                "alert_smtp_user": smtp_user, "alert_smtp_password": smtp_password,
                "alert_smtp_port": str(smtp_port), "alert_smtp_tls": smtp_tls,
                "alert_min_interval": str(alert_interval),
                "recycle_enabled": recycle_enabled,
                "recycle_retention_days": str(recycle_days),
                "recycle_single_max_mb": str(recycle_max),
                "pending_keep_days": str(pending_keep_days),
                "pending_auto_delete": pending_auto_delete,
                "version_backup": version_backup, "version_keep": str(version_keep),
                "version_strict": version_strict,
                "min_free_mb": str(min_free_mb),
                "auto_backup_enabled": auto_backup_enabled,
                "auto_backup_hour": str(auto_backup_hour),
                "auto_backup_keep": str(auto_backup_keep),
                "auto_backup_dir": auto_backup_dir or "backups",
                "upload_scan": upload_scan, "upload_scan_action": upload_action,
                "log_connect": log_connect, "geo_mode": geo_mode,
                "geo_log_policy": geo_log_policy,
                "brand_product": brand_product, "brand_company": brand_company,
                "brand_tagline": brand_tagline, "brand_kicker": brand_kicker,
            }
            db.set_settings(saved)
            policy.reset()
            geo.get_filter().reload(force=True)
            db.audit("settings_update", username=session["admin"], detail="修改系统设置")
            # 1.9.17（审查意见 #55）：保存后先说清哪些立即生效、哪些要重启哪个服务。
            change_note = settings_meta.describe_changes(old_values, saved)
            if change_note:
                restart_targets = settings_meta.restart_targets(old_values, saved)
                flash(change_note, "warning" if restart_targets else "info")
                if restart_targets:
                    db.audit("settings_update", username=session["admin"],
                             detail="需重启服务才生效：" + "/".join(restart_targets))
            if geo_mode == "ip" and geo.get_filter().describe()["extra_ranges"] == 0:
                db.audit("settings_update", username=session["admin"],
                         detail="来源地域限制为「仅允许白名单 IP」，但服务级白名单为空，"
                                "所有公网来源都会被拒绝", success=False)
                flash("注意：来源地域限制已设为「仅允许白名单 IP」，但来源白名单是空的，"
                      "SFTP/FTP 的所有公网来源都会被拒绝；请到页面底部「来源白名单 geo_allow.txt」填写后保存。",
                      "error")
            if web_host == "0.0.0.0":
                remote = ",".join(token.strip() for token in re.split(r"[,;\s]+", web_allowed)
                                  if token.strip())
                ok, msg = firewall.enable_management_rule(web_port, remote)
                if not ok:
                    flash(f"设置已保存，但管理台防火墙规则添加失败：{msg or '未知错误'}。"
                          f"请点「开放局域网访问」重试，或手动放行 TCP {web_port}。", "error")
            else:
                firewall.remove_management_rule()
            web_changed = (old_values.get("web_host") != web_host
                           or old_values.get("web_port") != str(web_port)
                           or old_values.get("web_https") != web_https)
            if web_changed and runtime is not None:
                runtime.restart_web_async()
            ftp_changed = any(old_values.get(key) != new_value for key, new_value in {
                "ftp_host": ftp_host, "ftp_port": str(ftp_port),
                "ftp_plain_enabled": ftp_plain,
                "ftp_passive_start": str(ftp_passive_start),
                "ftp_passive_end": str(ftp_passive_end),
                "ftp_masquerade_address": ftp_masq,
                "ftp_max_conn": str(ftp_max_conn),
                "ftp_max_conn_per_ip": str(ftp_max_conn_per_ip),
            }.items())
            if ftp_changed and ftp_app.is_running():
                ftp_app.stop()
                ftp_app.start()
                flash("设置已保存，FTP 服务已按新参数重启。", "success")
            elif web_changed:
                flash("设置已保存；管理台监听正在重启，约 2 秒后生效。", "success")
            elif request.form.get("restart_sftp") and sftp_app.is_running():
                sftp_app.stop()
                sftp_app.start()
                flash("设置已保存，SFTP 服务已重启。", "success")
            elif ftp_changed:
                flash("设置已保存；FTP 服务当前未运行，下次启动时生效。", "success")
            else:
                flash("设置已保存；SFTP 端口/绑定地址的变更需重启 SFTP 服务后生效。", "success")
            return redirect(url_for("settings"))
        values = db.get_settings()
        check_ip = (request.args.get("check_ip") or "").strip()[:64]
        geo_check = None
        if check_ip:
            geo_check = {
                "input": check_ip,
                "mode": (values.get("geo_mode") or "off"),
                "cn": geo.explain(check_ip, "cn"),
                "ip": geo.explain(check_ip, "ip"),
                "now": geo.explain(check_ip, values.get("geo_mode") or "off"),
            }
        return render_template("settings.html", s=values, status=sftp_app.status(),
                               ftp=ftp_app.status(), active="settings",
                               geo_info=geo.get_filter().describe(),
                               geo_allow_text=geo.read_extra_text(),
                               geo_check=geo_check,
                               cert_info=(runtime.certificate_info() if runtime is not None
                                          else {"exists": False, "warning": ""}),
                               maintenance=(runtime.maintenance_status() if runtime is not None
                                            else {"running": False, "tasks": {}}),
                               auto_backups=autobackup.list_backups(),
                               auto_backup_dir=str(autobackup.backup_dir()),
                               min_free_mb=diskguard.threshold_bytes() // 1024 ** 2)

    @app.route("/settings/geo-allow", methods=["POST"])
    @login_required
    def settings_geo_allow():
        """1.9.1：在线编辑服务级来源白名单 geo_allow.txt。"""
        text = (request.form.get("geo_allow_text") or "")[:20000]
        result = geo.write_extra(text)
        if not result["ok"]:
            db.audit("settings_update", username=session["admin"], ip=_client_ip(),
                     detail="来源白名单保存失败：" + "；".join(result["errors"])[:400],
                     success=False)
            flash("白名单未保存，请先修正：" + "；".join(result["errors"][:3]), "error")
            return redirect(url_for("settings") + "#geo")
        db.audit("settings_update", username=session["admin"], ip=_client_ip(),
                 detail=f"更新服务级来源白名单：{result['count']} 条（即时生效）")
        flash(f"来源白名单已保存，共 {result['count']} 条，立即生效（无需重启）。", "success")
        return redirect(url_for("settings") + "#geo")

    @app.route("/settings/test-alert", methods=["POST"])
    @login_required
    def settings_test_alert():
        ok, msg = alerts.test_alert()
        db.audit("settings_update", username=session["admin"],
                 detail=f"测试告警：{msg}", success=ok)
        flash(msg, "success" if ok else "error")
        return redirect(url_for("settings"))

    @app.route("/settings/lan-access", methods=["POST"])
    @login_required
    def settings_lan_access():
        action = (request.form.get("action") or "").strip()
        port = db.get_int_setting("web_port", 8080)
        if action == "enable":
            allowed = db.get_setting("web_allowed_ips", "")
            remote = ",".join(token.strip() for token in re.split(r"[,;\s]+", allowed)
                              if token.strip())
            ok, msg = firewall.enable_management_rule(port, remote)
            if not ok:
                db.audit("settings_update", username=session["admin"],
                         detail=f"开放管理台失败：防火墙规则添加失败（TCP {port}）", ok=False)
                flash(f"防火墙规则添加失败：{msg or '未知错误'}。"
                      f"请确认服务以 LocalSystem 运行，或手动放行 TCP {port}。", "error")
                return redirect(url_for("settings"))
            db.set_settings({"web_host": "0.0.0.0"})
            db.audit("settings_update", username=session["admin"],
                     detail=f"开放管理台局域网访问 0.0.0.0:{port}，已添加防火墙规则")
            flash(f"已开放局域网访问 0.0.0.0:{port}，防火墙已放行；管理台正在重启，约 2 秒后生效。", "success")
        elif action == "disable":
            firewall.remove_management_rule()
            db.set_settings({"web_host": "127.0.0.1"})
            db.audit("settings_update", username=session["admin"],
                     detail="恢复管理台仅本机访问，已删除管理台防火墙规则")
            flash("已恢复仅本机访问 127.0.0.1；管理台正在重启，约 2 秒后生效。", "success")
        else:
            flash("无效的管理台访问操作。", "error")
            return redirect(url_for("settings"))
        if runtime is not None:
            runtime.restart_web_async()
        return redirect(url_for("settings"))

    @app.route("/settings/regenerate-hostkey", methods=["POST"])
    @login_required
    def regenerate_hostkey():
        from .config import HOST_KEY_PATH
        try:
            sftp_app.stop()
            if HOST_KEY_PATH.exists():
                backup = HOST_KEY_PATH.with_suffix(".bak")
                shutil.copy2(HOST_KEY_PATH, backup)
                HOST_KEY_PATH.unlink()
            sftp_app.load_host_key()
            ok, msg = sftp_app.start()
            db.audit("hostkey_regenerate", username=session["admin"], detail="重新生成主机密钥")
            flash("主机密钥已重新生成，客户端首次连接需重新确认指纹。" if ok else msg,
                  "success" if ok else "error")
        except Exception as exc:
            flash(f"重新生成失败：{exc}", "error")
        return redirect(url_for("settings"))

    @app.route("/account/password", methods=["GET", "POST"])
    @login_required
    def change_password():
        if request.method == "POST":
            current = request.form.get("current") or ""
            new = request.form.get("new") or ""
            confirm = request.form.get("confirm") or ""
            admin = db.get_admin(session["admin"])
            if not admin or not verify_password(current, admin["password_hash"]):
                flash("当前密码不正确。", "error")
            elif new != confirm:
                flash("两次输入的新密码不一致。", "error")
            else:
                policy = admin_password_error(new, session["admin"])
                if policy:
                    flash(policy, "error")
                elif verify_password(new, admin["password_hash"]):
                    flash("新密码不能与当前密码相同。", "error")
                else:
                    db.update_admin_password(session["admin"], hash_password(new))
                    db.audit("admin_password", username=session["admin"], detail="修改管理员密码")
                    session.clear()
                    flash("管理员密码已修改，请使用新密码重新登录。", "success")
                    return redirect(url_for("login"))
        return render_template("password.html", active="settings")

    @app.route("/account/profile", methods=["GET", "POST"])
    @login_required
    def account_profile():
        admin = db.get_admin(session["admin"])
        if not admin:
            session.clear()
            return redirect(url_for("login"))
        if request.method == "POST":
            current = request.form.get("current_password") or ""
            new_name = (request.form.get("username") or "").strip()[:32]
            display = (request.form.get("display_name") or "").strip()[:32]
            if not verify_password(current, admin["password_hash"]):
                flash("当前密码不正确。", "error")
            elif not valid_username(new_name):
                flash("登录名只能使用字母开头，允许字母、数字、下划线、点和短横线。", "error")
            elif not display:
                flash("显示名不能为空。", "error")
            elif db.get_admin(new_name) and new_name != admin["username"]:
                flash("该登录名已被占用。", "error")
            else:
                old_name = admin["username"]
                db.update_admin_identity(old_name, new_name, display)
                session["admin"] = new_name
                db.audit("admin_identity", username=new_name, ip=_client_ip(),
                         detail=f"管理员登录名 {old_name} → {new_name}，显示名 {display}")
                flash("管理员身份已更新，下次登录请使用新登录名。", "success")
                return redirect(url_for("account_profile"))
        return render_template("admin_profile.html", admin=admin, active="settings")

    @app.route("/account/totp", methods=["GET", "POST"])
    @login_required
    def account_totp():
        admin = db.get_admin(session["admin"])
        if not admin:
            session.clear()
            return redirect(url_for("login"))
        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            code = (request.form.get("code") or "").strip()
            password = request.form.get("password") or ""
            if not verify_password(password, admin["password_hash"]):
                flash("当前密码不正确。", "error")
            elif action == "enable":
                secret = session.get("totp_setup_secret") or ""
                step = verify_totp(secret, code)
                if not secret or step is None:
                    flash("动态口令不正确，请确认手机时间准确后重试。", "error")
                else:
                    recovery = [secrets.token_hex(4) for _ in range(8)]
                    db.update_admin_totp(admin["username"], encrypt_secret(secret), 1,
                                         encrypt_secret(" ".join(recovery)), step)
                    session.pop("totp_setup_secret", None)
                    db.audit("totp_enable", username=admin["username"], ip=_client_ip(),
                             detail="启用 TOTP 双因素")
                    flash("双因素认证已启用，请保存恢复码。", "success")
                    return render_template("admin_totp.html", admin=db.get_admin(admin["username"]),
                                           recovery=recovery, active="settings")
            elif action == "disable":
                step = verify_totp(decrypt_secret(str(admin.get("totp_secret") or "")), code)
                if step is None:
                    flash("动态口令不正确，未关闭双因素。", "error")
                else:
                    db.update_admin_totp(admin["username"], "", 0, "", 0)
                    db.audit("totp_disable", username=admin["username"], ip=_client_ip(),
                             detail="关闭 TOTP 双因素", success=True)
                    flash("双因素认证已关闭。", "success")
                    return redirect(url_for("account_totp"))
        secret = session.get("totp_setup_secret")
        if not secret and not int(admin.get("totp_enabled") or 0):
            secret = generate_totp_secret()
            session["totp_setup_secret"] = secret
        return render_template("admin_totp.html", admin=admin, secret=secret,
                               otpauth=totp_uri(secret, admin["username"]),
                               active="settings")

    # ------------------------------------------------------------ 1.9.9 版本历史
    @app.route("/versions")
    @login_required
    def versions():
        group = (request.args.get("group") or "").strip()
        keyword = (request.args.get("q") or "").strip()
        items = protection.list_versions(group, keyword, 300)
        return render_template("versions.html", items=items, groups=db.list_groups(),
                               group_filter=group, keyword=keyword, active="versions")

    @app.route("/versions/<int:snap_id>/download")
    @login_required
    def version_download(snap_id: int):
        snap = db.get_version_snapshot(snap_id)
        if not snap:
            flash("版本记录不存在。", "error")
            return redirect(url_for("versions"))
        stored = Path(str(snap.get("stored_path") or ""))
        if not stored.is_file():
            flash("快照文件已丢失，无法下载。", "error")
            return redirect(url_for("versions"))
        name = os.path.basename(str(snap.get("vpath") or "")) or f"version-{snap_id}.bak"
        db.audit("version_download", username=session["admin"], path=str(snap.get("vpath") or ""),
                 detail=f"下载版本 #{snap_id}")
        return send_file(str(stored), as_attachment=True,
                         download_name=f"{name}.v{snap_id}.bak")

    @app.route("/versions/<int:snap_id>/restore", methods=["POST"])
    @login_required
    def version_restore(snap_id: int):
        ok, msg = protection.restore_version(snap_id, {"username": session["admin"]})
        flash(msg, "success" if ok else "error")
        return redirect(url_for("versions", group=request.form.get("group", ""),
                                q=request.form.get("q", "")))

    @app.route("/versions/<int:snap_id>/delete", methods=["POST"])
    @login_required
    def version_delete(snap_id: int):
        ok, msg = protection.delete_version(snap_id, {"username": session["admin"]})
        flash(msg, "success" if ok else "error")
        return redirect(url_for("versions", group=request.form.get("group", ""),
                                q=request.form.get("q", "")))

    @app.route("/files/hash", methods=["GET", "POST"])
    @login_required
    def file_hash():
        """按「账号组 + 虚拟路径」算当前文件的 SHA-256，用于和服务端对账。"""
        if request.method == "POST":
            group_id = _form_int("group_id", 0)
            vpath = (request.form.get("vpath") or "").strip()
        else:
            group_id = int(request.args.get("group_id") or 0)
            vpath = (request.args.get("vpath") or "").strip()
        result, error, target = "", "", ""
        if group_id and vpath:
            group = db.get_group(group_id)
            root = str((group or {}).get("root_dir") or "")
            if not root:
                error = "账号组不存在或未配置目录"
            else:
                target = str(Path(root) / vpath.lstrip("/"))
                resolved = Path(target).resolve()
                if Path(root).resolve() not in resolved.parents and resolved != Path(root).resolve():
                    error = "路径越界，已拒绝"
                elif not resolved.is_file():
                    error = "文件不存在"
                else:
                    result = protection.hash_file(str(resolved))
                    if not result:
                        error = "文件过大或无法读取，未计算"
                    else:
                        db.audit("hash_check", username=session["admin"], path=vpath,
                                 detail="计算 SHA-256：" + result)
        return render_template("versions.html", items=protection.list_versions("", "", 300),
                               groups=db.list_groups(), group_filter="", keyword="",
                               hash_result=result, hash_error=error, hash_path=vpath,
                               hash_group=str(group_id or ""), active="versions")

    @app.route("/recycle")
    @login_required
    def recycle():
        items = db.list_recycle(300)
        for item in items:
            item["size_text"] = _human_size(int(item.get("size") or 0))
        return render_template("recycle.html", items=items, active="recycle")

    @app.route("/recycle/restore", methods=["POST"])
    @login_required
    def recycle_restore():
        item_id = _form_int("item_id", 0)
        item = db.get_recycle_item(item_id)
        if not item:
            flash("回收站记录不存在。", "error")
            return redirect(url_for("recycle"))
        user = db.get_user_by_name(str(item.get("username") or ""))
        root = ""
        if user and user.get("group_id"):
            group = db.get_group(int(user["group_id"]))
            root = str((group or {}).get("root_dir") or "")
        if not root:
            flash("原账号或账号组已不存在，无法确定恢复目录。", "error")
            return redirect(url_for("recycle"))
        ok, msg = protection.restore_recycle(item_id, root)
        flash(msg, "success" if ok else "error")
        return redirect(url_for("recycle"))

    @app.route("/recycle/delete", methods=["POST"])
    @login_required
    def recycle_delete():
        item_id = _form_int("item_id", 0)
        item = db.get_recycle_item(item_id)
        if item:
            try:
                Path(str(item.get("stored_path") or "")).unlink(missing_ok=True)
            except Exception:
                pass
            db.delete_recycle_item(item_id)
            db.audit("recycle", username=session["admin"],
                     detail=f"永久清除回收站记录 #{item_id}")
            flash("已从回收站永久清除。", "success")
        return redirect(url_for("recycle"))

    # ------------------------------------------------------------ 文件夹浏览
    @app.route("/browse")
    @login_required
    def browse():
        raw = (request.args.get("path") or "").strip()
        pick = request.args.get("pick") == "1"
        entries = []
        parent = None
        error = ""
        current = ""
        volume = None
        if raw:
            current = os.path.normpath(raw)
            if not os.path.isabs(current):
                error = "请输入绝对路径。"
            elif not os.path.isdir(current):
                error = "目录不存在或不可访问。"
            else:
                parent = _parent_dir(current)
                entries = _list_dirs(current)
                volume = _volume_info(current)
        drives = _list_drives() if not raw else []
        return render_template("browse.html", current=current, parent=parent, entries=entries,
                               drives=drives, pick=pick, error=error, volume=volume,
                               active="groups")

    @app.route("/api/browse")
    @login_required
    def browse_api():
        raw = (request.args.get("path") or "").strip()
        payload: dict[str, Any] = {"current": "", "parent": None, "entries": [],
                                   "drives": [], "volume": None, "error": ""}
        if raw:
            current = os.path.normpath(raw)
            if not os.path.isabs(current):
                payload["error"] = "请输入绝对路径。"
                return jsonify(payload), 400
            if not os.path.isdir(current):
                payload["error"] = "目录不存在或不可访问。"
                return jsonify(payload), 404
            payload["current"] = current
            payload["parent"] = _parent_dir(current)
            payload["entries"] = _list_dirs(current)
            payload["volume"] = _volume_info(current)
        else:
            payload["drives"] = _list_drives()
        return jsonify(payload)

    @app.route("/api/browse/mkdir", methods=["POST"])
    @login_required
    def browse_mkdir_api():
        raw_parent = (request.form.get("path") or "").strip()
        parent = os.path.normpath(raw_parent) if raw_parent else ""
        name = (request.form.get("name") or "").strip()
        target, error, exists = _create_folder(parent, name)
        if error:
            payload = {"error": error, "path": target, "exists": bool(exists)}
            return jsonify(payload), (409 if exists else 400)
        db.audit("mkdir", username=session["admin"], path=target,
                 detail="管理台文件夹选择器新建文件夹")
        return jsonify({"ok": True, "path": target, "name": name})

    @app.route("/browse/mkdir", methods=["POST"])
    @login_required
    def browse_mkdir():
        pick = request.form.get("pick") == "1"
        parent = os.path.normpath((request.form.get("path") or "").strip())
        name = (request.form.get("name") or "").strip()

        def back(message: str = "", category: str = "error", target_path: str | None = None):
            if message:
                flash(message, category)
            chosen = target_path or parent
            kwargs = {"path": chosen, "pick": "1"} if pick else {"path": chosen}
            return redirect(url_for("browse", **kwargs))

        if not parent or not os.path.isabs(parent) or not os.path.isdir(parent):
            return back("请先进入一个有效的目录，再新建文件夹。")
        target, error, exists = _create_folder(parent, name)
        if exists:
            return back("同名文件夹已存在，已进入该目录。", "info", target)
        if error:
            return back(error)
        db.audit("mkdir", username=session["admin"], path=target, detail="管理台新建文件夹")
        return back("文件夹已创建，可以直接选择。", "success", target)

    # ------------------------------------------------------------ 健康检查
    @app.route("/healthz")
    def healthz():
        return jsonify({"ok": True, "sftp": sftp_app.is_running(), "version": APP_VERSION})

    # ------------------------------------------------------------ 错误页
    @app.errorhandler(404)
    def not_found(_e):
        return render_template("error.html", code=404, message="页面不存在。"), 404

    @app.errorhandler(413)
    def too_large(_e):
        return render_template("error.html", code=413, message="上传文件过大。"), 413

    @app.errorhandler(500)
    def server_error(_e):
        return render_template("error.html", code=500, message="服务器内部错误，请查看日志。"), 500

    return app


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



