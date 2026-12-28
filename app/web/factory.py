# -*- coding: utf-8 -*-
"""管理台应用装配（1.9.18 从 app/web.py 拆出，审查意见 #58）。

这里只放与具体业务无关的部分：Flask 初始化、模板过滤与全局变量、
before / after 钩子、错误页，以及末尾的路由注册；业务路由见 app/web/routes/。
"""
from __future__ import annotations
"""Web 管理控制台：账号组、账号、批量导入导出、审计、服务控制。"""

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

from .. import database as db
from .. import firewall
from .. import alerts
from .. import (accounts, autobackup, diagnostics, diskguard, exts, geo, health, heartbeat,
               lifecycle,
               limits, migrate, mounts, pending, policy, protection, report, resume, sched,
               settings_meta, thresholds, transfers)
from ..config import APP_NAME, APP_VERSION, DATA_DIR, SECRET_KEY_PATH, STATIC_DIR, TEMPLATE_DIR
from .. import buildinfo as _buildinfo_mod
from ..monitor import (METRICS, build_storage_history, local_drives, volume_info)
from ..security import (LoginGuard, SecretCryptoError, check_password_policy, decrypt_secret,
                       encrypt_secret, effective_perms, generate_totp_secret,
                       hash_password, ip_allowed, load_or_create_secret, parse_permissions,
                       perm_badges, perm_text, totp_step, totp_uri, valid_username,
                       verify_password, verify_totp)

PAGE_SIZE = 40
log = logging.getLogger(__name__)
# 1.9.0 数据恢复上传上限（备份含数据库，需比普通导入宽）
RESTORE_MAX_BYTES = 128 * 1024 * 1024
PUBLIC_ENDPOINTS = {"login", "healthz", "metrics_endpoint", "static"}
# 只读审计员仍允许的写操作：仅限本人账号的自助操作
AUDITOR_SELF_ENDPOINTS = {"login", "logout", "change_password",
                          "account_profile", "account_totp"}
# 只读审计员允许访问的查看类页面
AUDITOR_READ_PAGES = {"dashboard", "logs", "logs_export", "security_bans", "help_page", "templates",
                      "static", "reports_page", "reports_download", "observe_page", "health_page"}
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

from . import helpers, routes
from . import helpers as _helpers  # noqa: E402
globals().update({k: v for k, v in vars(_helpers).items() if not k.startswith("__")})


class AppError(Exception):
    """业务异常基类（1.9.18，审查意见 #61）。

    路由里抛出的可预期错误带上用户可读消息与错误码，由 create_app 注册的
    处理器转成页面提示或 JSON，而不是落到 500 白页。
    """

    code = "app_error"
    status = 400

    def __init__(self, message="", *, code=None, status=None, detail=None):
        super().__init__(message or self.__class__.__name__)
        self.message = message or "操作未完成。"
        if code:
            self.code = code
        if status:
            self.status = status
        self.detail = detail or {}

    def to_dict(self):
        data = {"ok": False, "code": self.code, "message": self.message}
        if self.detail:
            data["detail"] = self.detail
        return data


class ValidationError(AppError):
    """参数校验失败（表单填错、路径非法等）。"""
    code = "validation_error"


class NotFoundError(AppError):
    """目标对象不存在或已被删除。"""
    code = "not_found"
    status = 404


class PermissionDeniedError(AppError):
    """当前管理员无权执行该操作。"""
    code = "permission_denied"
    status = 403


class ConflictError(AppError):
    """状态冲突（重名、正在迁移、已被占用等）。"""
    code = "conflict"
    status = 409


def create_app(sftp_app, guard: LoginGuard, web_guard: LoginGuard, runtime=None,
               ftp_app=None) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(TEMPLATE_DIR),
        static_folder=str(STATIC_DIR),
        static_url_path="/static",
    )
    app.secret_key = load_or_create_secret(SECRET_KEY_PATH)
    # 2.0.8：配额口径按库里的设置生效（保存设置时也会立即切，见 routes/settings.py）
    try:
        storage.set_mode(db.get_settings().get("quota_mode") or "standard")
    except Exception:  # noqa: BLE001 - 启动期配置读不出来不应该拦住管理台
        storage.set_mode("standard")
    if ftp_app is None:
        from ..ftp_server import FTPServerApp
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
        BUILD_INFO=_build_info(),
        DATA_DIR=str(DATA_DIR),
        csrf_token=_csrf_token,
        now=lambda: datetime.now().strftime("%Y-%m-%d %H:%M"),
        # 1.9.17（审查意见 #55 / #56）：设置页的生效方式与中文说明来自同一个元数据表
        settings_meta=settings_meta,
        thresholds=thresholds,
        resume=resume,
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
        # 2.0.1：总览「限速与队列」卡只看总览页，其他页面不付这份开销
        throttle_info = {}
        if request.endpoint == "dashboard":
            try:
                throttle_info = {"sched": sched.summary(), "admission": limits.admission_stats()}
            except Exception:  # noqa: BLE001 - 统计异常不影响页面
                throttle_info = {}
        return {"server_status": sftp_app.status(), "current_admin": admin, "brand": _brand(),
                "admin_role": role, "is_auditor": role == "auditor",
                # 2.1.1：只读降级要在每一页顶部挂一条横幅，不能只在总览页可见
                "DEGRADE_INFO": heartbeat.degrade_info(),
                "HEARTBEAT_INFO": (heartbeat.summary().get("heartbeat") or {}),
                "THROTTLE_INFO": throttle_info}

    def login_required(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if not session.get("admin"):
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)
        return wrapper

    # 2.1.1：只读降级期间仍然允许的写操作——只留「登录」与「解除降级」，
    # 其余 POST 一律拦下，否则一边崩一边写只会把数据搞得更乱。
    degrade_write_ok = {"login", "logout", "degrade_clear"}

    def _degrade_block(reason: str):
        return render_template(
            "error.html", code=503,
            message=("系统处于只读降级，写操作已暂停。<br>原因：%s<br>"
                     "请到「总览」页解除降级后再操作。" % (reason or "连续崩溃")),
        ), 503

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

        # 2.1.1：只读降级（连续崩溃 3 次后自动进入）——写操作全部拒绝，读不受影响。
        # 解除降级本身必须放行，否则人来了也救不回来。
        if heartbeat.degrade_active() and request.method == "POST":
            if (request.endpoint or "") not in degrade_write_ok:
                info = heartbeat.degrade_info()
                db.audit("degrade_block", username=session.get("admin", ""), ip=_client_ip(),
                         detail=("只读降级拦下写操作：%s" % request.path)[:200], success=False)
                if request.path.startswith("/api/"):
                    return jsonify({"error": "degraded",
                                    "reason": info.get("reason") or ""}), 503
                return _degrade_block(info.get("reason") or "")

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
    # ------------------------------------------------------------ 概览
    # ------------------------------------------------------------ 账号组
    # ------------------------------------------------------------ 账号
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

    # ------------------------------------------------------------ 1.9.11 批量操作与权限模板
    def _batch_user_ids() -> list[int]:
        ids: list[int] = []
        for raw in request.form.getlist("user_ids"):
            try:
                value = int(str(raw).strip())
            except (TypeError, ValueError):
                log.debug("factory.py:322 except (TypeError, ValueError):", exc_info=True)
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

    # ------------------------------------------------------------ 导入导出
    # ------------------------------------------------ 数据备份与恢复（1.9.0）
    def _owner_only():
        row = db.get_admin(session["admin"]) or {}
        if (row.get("role") or "owner") != "owner":
            return render_template(
                "error.html", code=403,
                message="当前账号为「只读审计员」，无权进行此操作。"), 403
        return None

    # ------------------------------------------------ 管理员与角色（1.9.0）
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

    def _filter_text(filters: dict[str, Any]) -> str:
        """2.0.13：把检索条件压成一行人能读的摘要，写进 audit_query 留痕。"""
        parts = []
        for key, label in (("event", "事件"), ("username", "账号"), ("ip", "来源IP"),
                           ("path", "路径"), ("date_from", "起"), ("date_to", "止")):
            value = filters.get(key)
            if value:
                parts.append("%s=%s" % (label, value))
        if filters.get("only_failed"):
            parts.append("只看失败")
        return "、".join(parts) if parts else "无筛选（全部）"

    def _note_query(kind: str, filters: dict[str, Any], rows: int, started: float,
                    extra: str = "") -> None:
        """2.0.13：谁在什么时候查 / 导出了什么、命中多少、花了多久，本身也要留痕。"""
        elapsed_ms = max(0, int((time.time() - started) * 1000))
        detail = "%s：%s，命中 %d 条，耗时 %d ms" % (kind, _filter_text(filters), rows,
                                                   elapsed_ms)
        if extra:
            detail += "，" + extra
        try:
            db.audit("audit_query", username=session.get("admin", ""), ip=_client_ip(),
                     detail=detail[:400])
        except Exception:  # noqa: BLE001 - 留痕失败不能影响检索本身
            log.debug("写审计检索留痕失败", exc_info=True)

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

    # ------------------------------------------------------------ 错误页
    @app.errorhandler(AppError)
    def handle_app_error(e):
        """业务异常统一出口（1.9.18，审查意见 #61）。

        - /api 下的接口返回 JSON（错误码 + 中文消息），前端提示条直接展示；
        - 页面请求写一条 warning 日志后回到来源页，并把消息放进提示条；
        - 无论哪条路径都带 code，便于日志检索与用户报障时对齐。
        """
        log.warning("业务异常 [%s] %s %s: %s",
                    e.code, request.method, request.path, e.message)
        if request.path.startswith("/api/"):
            return jsonify(e.to_dict()), e.status
        flash(e.message, "error")
        back = request.referrer or url_for("dashboard")
        return redirect(back)

    @app.errorhandler(404)
    def not_found(_e):
        return render_template("error.html", code=404, message="页面不存在。"), 404

    @app.errorhandler(413)
    def too_large(_e):
        return render_template("error.html", code=413, message="上传文件过大。"), 413

    @app.errorhandler(500)
    def server_error(e):
        # 未预期异常：带上堆栈落日志，页面只给结论，避免把内部信息暴露给浏览器
        log.exception("未处理异常 %s %s: %r", request.method, request.path, e)
        return render_template("error.html", code=500, message="服务器内部错误，请查看日志。"), 500
    # ---- 路由注册（1.9.18 拆分，见 app/web/routes/）
    # 2.0.6：不要把 __name__ / __package__ 等 dunder 注入路由模块，
    # 否则模块身份被改写，模块内的相对导入会报「超出顶层包」。
    _ctx = {k: v for k, v in globals().items() if not k.startswith("__")}
    _ctx.update({k: v for k, v in locals().items() if not k.startswith("__")})
    helpers.bind(_ctx)
    for _mod in routes.MODULES:
        _mod.build(app, _ctx)
    return app


_BUILD_INFO_CACHE = {}


def _build_info():
    """构建信息只算一次：版本、Python、是否 frozen 在进程生命周期内不会变。"""
    if not _BUILD_INFO_CACHE:
        try:
            _BUILD_INFO_CACHE.update(_buildinfo_mod.info())
        except Exception:  # noqa: BLE001 - 取不到就不显示，不影响页面
            return {}
    return _BUILD_INFO_CACHE
