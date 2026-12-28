# -*- coding: utf-8 -*-
"""账号管理（列表 / 新建 / 编辑 / 保存 / 删除 / 踢下线 / 导入导出 / 批量 / 临时账号 / 额外授权目录）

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

    @_route(app, "/users")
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


    @_route(app, "/users/new")
    @login_required
    def user_new():
        # 1.9.7：新建时 user=None，模板对 user 为空的判断保持原样；
        # 有效期与限速字段在空值下显示为空 / 0（不限速）。
        return render_template("user_form.html", user=None, groups=db.list_groups(),
                               active="users")


    @_route(app, "/users/<int:user_id>/roots/add", methods=["POST"])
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


    @_route(app, "/users/<int:user_id>/roots/<int:root_id>/delete", methods=["POST"])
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


    @_route(app, "/users/<int:user_id>/edit")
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


    @_route(app, "/users/save", methods=["POST"])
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
                # 2.1.12（审查 P0-5）：改密 / 改权限 / 停用 / 换组后，旧会话的权限快照必须失效
                kicked = kick_user_everywhere(username)
                db.audit("user_update", username=session["admin"],
                         detail=f"更新账号 {username}，公钥 {len(public_keys)} 把"
                                + (f"，断开在线会话 {kicked} 个" if kicked else ""))
                flash("账号已更新。" + (f"已断开 {kicked} 个在线会话（新权限下次登录生效）。"
                                        if kicked else ""), "success")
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


    @_route(app, "/users/temp", methods=["POST"])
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


    @_route(app, "/users/<int:user_id>/delete", methods=["POST"])
    @login_required
    def user_delete(user_id: int):
        user = db.get_user(user_id)
        if not user:
            flash("账号不存在。", "error")
        else:
            kick_user_everywhere(user["username"])
            db.delete_user(user_id)
            db.audit("user_delete", username=session["admin"],
                     detail=f"删除账号 {user['username']}")
            flash(f"账号 {user['username']} 已删除。", "success")
        return redirect(url_for("users"))


    @_route(app, "/users/<int:user_id>/kick", methods=["POST"])
    @login_required
    def user_kick(user_id: int):
        user = db.get_user(user_id)
        if user:
            n = kick_user_everywhere(user["username"])
            flash(f"已断开 {n} 个在线会话。" if n else "该账号当前没有在线会话。", "success")
        return redirect(url_for("users"))


    @_route(app, "/users/batch", methods=["POST"])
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
                    kick_user_everywhere(user["username"])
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
                    kick_user_everywhere(user["username"])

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


    @_route(app, "/users/<int:user_id>/apply_template", methods=["POST"])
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


    @_route(app, "/users/export.csv")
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


    @_route(app, "/users/template.csv")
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


    @_route(app, "/users/import", methods=["GET", "POST"])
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


    # ------------------------------------------------------------ 2.0.14 账号生命周期
    @_route(app, "/accounts/lifecycle")
    @login_required
    def accounts_lifecycle():
        """到期提醒 / 空置清单 / 已停用账号一页看全，可直接停用或恢复。"""
        info = lifecycle.summary()
        for item in info["expiring"]:
            item["expire_text"], item["expire_class"] = accounts.status_text(item)
        return render_template("lifecycle.html", info=info, active="users")


    @_route(app, "/accounts/lifecycle/warn", methods=["POST"])
    @login_required
    def accounts_lifecycle_warn():
        """立即跑一次到期提醒（不等下一轮维护），用于人工确认通道是否可用。"""
        done = lifecycle.warn_expiring()
        db.audit("account_expiring", username=session["admin"],
                 detail="手动触发到期提醒：命中 %d 个账号" % len(done))
        flash("已提醒 %d 个即将到期账号（窗口 %d 天）。" % (len(done), lifecycle.warn_days()),
              "ok" if done else "info")
        return redirect(url_for("accounts_lifecycle"))


    @_route(app, "/accounts/lifecycle/<int:user_id>/disable", methods=["POST"])
    @login_required
    def accounts_lifecycle_disable(user_id):
        user = db.get_user(user_id)
        if not user:
            flash("账号不存在。", "error")
            return redirect(url_for("accounts_lifecycle"))
        lifecycle.disable(user_id, lifecycle.REASON_MANUAL,
                          actor=session.get("admin", ""))
        flash("已停用账号 %s（数据保留，可随时恢复）。" % user.get("username"), "ok")
        return redirect(url_for("accounts_lifecycle"))


    @_route(app, "/accounts/lifecycle/idle/disable", methods=["POST"])
    @login_required
    def accounts_lifecycle_disable_idle():
        days = _form_int("days", lifecycle.idle_days())
        done = lifecycle.disable_idle(days=days, dry_run=False)
        db.audit("account_disable", username=session["admin"],
                 detail="批量停用空置账号 %d 个（判定 %d 天）：%s"
                        % (len(done), days, ", ".join(done[:5]))[:200])
        flash("已停用 %d 个空置账号（判定 %d 天）。" % (len(done), days),
              "ok" if done else "info")
        return redirect(url_for("accounts_lifecycle"))


    @_route(app, "/accounts/lifecycle/<int:user_id>/restore", methods=["POST"])
    @login_required
    def accounts_lifecycle_restore(user_id):
        user = db.get_user(user_id)
        if not user:
            flash("账号不存在。", "error")
            return redirect(url_for("accounts_lifecycle"))
        lifecycle.restore(user_id, actor=session.get("admin", ""))
        flash("已恢复账号 %s。" % user.get("username"), "ok")
        return redirect(url_for("accounts_lifecycle"))
