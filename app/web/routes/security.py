# -*- coding: utf-8 -*-
"""安全封禁与未完成上传（封禁池 / 会话踢出 / 未完成上传处理）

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

    @_route(app, "/pending")
    @login_required
    def pending_page():
        """1.9.14（审查意见 #38）：未完成上传清单与清理入口。"""
        rows = pending.rows(include_running=True)
        stats = pending.stats()
        keep_days = db.get_int_setting("pending_keep_days", 7)
        auto_delete = db.get_setting("pending_auto_delete", "0") == "1"
        # 2.0.12：同页给出「可续传会话」与 TTL 对账入口
        resume_stats = resume.stats()
        # 2.1.6：崩溃后一致性对账（记录有磁盘没有 / 磁盘有半截记录已删）
        from ... import reconcile as _reconcile
        reconcile_info = _reconcile.summary()
        return render_template("pending.html", rows=rows, stats=stats, keep_days=keep_days,
                               auto_delete=auto_delete, resume_stats=resume_stats,
                               reconcile_info=reconcile_info, active="pending")

    @_route(app, "/pending/reconcile", methods=["POST"])
    @login_required
    def pending_reconcile():
        """2.1.6：现在扫一遍崩溃对账（只报告，不动文件）。"""
        from ... import reconcile as _reconcile
        report = _reconcile.scan(trigger="manual")
        if report.get("ok"):
            flash("对账通过：%s" % report.get("headline", ""), "ok")
        else:
            flash("对账有偏差：%s" % report.get("headline", ""), "warn")
        return redirect(url_for("pending_page"))

    @_route(app, "/pending/reconcile/clean", methods=["POST"])
    @login_required
    def pending_reconcile_clean():
        """2.1.6：按记录清理——只删「文件不见了」的登记行，磁盘不动。"""
        denied = _owner_only()
        if denied:
            return denied
        from ... import reconcile as _reconcile
        result = _reconcile.clean_records()
        flash("按记录清理：删除登记 %d / %d 条，磁盘文件未动"
              % (result.get("removed", 0), result.get("total", 0)), "ok")
        _reconcile.scan(trigger="after-clean")
        return redirect(url_for("pending_page"))

    @_route(app, "/pending/reconcile/adopt", methods=["POST"])
    @login_required
    def pending_reconcile_adopt():
        """2.1.6：按磁盘补登记——给残片补一条 broken 登记，文件不动。"""
        denied = _owner_only()
        if denied:
            return denied
        from ... import reconcile as _reconcile
        result = _reconcile.adopt_orphans()
        flash("按磁盘补登记：登记 %d / %d 个残片，文件未动（可在下方清单里清理）"
              % (result.get("adopted", 0), result.get("total", 0)), "ok")
        _reconcile.scan(trigger="after-adopt")
        return redirect(url_for("pending_page"))


    @_route(app, "/pending/<int:pending_id>/dismiss", methods=["POST"])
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


    @_route(app, "/pending/<int:pending_id>/delete", methods=["POST"])
    @login_required
    def pending_delete_file(pending_id: int):
        ok, message = pending.delete_file(pending_id, recycle=True)
        db.audit("pending_delete", username=session["admin"], success=ok,
                 detail=f"清理未完成上传 id={pending_id}：{message}")
        flash(message, "ok" if ok else "error")
        return redirect(url_for("pending_page"))


    @_route(app, "/pending/cleanup", methods=["POST"])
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


    @_route(app, "/pending/resume/reconcile", methods=["POST"])
    @login_required
    def pending_resume_reconcile():
        """2.0.12：按小时级 TTL 对账续传残片；是否连文件一起删由保留策略决定。"""
        auto = db.get_setting("pending_auto_delete", "0") == "1"
        result = resume.reconcile(delete_files=auto)
        db.audit("resume_expired", username=session["admin"],
                 detail=("手动续传对账：过期 %d 条、清记录 %d 条、清文件 %d 个（TTL %d 小时）"
                         % (result["expired"], result["records"], result["files"],
                            result["ttl_hours"])))
        flash("续传对账完成：过期 %d 条、清记录 %d 条、清文件 %d 个（保留 %d 小时）。"
              % (result["expired"], result["records"], result["files"], result["ttl_hours"]),
              "ok")
        return redirect(url_for("pending_page"))


    @_route(app, "/security/bans")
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


    @_route(app, "/security/bans/release", methods=["POST"])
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


    @_route(app, "/security/permanent/add", methods=["POST"])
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


    @_route(app, "/security/permanent/release", methods=["POST"])
    @login_required
    def security_permanent_release():
        ip = (request.form.get("ip") or "").strip()[:64]
        ok, msg = guard.remove_permanent(ip, session["admin"])
        flash(msg, "success" if ok else "error")
        return redirect(url_for("security_bans"))


    @_route(app, "/security/session/kick", methods=["POST"])
    @login_required
    def security_session_kick():
        sid = (request.form.get("sid") or "").strip()[:64]
        ok = sftp_app.kick_session(sid) or ftp_app.kick_session(sid)
        flash("已强制下线该会话。" if ok else "会话不存在或已断开。",
              "success" if ok else "error")
        return redirect(request.referrer or url_for("dashboard"))
