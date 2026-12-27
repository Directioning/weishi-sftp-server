# -*- coding: utf-8 -*-
"""文件浏览、回收站与版本历史（浏览 / 建目录 / 哈希 / 回收站 / 版本快照）

1.9.18（审查意见 #58）从 app/web.py 拆分，URL 与 endpoint 名保持不变。
`build(app, ctx)` 把拆分前 create_app 的局部变量注入本模块命名空间，
因此下面的路由函数体与拆分前逐字一致。
"""
from __future__ import annotations
import logging

from flask import (Response, abort, current_app, flash, g, jsonify, redirect,
                   render_template, request, send_file, send_from_directory, session,
                   url_for)

from . import route as _route
from .. import helpers as _helpers

log = logging.getLogger("files")


def build(app, ctx):
    globals().update(ctx)
    globals().update(vars(_helpers))

    @_route(app, "/versions")
    @login_required
    def versions():
        group = (request.args.get("group") or "").strip()
        keyword = (request.args.get("q") or "").strip()
        items = protection.list_versions(group, keyword, 300)
        return render_template("versions.html", items=items, groups=db.list_groups(),
                               group_filter=group, keyword=keyword, active="versions")


    @_route(app, "/versions/<int:snap_id>/download")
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


    @_route(app, "/versions/<int:snap_id>/restore", methods=["POST"])
    @login_required
    def version_restore(snap_id: int):
        ok, msg = protection.restore_version(snap_id, {"username": session["admin"]})
        flash(msg, "success" if ok else "error")
        return redirect(url_for("versions", group=request.form.get("group", ""),
                                q=request.form.get("q", "")))


    @_route(app, "/versions/<int:snap_id>/delete", methods=["POST"])
    @login_required
    def version_delete(snap_id: int):
        ok, msg = protection.delete_version(snap_id, {"username": session["admin"]})
        flash(msg, "success" if ok else "error")
        return redirect(url_for("versions", group=request.form.get("group", ""),
                                q=request.form.get("q", "")))


    @_route(app, "/files/hash", methods=["GET", "POST"])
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


    @_route(app, "/recycle")
    @login_required
    def recycle():
        items = db.list_recycle(300)
        for item in items:
            item["size_text"] = _human_size(int(item.get("size") or 0))
        return render_template("recycle.html", items=items, active="recycle")


    @_route(app, "/recycle/restore", methods=["POST"])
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


    @_route(app, "/recycle/delete", methods=["POST"])
    @login_required
    def recycle_delete():
        item_id = _form_int("item_id", 0)
        item = db.get_recycle_item(item_id)
        if item:
            try:
                Path(str(item.get("stored_path") or "")).unlink(missing_ok=True)
            except Exception:
                log.debug("files.py:141 except Exception:", exc_info=True)
            db.delete_recycle_item(item_id)
            db.audit("recycle", username=session["admin"],
                     detail=f"永久清除回收站记录 #{item_id}")
            flash("已从回收站永久清除。", "success")
        return redirect(url_for("recycle"))


    @_route(app, "/browse")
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


    @_route(app, "/api/browse")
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


    @_route(app, "/api/browse/mkdir", methods=["POST"])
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


    @_route(app, "/browse/mkdir", methods=["POST"])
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
