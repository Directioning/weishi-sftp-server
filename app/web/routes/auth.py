# -*- coding: utf-8 -*-
"""登录与管理员自身账号（登录 / 登出 / 资料 / 改密 / TOTP）

1.9.18（审查意见 #58）从 app/web.py 拆分，URL 与 endpoint 名保持不变。
`build(app, ctx)` 把拆分前 create_app 的局部变量注入本模块命名空间，
因此下面的路由函数体与拆分前逐字一致。
"""
from __future__ import annotations
from flask import (Response, abort, current_app, flash, g, jsonify, redirect,
                   render_template, request, send_file, send_from_directory, session,
                   url_for)

from . import route as _route
from .. import helpers as _helpers


def build(app, ctx):
    globals().update(ctx)
    # 2.0.6：只摊平名字，不覆盖 __name__ / __package__ 等模块元信息
    globals().update({k: v for k, v in vars(_helpers).items() if not k.startswith('__')})

    @_route(app, "/login", methods=["GET", "POST"])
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


    @_route(app, "/logout", methods=["POST"])
    def logout():
        db.audit("admin_logout", username=session.get("admin", ""), ip=_client_ip())
        session.clear()
        return redirect(url_for("login"))


    @_route(app, "/account/password", methods=["GET", "POST"])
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


    @_route(app, "/account/profile", methods=["GET", "POST"])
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


    @_route(app, "/account/totp", methods=["GET", "POST"])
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
                    # 2.1.12（审查 P1-8）：加密失败必须明确报错，不能把 TOTP 种子按明文存库
                    try:
                        enc_secret = encrypt_secret(secret)
                        enc_recovery = encrypt_secret(" ".join(recovery))
                    except SecretCryptoError as exc:
                        db.audit("totp_enable", username=admin["username"], ip=_client_ip(),
                                 detail=f"启用 TOTP 失败：{exc}", success=False)
                        flash(f"启用失败：{exc}。请检查数据目录的 secret.key 是否可写。", "error")
                        return redirect(url_for("account_totp"))
                    db.update_admin_totp(admin["username"], enc_secret, 1, enc_recovery, step)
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
