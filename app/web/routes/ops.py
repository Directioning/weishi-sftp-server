# -*- coding: utf-8 -*-
"""运维页（运行体检 / 诊断包 / 数据备份 / 流量统计 / 管理员与角色）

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

    @_route(app, "/health")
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
        from ... import integrity as _integrity
        from ... import selfcheck as _selfcheck
        from ... import selfreport as _selfreport
        from ... import onepager as _onepager
        from ... import logdiet as _logdiet
        from ... import weeklysheet as _weekly, selflines as _selflines
        return render_template("health.html", report=report, sessions=sessions,
                               active="health", sftp=sftp_status, ftp=ftp_status,
                               integrity_info=_integrity.summary(),
                               selfcheck_info=_selfcheck.summary(),
                               selfcheck_overall=_selfcheck.overall(),
                               selfreport_info=_selfreport.summary(),
                               onepager_info=_onepager.summary(),
                               log_info=_logdiet.summary(),
                               weekly_info=_weekly.summary(),
                               selflines_info=_selflines.for_page(sftp_status, ftp_status, web_host, web_port), ftp_enabled=db.get_setting("ftp_enabled", "0") == "1")

    @_route(app, "/selfcheck/run", methods=["POST"])
    @login_required
    def selfcheck_run():
        """2.1.5：自检总入口——五类检查一次跑完，给一句总评。"""
        from ... import selfcheck as _selfcheck
        report = _selfcheck.run(trigger="manual")
        if report.get("level") == _selfcheck.BAD:
            flash("自检结果：%s" % report.get("headline", ""), "err")
        elif report.get("level") == _selfcheck.WARN:
            flash("自检结果：%s" % report.get("headline", ""), "warn")
        else:
            flash("自检结果：%s" % report.get("headline", ""), "ok")
        return redirect(url_for("health_page"))

    @_route(app, "/selfcheck/export", methods=["POST"])
    @login_required
    def selfcheck_export():
        """2.1.7：把最近 N 天的结论导成 Markdown + 附件包，直接下载 zip。"""
        from ... import selfreport as _selfreport
        days = request.form.get("days") or _selfreport.DEFAULT_WINDOW
        result = _selfreport.export(days)
        if not result.get("ok"):
            flash("导出失败：%s" % result.get("error", "未知原因"), "err")
            return redirect(url_for("health_page"))
        return send_file(result["path"], as_attachment=True, download_name=result["name"])

    @_route(app, "/integrity/run", methods=["POST"])
    @login_required
    def integrity_run():
        """2.1.2：手动跑一次完整性体检（数据库 + 审计链 + 三方对账）。"""
        from ... import integrity as _integrity
        report = _integrity.run(trigger="manual")
        drift = report.get("drift") or {}
        if report.get("ok") and not drift.get("total"):
            flash("体检通过：数据库正常、审计链完整、对账无偏差", "ok")
        else:
            detail = (report.get("db") or {}).get("detail") or (report.get("audit") or {}).get("detail") or ""
            flash("体检发现问题：%s 对账偏差 %s 项%s"
                  % ("数据库异常" if not report.get("ok") else "数据库正常",
                     drift.get("total", 0), ("（%s）" % detail[:120]) if detail else ""), "err")
        return redirect(url_for("health_page"))

    @_route(app, "/integrity/cleanup", methods=["POST"])
    @login_required
    def integrity_cleanup():
        """2.1.2：按上次报告的偏差清理。

        「登记在库、磁盘没有」删登记行；「磁盘有、库里没有」移入隔离目录，不直接删。
        """
        denied = _owner_only()
        if denied:
            return denied
        from ... import integrity as _integrity
        result = _integrity.apply_cleanup()
        if not result.get("ok"):
            flash(result.get("detail") or "清理失败", "err")
        else:
            flash("清理完成：删除登记 %d 行，隔离文件 %d 个%s"
                  % (result.get("removed_rows", 0), result.get("moved_files", 0),
                     ("，隔离目录 %s" % result.get("quarantine")) if result.get("quarantine") else ""),
                  "ok")
        return redirect(url_for("health_page"))


    @_route(app, "/diagnostics")
    @login_required
    def diagnostics_page():
        """1.9.14（审查意见 #48）：诊断包说明页。"""
        db_info = db.db_health()
        try:
            audit_rows = db.scalar("SELECT COUNT(*) FROM audit_logs") or 0
        except Exception:  # noqa: BLE001
            audit_rows = 0
        # 1.9.20（#70 / #68）：结构版本与上次启动自检结果
        try:
            from ... import dbmigrate as _dbmigrate
            schema_info = _dbmigrate.status()
        except Exception:  # noqa: BLE001
            schema_info = {}
        try:
            from ... import recovery as _recovery
            recovery_info = _recovery.last_report()
        except Exception:  # noqa: BLE001
            recovery_info = {}
        return render_template("diagnostics.html", db_health=db_info, active="diagnostics",
                               pending_stats=pending.stats(), audit_rows=audit_rows,
                               data_dir=str(DATA_DIR), schema_info=schema_info,
                               recovery_info=recovery_info)


    @_route(app, "/diagnostics/transfer", methods=["GET", "POST"])
    @login_required
    def diagnostics_transfer():
        """2.0.15：传输一键诊断（连接 → 认证 → 列目录 → 上传 → 下载 → 删除）。"""
        from ... import diagrun as _diagrun
        denied = _owner_only()
        if denied:
            return denied
        form = {
            "protocol": "sftp",
            "host": "127.0.0.1",
            "port": db.get_int_setting("sftp_port", 22),
            "username": "",
            "remote_dir": "/",
        }
        result = None
        if request.method == "POST":
            form["protocol"] = (request.form.get("protocol") or "sftp").lower()
            form["host"] = (request.form.get("host") or "127.0.0.1").strip() or "127.0.0.1"
            default_port = (db.get_int_setting("ftp_port", 21) if form["protocol"] == "ftp"
                            else db.get_int_setting("sftp_port", 22))
            try:
                form["port"] = int(request.form.get("port") or default_port)
            except (TypeError, ValueError):
                form["port"] = default_port
            form["username"] = (request.form.get("username") or "").strip()
            form["remote_dir"] = (request.form.get("remote_dir") or "/").strip() or "/"
            password = request.form.get("password") or ""
            if not form["username"]:
                flash("请填写要诊断的账号", "err")
            elif form["protocol"] not in ("sftp", "ftp"):
                flash("协议只能是 SFTP 或 FTP", "err")
            else:
                rows = _diagrun.run_steps(_diagrun.transport_for, form["protocol"],
                                          form["host"], form["port"], form["username"],
                                          password, form["remote_dir"])
                result = _diagrun.summary(rows)
                result["rows"] = rows
                db.audit("transfer_diag", username=session["admin"],
                         detail=("传输诊断 %s://%s@%s:%s 目录 %s → %s"
                                 % (form["protocol"], form["username"], form["host"],
                                    form["port"], form["remote_dir"],
                                    "全部通过" if result["passed"] else result["conclusion"])))

        # 在线会话的慢速归因：用会话时长与字节数估算吞吐，再叠加账号限速值
        slow_rows = []
        for item in (sftp_app.online_sessions() + ftp_app.online_sessions()):
            elapsed = max(1, int(item.get("idle") or 0) + 1)
            size = max(int(item.get("bytes_in") or 0), int(item.get("bytes_out") or 0))
            user = {}
            try:
                user = db.get_user(item.get("username")) or {}
            except Exception:  # noqa: BLE001
                user = {}
            record = {
                "limit_kbps": max(int(user.get("upload_kbps") or 0), int(user.get("download_kbps") or 0)),
                "file_size": size,
                "write_ms": elapsed * 1000 if item.get("bytes_in") else 0,
                "read_ms": elapsed * 1000 if item.get("bytes_out") and not item.get("bytes_in") else 0,
            }
            slow_rows.append({"session": item, "causes": _diagrun.attribute_slow(record)})

        return render_template("diagrun.html", active="diagnostics", form=form,
                               result=result, slow_rows=slow_rows,
                               step_names=_diagrun.STEP_NAMES,
                               ports=_diagrun.local_ports(),
                               compat_url="https://github.com/Directioning/weishi-sftp-server/blob/main/docs/COMPATIBILITY.md")


    @_route(app, "/diagnostics/export", methods=["POST"])
    @login_required
    def diagnostics_export():
        """生成脱敏诊断包并直接下载（不落盘）。"""
        payload = diagnostics.build_zip(runtime, sftp_app.status(), ftp_app.status())
        name = diagnostics.filename()
        db.audit("diagnostics_export", username=session["admin"],
                 detail=f"导出诊断包 {name}（{len(payload)} 字节，已脱敏）")
        return Response(payload, mimetype="application/zip",
                        headers={"Content-Disposition": f"attachment; filename={name}"})


    @_route(app, "/traffic")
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


    @_route(app, "/retention", methods=["GET", "POST"])
    @login_required
    def retention_page():
        """2.0.16：存储与保留——组级保留天数、到期文件预演 / 清理、空间分档告警。"""
        from ... import retention as _retention
        denied = _owner_only()
        if denied:
            return denied
        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            if action == "group_days":
                try:
                    group_id = int(request.form.get("group_id") or 0)
                    days = int(request.form.get("days") or 0)
                except (TypeError, ValueError):
                    flash("账号组与天数必须是数字", "err")
                else:
                    if group_id and 0 <= days <= 3650:
                        db.update_group(group_id, retention_days=days)
                        db.audit("retention_set", username=session["admin"],
                                 detail="账号组 #%d 保留天数设为 %d 天" % (group_id, days))
                        flash("已保存：账号组 #%d 保留天数 %d 天（0 表示继承全局）" % (group_id, days))
                    else:
                        flash("天数需在 0~3650 之间", "err")
            elif action == "preview":
                result = _retention.sweep(dry_run=True)
                return render_template("retention.html", active="retention",
                                       summary=_retention.summary(), result=result,
                                       page_size=db.get_int_setting("retention_page_size", 50))
            elif action == "run":
                result = _retention.sweep(dry_run=False)
                _retention.notify_bands()
                db.audit("retention_run", username=session["admin"],
                         detail=("手动执行保留策略：匹配 %d，移入回收站 %d（%d 字节），拦下 %d"
                                 % (result["matched"], result["moved"], result["bytes"],
                                    result["blocked"])))
                flash("已执行：移入回收站 %d 个文件（%d 字节）" % (result["moved"], result["bytes"]))
            elif action == "check_bands":
                fired = _retention.notify_bands()
                db.audit("retention_bands", username=session["admin"],
                         detail="空间分档检查：%d 个账号组超阈值" % len(fired))
                flash("已检查：%d 个账号组超过 80%% 及以上阈值" % len(fired))
        return render_template("retention.html", active="retention",
                               summary=_retention.summary(), result=None, page_size=50)


    @_route(app, "/backup")
    @login_required
    def backup_page():
        denied = _owner_only()
        if denied:
            return denied
        from ... import backup as backup_mod
        from ... import backupwatch
        db_file = DATA_DIR / "sftp.db"
        return render_template(
            "backup.html",
            last_backup=backup_mod.last_backup_info(),
            last_restore=backup_mod.last_restore_info(),
            last_drill=backup_mod.last_drill_info(),
            migration=backup_mod.last_migration_info(),
            pending=backup_mod.pending_info(),
            watch=backupwatch.summary(),
            db_size=db_file.stat().st_size if db_file.exists() else 0,
            data_dir=str(DATA_DIR),
            active="backup")


    @_route(app, "/backup/create", methods=["POST"])
    @login_required
    def backup_create():
        denied = _owner_only()
        if denied:
            return denied
        from ... import backup as backup_mod
        passphrase = (request.form.get("passphrase") or "").strip()
        try:
            blob, manifest = backup_mod.create_backup(passphrase or None)
        except backup_mod.BackupError as exc:
            flash(str(exc), "error")
            return redirect(url_for("backup_page"))
        db.audit("backup_create", username=session["admin"], ip=_client_ip(),
                 detail=(f"生成备份 {len(blob)} 字节（{'口令加密' if passphrase else '明文'}），"
                         f"程序 {manifest['app_version']}，账号 {manifest['counts']['users']}、"
                         f"组 {manifest['counts']['groups']}、审计 {manifest['counts']['audit']} 条"))
        mime = "application/octet-stream" if passphrase else "application/zip"
        name = backup_mod.backup_filename(encrypted=bool(passphrase))
        return Response(blob, mimetype=mime,
                        headers=attachment_header(name, "WeishiFTP-backup.wftpbackup"))


    @_route(app, "/backup/restore", methods=["POST"])
    @login_required
    def backup_restore():
        denied = _owner_only()
        if denied:
            return denied
        from ... import backup as backup_mod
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
            passphrase = (request.form.get("passphrase") or "").strip() or None
            manifest = backup_mod.stage_restore(blob, passphrase)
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


    @_route(app, "/backup/cancel", methods=["POST"])
    @login_required
    def backup_cancel():
        denied = _owner_only()
        if denied:
            return denied
        from ... import backup as backup_mod
        backup_mod.cancel_pending_restore()
        db.audit("backup_cancel", username=session["admin"], ip=_client_ip(),
                 detail="已取消待生效的数据恢复")
        flash("已取消待生效的恢复。", "success")
        return redirect(url_for("backup_page"))


    def _read_uploaded_backup():
        """取上传包字节并做尺寸校验，返回 (blob, 错误提示)。"""
        upload = request.files.get("file")
        if not upload or not upload.filename:
            return None, "请选择备份文件。"
        blob = upload.read()
        if not blob:
            return None, "备份文件为空。"
        if len(blob) > RESTORE_MAX_BYTES:
            return None, f"备份文件超过 {RESTORE_MAX_BYTES // (1024 * 1024)} MB，无法处理。"
        return blob, ""


    @_route(app, "/backup/plan", methods=["POST"])
    @login_required
    def backup_plan():
        """迁移前检查：这台机器能不能把包里的账号 / 目录 / 配额原样落地。"""
        denied = _owner_only()
        if denied:
            return denied
        from ... import backup as backup_mod
        blob, err = _read_uploaded_backup()
        if err:
            flash(err, "error")
            return redirect(url_for("backup_page"))
        plan = backup_mod.plan_migration(blob, (request.form.get("passphrase") or "").strip() or None)
        blocked = [c for c in plan["checks"] if c["status"] == "block"]
        db.audit("backup_migration_plan", username=session["admin"], ip=_client_ip(),
                 detail=(f"迁移前检查：{len(plan['checks'])} 项，冲突 {len(plan['conflicts'])} 条，"
                         f"{'不可迁移' if blocked else '可迁移'}"), success=not blocked)
        if blocked:
            flash("迁移检查未通过：" + "；".join(blocked[0]["detail"].split("；"))[:200], "error")
        elif plan["conflicts"]:
            flash(f"可以迁移，但有 {len(plan['conflicts'])} 项需要人工处理，见页面下方清单。", "warn")
        else:
            flash("迁移检查通过：账号、目录、配额都能原样落地。", "success")
        return redirect(url_for("backup_page"))


    @_route(app, "/backup/drill", methods=["POST"])
    @login_required
    def backup_drill():
        """恢复演练：解到临时目录真恢复一遍并校验，生产数据不动。"""
        denied = _owner_only()
        if denied:
            return denied
        from ... import backup as backup_mod
        blob, err = _read_uploaded_backup()
        if err:
            flash(err, "error")
            return redirect(url_for("backup_page"))
        result = backup_mod.drill_restore(blob, (request.form.get("passphrase") or "").strip() or None)
        failed = [c for c in result["checks"] if not c["ok"]]
        db.audit("backup_restore_drill", username=session["admin"], ip=_client_ip(),
                 detail=(f"恢复演练：{len(result['checks'])} 项检查，失败 {len(failed)} 项，"
                         f"临时目录 {result.get('workdir', '')}"), success=result["ok"])
        if result["ok"]:
            flash("演练通过：备份包可以正常恢复，临时目录已清理。", "success")
        else:
            flash("演练未通过：" + "；".join(c["detail"] for c in failed[:2])[:200], "error")
        return redirect(url_for("backup_page"))



    @_route(app, "/admins")
    @login_required
    def admins_page():
        denied = _owner_only()
        if denied:
            return denied
        return render_template("admins.html", admins=db.list_admins(),
                               roles=db.ADMIN_ROLES, active="admins")


    @_route(app, "/admins/create", methods=["POST"])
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


    @_route(app, "/admins/<int:admin_id>/role", methods=["POST"])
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


    @_route(app, "/admins/<int:admin_id>/password", methods=["POST"])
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


    @_route(app, "/admins/<int:admin_id>/delete", methods=["POST"])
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

    @_route(app, "/degrade/clear", methods=["POST"])
    @login_required
    def degrade_clear():
        """2.1.1：解除只读降级。必须由拥有者手动点，并写清排查结论（进审计）。"""
        denied = _owner_only()
        if denied:
            return denied
        from ... import heartbeat
        note = (request.form.get("note") or "").strip()[:120]
        if not heartbeat.degrade_active():
            flash("当前不在降级状态，无需解除。", "info")
            return redirect(url_for("dashboard"))
        if heartbeat.clear_degrade(actor=session.get("admin", ""), note=note):
            flash("已解除只读降级，写操作恢复正常。请确认根因，避免再次连续崩溃。", "success")
        else:
            flash("解除失败：降级标记删不掉，请到数据目录手动删除 degraded.flag。", "error")
        return redirect(url_for("dashboard"))
