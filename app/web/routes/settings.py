# -*- coding: utf-8 -*-
"""系统设置与运行控制（设置 / 局域网访问 / 主机密钥 / 告警测试 / 服务与 FTP 控制 / 维护）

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
    # 2.1.1：设置页要显示看门狗最近动作，这里显式取模块，避免依赖 ctx 里是否有它
    from ... import heartbeat

    @_route(app, "/server/<action>", methods=["POST"])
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


    @_route(app, "/server/ftp/<action>", methods=["POST"])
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


    @_route(app, "/maintenance/run", methods=["POST"])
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


    @_route(app, "/settings", methods=["GET", "POST"])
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
            # 2.0.12：续传会话按小时对账的 TTL
            resume_ttl_hours = _form_int("resume_ttl_hours", 72)
            # 2.0.14：账号生命周期（到期提醒天数 / 空置判定天数 / 是否自动停用空置）
            expire_warn_days = _form_int("expire_warn_days", 7)
            idle_days = _form_int("idle_days", 90)
            lifecycle_auto_disable_idle = ("1" if request.form.get("lifecycle_auto_disable_idle")
                                          else "0")
            # 2.0.16：全局文件保留天数（0 = 不启用）
            retention_default_days = _form_int("retention_default_days", 0)
            version_backup = "1" if request.form.get("version_backup") else "0"
            version_keep = _form_int("version_keep", 10)
            version_strict = "1" if request.form.get("version_strict") else "0"
            # 2.1.25：单文件版本快照上限（MB，0 = 不限）。2.1.20 起执行处就读这个键，
            # 但一直没给设置页与默认值，等于「注释说能改、实际改不了」，这里补齐。
            snapshot_max_mb = _form_int("snapshot_max_mb", 2048)
            # 1.9.6：磁盘保护阈值与每日自动备份
            min_free_mb = _form_int("min_free_mb", 2048)
            auto_backup_enabled = "1" if request.form.get("auto_backup_enabled") else "0"
            auto_backup_hour = _form_int("auto_backup_hour", 3)
            auto_backup_keep = _form_int("auto_backup_keep", 7)
            auto_backup_dir = (request.form.get("auto_backup_dir") or "backups").strip()[:40]
            # 2.1.0：备份自动验真与过期阈值
            backup_verify_enabled = ("1" if request.form.get("backup_verify_enabled") else "0")
            backup_verify_stale_hours = _form_int("backup_verify_stale_hours", 36)
            # 2.1.26：按周还原演练（最新 + 最旧各测一份）
            backup_drill_enabled = "1" if request.form.get("backup_drill_enabled") else "0"
            backup_drill_days = _form_int("backup_drill_days", 7)
            # 2.1.1：看门狗与只读降级
            watchdog_enabled = "1" if request.form.get("watchdog_enabled") else "0"
            watchdog_stale_minutes = _form_int("watchdog_stale_minutes", 3)
            # 2.1.2：完整性体检（每天一次 + 异常告警）
            integrity_enabled = "1" if request.form.get("integrity_enabled") else "0"
            integrity_daily = "1" if request.form.get("integrity_daily") else "0"
            # 2.1.3：健康日报（每天固定时刻生成一份）
            daily_report_enabled = "1" if request.form.get("daily_report_enabled") else "0"
            daily_report_hour = _form_int("daily_report_hour", 7)
            upload_scan = "1" if request.form.get("upload_scan") else "0"
            # 2.1.22：动作只收白名单值，写错按「隔离」存（安全侧默认，与扫描执行处一致）
            upload_action = (request.form.get("upload_scan_action") or "quarantine").strip()
            if upload_action not in ("quarantine", "alert"):
                upload_action = "quarantine"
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
                ("续传会话保留小时数", resume_ttl_hours, 1, 720),
                ("到期前提醒天数", expire_warn_days, 1, 90),
                ("空置判定天数", idle_days, 7, 3650),
                ("全局文件保留天数", retention_default_days, 0, 3650),
                ("版本保留份数", version_keep, 1, 100),
                ("单文件版本快照上限", snapshot_max_mb, 0, 102400),
                ("磁盘保护阈值", min_free_mb, 0, 1048576),
                ("自动备份小时", auto_backup_hour, 0, 23),
                ("自动备份保留份数", auto_backup_keep, 1, 365),
                ("备份过期阈值", backup_verify_stale_hours, 1, 720),
                ("还原演练周期", backup_drill_days, 1, 90),
                ("心跳超时阈值", watchdog_stale_minutes, 1, 720),
                ("健康日报生成时刻", daily_report_hour, 0, 23),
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
            # 2.0.6 / 2.0.8：模板里的枚举与开关型字段（此前只加了界面，没接进保存逻辑）
            alert_min_severity = (request.form.get("alert_min_severity") or "P3").strip().upper()
            if alert_min_severity not in ("P1", "P2", "P3"):
                errors.append("最低告警等级只能是 P1 / P2 / P3。")
            metrics_token = (request.form.get("metrics_token") or "").strip()
            if len(metrics_token) > 128:
                errors.append("/metrics 访问令牌最长 128 个字符。")
            # 2.0.11 可观测性二期：四个告警阈值 + 静默放行 + 值班轮值
            threshold_vals = {}
            for _key, _item in thresholds.ITEMS.items():
                _raw = _form_int(_item["setting"], _item["default"])
                if _raw < 0 or _raw > int(_item["maximum"]):
                    errors.append("%s 只能是 0 ~ %d %s。" % (_item["label"], _item["maximum"], _item["unit"]))
                    _raw = max(0, min(int(_item["maximum"]), _raw))
                threshold_vals[_item["setting"]] = str(int(_raw))
            alert_p1_bypass = "1" if request.form.get("alert_p1_bypass_silence") else "0"
            alert_rota_on = "1" if request.form.get("alert_rota_enabled") else "0"
            rota_members = "\n".join(
                _addr.strip() for _addr in (request.form.get("alert_rota_members") or "")
                .replace(",", "\n").replace(";", "\n").splitlines() if _addr.strip())
            if len(rota_members) > 2000:
                errors.append("值班轮值表太长（上限 2000 字符）。")
            for _addr in rota_members.splitlines():
                if "@" not in _addr or len(_addr) > 128:
                    errors.append("值班轮值表里「%s」不像邮箱地址。" % _addr[:40])
                    break
            rota_offset = _form_int("alert_rota_offset", 0)
            if rota_offset < 0 or rota_offset > 520:
                errors.append("轮值起始偏移只能是 0 ~ 520 周。")
                rota_offset = 0
            quota_mode = (request.form.get("quota_mode") or "standard").strip().lower()
            if quota_mode not in storage.MODES:
                errors.append("配额判定口径只能是 loose / standard / strict。")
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
                "resume_ttl_hours": str(resume_ttl_hours),
                "expire_warn_days": str(expire_warn_days),
                "idle_days": str(idle_days),
                "lifecycle_auto_disable_idle": lifecycle_auto_disable_idle,
                "retention_default_days": str(retention_default_days),
                "version_backup": version_backup, "version_keep": str(version_keep),
            "snapshot_max_mb": str(snapshot_max_mb),
                "version_strict": version_strict,
                "min_free_mb": str(min_free_mb),
                "auto_backup_enabled": auto_backup_enabled,
                "auto_backup_hour": str(auto_backup_hour),
                "auto_backup_keep": str(auto_backup_keep),
                "auto_backup_dir": auto_backup_dir or "backups",
                "backup_verify_enabled": backup_verify_enabled,
            "backup_drill_enabled": backup_drill_enabled,
            "backup_drill_days": str(backup_drill_days),
                "backup_verify_stale_hours": str(backup_verify_stale_hours),
                "watchdog_enabled": watchdog_enabled,
                "watchdog_stale_minutes": str(watchdog_stale_minutes),
                "integrity_enabled": integrity_enabled,
                "integrity_daily": integrity_daily,
                "daily_report_enabled": daily_report_enabled,
                "daily_report_hour": str(daily_report_hour),
                "upload_scan": upload_scan, "upload_scan_action": upload_action,
                "log_connect": log_connect, "geo_mode": geo_mode,
                "geo_log_policy": geo_log_policy,
                "brand_product": brand_product, "brand_company": brand_company,
                "brand_tagline": brand_tagline, "brand_kicker": brand_kicker,
                "alert_min_severity": alert_min_severity,
                "metrics_token": metrics_token,
                "alert_p1_bypass_silence": alert_p1_bypass,
                "alert_rota_enabled": alert_rota_on,
                "alert_rota_members": rota_members,
                "alert_rota_offset": str(rota_offset),
                "quota_mode": quota_mode,
            }
            saved.update(threshold_vals)
            db.set_settings(saved)
            storage.set_mode(saved.get("quota_mode") or "standard")
            policy.reset()
            geo.get_filter().reload(force=True)
            db.audit("settings_update", username=session["admin"], detail="修改系统设置")
            # 2.1.51：监听地址/端口单独留痕——62871/62872 那次就是栽在「审计只说改了设置」
            listen_changes = settings_meta.listen_diff(old_values, saved)
            if listen_changes:
                db.audit("settings_update", username=session["admin"], ip=_client_ip(),
                         detail=("监听地址/端口变更：" + "；".join(listen_changes))[:200],
                         success=False)
                flash("注意：本次保存改动了监听地址/端口 —— " + "；".join(listen_changes)
                      + "。如非本人操作，请到「审计日志」核对这条记录。", "warning")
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
        # 2.1.35：安全相关项的当前生效值与来源（默认 / 已改）摊开给运维核对
        audit_rows = settings_meta.audit_rows(values, db.get_setting_rows())
        audit_block = settings_meta.audit_groups(audit_rows)
        audit_sum = settings_meta.audit_summary(audit_rows)
        # 2.1.49：把「排队等待 vs 客户端超时」的关系算成一句话，直接显示在设置页该项下面
        admission_advice = settings_meta.admission_wait_advice(
            values.get("admission_wait_seconds", 5))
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
                               audit_groups=audit_block, audit_sum=audit_sum,
                               admission_advice=admission_advice,
                               geo_info=geo.get_filter().describe(),
                               geo_allow_text=geo.read_extra_text(),
                               geo_check=geo_check,
                               cert_info=(runtime.certificate_info() if runtime is not None
                                          else {"exists": False, "warning": ""}),
                               maintenance=(runtime.maintenance_status() if runtime is not None
                                            else {"running": False, "tasks": {}}),
                               auto_backups=autobackup.list_backups(),
                               auto_backup_dir=str(autobackup.backup_dir()),
                               # 2.1.1：看门狗最近动作，直接告诉运维「它替我拉起过几次」
                               WATCHDOG_INFO=(heartbeat.summary().get("watchdog")
                                              if heartbeat is not None else {}),
                               min_free_mb=diskguard.threshold_bytes() // 1024 ** 2)


    @_route(app, "/settings/geo-allow", methods=["POST"])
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


    @_route(app, "/settings/test-alert", methods=["POST"])
    @login_required
    def settings_test_alert():
        ok, msg = alerts.test_alert()
        db.audit("settings_update", username=session["admin"],
                 detail=f"测试告警：{msg}", success=ok)
        flash(msg, "success" if ok else "error")
        return redirect(url_for("settings"))


    @_route(app, "/settings/lan-access", methods=["POST"])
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


    @_route(app, "/settings/regenerate-hostkey", methods=["POST"])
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
