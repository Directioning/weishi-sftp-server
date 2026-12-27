# -*- coding: utf-8 -*-
"""前后端接口（全局快速搜索）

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

    @_route(app, "/api/quick-search")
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
