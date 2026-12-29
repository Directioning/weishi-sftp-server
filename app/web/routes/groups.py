# -*- coding: utf-8 -*-
"""账号组与权限模板（列表 / 新建 / 编辑 / 保存 / 删除 / 目录迁移 / 权限模板）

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
from ... import batch, pathguard


def build(app, ctx):
    globals().update(ctx)
    # 2.0.6：只摊平名字，不覆盖 __name__ / __package__ 等模块元信息
    globals().update({k: v for k, v in vars(_helpers).items() if not k.startswith('__')})

    @_route(app, "/groups")
    @login_required
    def groups():
        items = db.list_groups()
        for item in items:
            item["usage"] = sftp_app.group_usage(item["root_dir"]) if os.path.isdir(item["root_dir"]) else 0
            item["volume"] = volume_info(item["root_dir"])
            # 2.1.28：大目录体验——只读扫描进度快照（不触发扫描），
            # 扫得慢/文件多时页面直接给一句可执行建议，扫的过程中显示「扫到哪了」。
            try:
                item["scan"] = storage.scan_status(item["root_dir"])
            except Exception:  # noqa: BLE001 - 进度读不到不该把列表页拖垮
                item["scan"] = {}
        return render_template("groups.html", groups=items, active="groups")


    @_route(app, "/groups/new")
    @login_required
    def group_new():
        return render_template("group_form.html", group=None, active="groups")


    @_route(app, "/groups/<int:group_id>/edit")
    @login_required
    def group_edit(group_id: int):
        group = db.get_group(group_id)
        if not group:
            flash("账号组不存在。", "error")
            return redirect(url_for("groups"))
        return render_template("group_form.html", group=group, active="groups")


    @_route(app, "/groups/save", methods=["POST"])
    @login_required
    def group_save():
        group_id = _form_int("group_id", 0)
        name = (request.form.get("name") or "").strip()
        root_dir = (request.form.get("root_dir") or "").strip().strip('"')
        quota_mb = _form_int("quota_mb", 0)
        group_max_sessions = max(0, _form_int("group_max_sessions", 0))
        # 2.0.1：账号组带宽共享池（KB/s，0 表示组不额外限速）
        group_max_kbps = max(0, _form_int("group_max_kbps", 0))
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
            # 2.1.12（审查 P0-4）：盘符根、系统目录、程序目录、数据目录一律拒绝
            danger = pathguard.check_root(root_dir)
            if danger:
                errors.append(danger)
            elif not os.path.isdir(root_dir):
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
        if group_max_kbps > 1048576:
            errors.append("组并发上限不能超过 1000（0 表示不限）。")
        existing = db.get_group_by_name(name)
        if existing and int(existing["id"]) != group_id:
            errors.append("账号组名称已存在。")
        if errors:
            for err in errors:
                flash(err, "error")
            group = {"id": group_id, "name": name, "root_dir": root_dir,
                     "permissions": perms, "quota_mb": quota_mb, "description": description,
                     "max_sessions": group_max_sessions, "max_kbps": group_max_kbps,
                     "upload_allow_exts": allow_raw, "upload_deny_exts": deny_raw}
            return render_template("group_form.html", group=group, active="groups"), 400

        if group_id:
            old = db.get_group(group_id)
            db.update_group(group_id, name=name, root_dir=root_dir, permissions=perms,
                            quota_mb=quota_mb, description=description,
                            max_sessions=group_max_sessions, max_kbps=group_max_kbps,
                            upload_allow_exts=allow_raw, upload_deny_exts=deny_raw)
            db.audit("group_update", username=session["admin"], detail=f"更新账号组 {name}")
            flash("账号组已更新。", "success")
        else:
            db.create_group(name, root_dir, perms, quota_mb, description,
                            max_sessions=group_max_sessions, max_kbps=group_max_kbps,
                            upload_allow_exts=allow_raw, upload_deny_exts=deny_raw)
            db.audit("group_create", username=session["admin"], detail=f"新建账号组 {name}")
            flash("账号组已创建。", "success")
        return redirect(url_for("groups"))


    @_route(app, "/groups/<int:group_id>/migrate", methods=["POST"])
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


    @_route(app, "/groups/<int:group_id>/delete", methods=["POST"])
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


    @_route(app, "/templates")
    @login_required
    def templates():
        return render_template("templates.html", items=db.list_perm_templates(),
                               users=db.list_users(), active="templates")


    @_route(app, "/templates/save", methods=["POST"])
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


    @_route(app, "/templates/<int:template_id>/delete", methods=["POST"])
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


    # ------------------------------------------------------------ 2.0.9 批量治理
    def _batch_filters() -> dict[str, Any]:
        """从表单里取筛选条件（预览与执行共用同一套，避免「看到的」和「改到的」不一致）。"""
        return {
            "group_id": _form_int("group_id", 0),
            "only_enabled": bool(request.form.get("only_enabled")),
            "expiring_days": max(0, _form_int("expiring_days", 0)),
            "protocol": (request.form.get("protocol") or "").strip().lower(),
            "max_sessions_from": max(0, _form_int("max_sessions_from", 0)),
            "max_sessions_to": max(0, _form_int("max_sessions_to", 0)),
        }

    def _batch_targets(template_id: int, filters: dict[str, Any]):
        template = db.get_perm_template(template_id)
        if not template:
            return None, None, []
        users = batch.select_users(db.list_users(), **filters)
        return template, users, batch.preview(users, template)

    @_route(app, "/templates/batch", methods=["GET", "POST"])
    @login_required
    def template_batch_preview():
        template_id = _form_int("template_id", 0) or _form_int("tpl", 0)
        filters = _batch_filters()
        template, users, plan = _batch_targets(template_id, filters)
        if not template:
            flash("请选择有效的权限模板。", "error")
            return redirect(url_for("templates"))
        return render_template("batch_preview.html", templates=db.list_perm_templates(),
                               groups=db.list_groups(), template=template,
                               plan=plan, filters=filters, active="templates")


    @_route(app, "/templates/batch/apply", methods=["POST"])
    @login_required
    def template_batch_apply():
        template_id = _form_int("template_id", 0)
        filters = _batch_filters()
        template, users, plan = _batch_targets(template_id, filters)
        if not template:
            flash("请选择有效的权限模板。", "error")
            return redirect(url_for("templates"))
        if not plan["items"]:
            flash("筛选条件下没有命中任何账号。", "error")
            return redirect(url_for("templates"))
        if not plan["changed"]:
            flash(f"命中 {plan['count']} 个账号，但它们的权限已经与模板「{plan['template']}」一致，无需改动。",
                  "success")
            return redirect(url_for("batches"))
        result = batch.apply_template(users, template, session["admin"], ip=_client_ip())
        if result["failed"]:
            flash(f"{result['summary']}（批次 {result['batch_no']}，可在批次记录里回滚）", "error")
        else:
            flash(f"{result['summary']}（批次 {result['batch_no']}，可在批次记录里一键回滚）", "success")
        return redirect(url_for("batches"))


    @_route(app, "/batches")
    @login_required
    def batches():
        items = batch.list_batches(limit=100)
        return render_template("batches.html", items=items, active="batches")


    @_route(app, "/batches/<batch_no>")
    @login_required
    def batch_detail(batch_no: str):
        job = batch.get_batch(batch_no)
        if not job:
            flash("批次不存在。", "error")
            return redirect(url_for("batches"))
        return render_template("batch_detail.html", job=batch.describe_batch(job),
                               raw=job, active="batches")


    @_route(app, "/batches/<batch_no>/rollback", methods=["POST"])
    @login_required
    def batch_rollback(batch_no: str):
        result = batch.rollback(batch_no, session["admin"], ip=_client_ip())
        flash(result.get("summary") or result.get("detail") or "回滚未执行。",
              "success" if result.get("ok") and not result.get("failed") else "error")
        return redirect(url_for("batch_detail", batch_no=batch_no))


    @_route(app, "/batches/<batch_no>/items.csv")
    @login_required
    def batch_items_csv(batch_no: str):
        job = batch.get_batch(batch_no)
        if not job:
            abort(404)
        data = batch.items_csv(job).encode("utf-8-sig")
        return Response(data, mimetype="text/csv; charset=utf-8", headers={
            "Content-Disposition": 'attachment; filename="batch-%s.csv"' % batch_no})

