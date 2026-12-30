# -*- coding: utf-8 -*-
"""总览与实时接口（总览 / 状态 / 存储趋势 / 系统负载 / 传输 / healthz / 帮助）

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

    @_route(app, "/")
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
            from ... import alerts
            data["alert_health"] = alerts.health()
        except Exception:  # noqa: BLE001 - 告警状态取不到不影响总览
            data["alert_health"] = None
        # 1.9.6：维护线程在干什么、磁盘还剩多少、自动备份有没有落下，总览页一眼可见
        data["maintenance"] = (runtime.maintenance_status() if runtime is not None else
                               {"running": False, "healthy": True, "tasks": {}})
        # 2.1.1：心跳/启动原因/看门狗/降级，一张卡说清「它自己能不能活下来」
        from ... import heartbeat as _heartbeat
        data["heartbeat"] = (runtime.heartbeat_summary() if runtime is not None
                             else _heartbeat.summary())
        # 2.1.3：健康日报（今天的结论 + 最近 7 天）
        try:
            from ... import dailyreport as _dailyreport
            data["daily"] = _dailyreport.summary()
        except Exception:  # noqa: BLE001 - 日报摘要取不到不影响总览
            data["daily"] = {}
        disk_paths = [("数据目录", str(DATA_DIR))]
        try:
            for group in db.list_groups():
                disk_paths.append((f"账号组「{group['name']}」", str(group["root_dir"])))
        except Exception:  # noqa: BLE001
            pass
        data["low_disks"] = diskguard.low_disk_report(disk_paths)
        # 2.1.56：端口联动自检——设置值 / 实际监听 / 客户端最近连的端口摆在一张表上。
        # 只读比对，不做连通探测，不改任何设置；取不到就整块不显示，绝不影响总览。
        try:
            from ... import portlink as _portlink
            # 管理台「实际监听」直接用本请求的 SERVER_PORT：这条 TCP 连接就是服务端在
            # 那个端口上 accept 到的，比读配置更可信；host 取运行时的 bind 值。
            web_host = str(getattr(runtime, "web_host", "") or "")
            web_port = str(request.environ.get("SERVER_PORT") or "")
            # 2.1.57：带上本次启动的端口记账，用来判断「核对做完了没有」——
            # 某段服务没起来就没报到，那不是「没变化」，得在页面上说清。
            try:
                boot = _heartbeat.read_boot()
            except Exception:  # noqa: BLE001 - 记账读不到就按「核对未知」显示
                boot = {}
            data["portlink"] = _portlink.check(
                db.get_settings(),
                {"sftp": {"host": status.get("host"), "port": status.get("port"),
                          "running": bool(status.get("running"))},
                 "ftp": {"host": ftp_status.get("host"), "port": ftp_status.get("port"),
                         "running": bool(ftp_status.get("running"))},
                 "web": {"host": web_host, "port": web_port, "running": True}},
                {"sftp": _portlink.last("sftp"), "ftp": _portlink.last("ftp"),
                 "web": {"port": web_port}},
                boot=boot)
        except Exception:  # noqa: BLE001 - 自检取不到不影响总览
            data["portlink"] = None
        # 2.1.61：端口留痕三源合并——boot.json 的重启前后实际监听 + 审计的 port_changed
        # 与「保存设置改了监听」明细，摆成一条时间线。只读；取不到就整块不显示。
        try:
            from ... import porttrace as _porttrace
            try:
                _boot = _heartbeat.read_boot()
            except Exception:  # noqa: BLE001 - 记账读不到就按「只有审计」显示
                _boot = {}
            data["porttrace"] = _porttrace.timeline(
                boot=_boot, audit=db.list_port_audit(_porttrace.AUDIT_MAX))
        except Exception:  # noqa: BLE001 - 留痕取不到不影响总览
            data["porttrace"] = None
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


    @_route(app, "/api/status")
    @login_required
    def api_status():
        status = sftp_app.status()
        status["sessions"] = len(sftp_app.online_sessions()) + len(ftp_app.online_sessions())
        status["guard"] = guard.snapshot()
        status["ftp"] = ftp_app.status()
        return jsonify(status)


    @_route(app, "/api/transfers")
    @login_required
    def api_transfers():
        """1.9.7：正在传输的文件列表，总览页每 2 秒轮询一次。"""
        return jsonify({"items": transfers.snapshot(), "summary": transfers.summary()})


    @_route(app, "/api/system/stats")
    @login_required
    def api_system_stats():
        """后台线程每 2 秒采样一次；接口只读缓存，避免多个页面互相干扰采样间隔。"""
        return jsonify(METRICS.snapshot())


    @_route(app, "/api/storage/history")
    @login_required
    def api_storage_history():
        kind = (request.args.get("range") or "day").strip().lower()
        if kind not in {"day", "week", "month", "year"}:
            kind = "day"
        return jsonify(build_storage_history(kind))


    @_route(app, "/help")
    @login_required
    def help_page():
        """功能说明：集中说明 1.6.9/1.6.9.x 新增安全能力与操作路径。"""
        return render_template("help.html", active="help")


    @_route(app, "/healthz")
    def healthz():
        """2.0.6：探针从「永远 200」升级为真实健康结论（bad 时 503，便于负载均衡摘流量）。"""
        from ... import metrics as _metrics
        payload, code = _metrics.health(runtime)
        payload["ok"] = code == 200
        payload["sftp"] = sftp_app.is_running()
        return jsonify(payload), code


