# -*- coding: utf-8 -*-
"""可观测性页与对外探针（2.0.6）。

* `/metrics`：Prometheus 文本指标，供监控平台拉取；配置了 `metrics_token`
  时要求 `?token=` 或 `Authorization: Bearer` 匹配；
* `/healthz`：健康探针（实现在 dashboard.py 里，2.0.6 起按真实状态返回 200/503）；
* `/observe`：管理台「可观测性」页，展示指标预览、告警分级与投递轨迹、静默与测试。
"""
from __future__ import annotations
import time
from flask import (Response, abort, current_app, flash, g, jsonify, redirect,
                   render_template, request, send_file, send_from_directory, session,
                   url_for)

from . import route as _route
from .. import helpers as _helpers


def build(app, ctx):
    globals().update(ctx)
    # 2.0.6：只摊平名字，不覆盖 __name__ / __package__ 等模块元信息
    globals().update({k: v for k, v in vars(_helpers).items() if not k.startswith('__')})

    def _metrics_allowed():
        try:
            token = (db.get_setting("metrics_token") or "").strip()
        except Exception:  # noqa: BLE001
            token = ""
        if not token:
            return True
        given = (request.args.get("token") or "").strip()
        if not given:
            auth = (request.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                given = auth[7:].strip()
        return given == token

    @_route(app, "/metrics")
    def metrics_endpoint():
        """Prometheus 文本指标（不经过登录，用可选的 metrics_token 保护）。"""
        if not _metrics_allowed():
            return Response("forbidden\n", status=403, mimetype="text/plain")
        from ... import metrics as _metrics
        body = _metrics.render(runtime)
        return Response(body, mimetype="text/plain; version=0.0.4; charset=utf-8")

    @_route(app, "/observe")
    @login_required
    def observe_page():
        """管理台可观测性页：指标预览 + 告警分级 / 静默 / 投递轨迹。"""
        from ... import alerts as _alerts, metrics as _metrics
        data = _metrics.collect(runtime)
        text = _metrics.render(runtime)
        preview = text.splitlines()
        try:
            limit = max(10, min(int(request.args.get("lines") or 60), 400))
        except ValueError:
            limit = 60
        alert_info = _alerts.health()
        return render_template(
            "observe.html", active="observe",
            metrics_text="\n".join(preview[:limit]), metrics_total=len(preview),
            metrics_data=data, alert_info=alert_info,
            trace_rows=_alerts.trace(40), dead_rows=_alerts.dead_letters(20),
            level_text=_alerts.LEVEL_TEXT, severity=_alerts.SEVERITY,
            event_text=_alerts.ALERT_EVENTS,
            min_severity=(db.get_setting("alert_min_severity") or "P3"),
            metrics_token=(db.get_setting("metrics_token") or "") != "",
            health_payload=_metrics.health(runtime)[0])

    @_route(app, "/observe/silence", methods=["POST"])
    @login_required
    def observe_silence():
        """静默 / 解除静默告警出口。"""
        from ... import alerts as _alerts
        try:
            minutes = int((request.form.get("minutes") or "0").strip() or 0)
        except ValueError:
            minutes = 0
        minutes = max(0, min(minutes, 24 * 60))
        reason = (request.form.get("reason") or "").strip()[:100]
        until = _alerts.silence(minutes, reason)
        db.audit("alert_silence", username=session.get("admin", ""), ip=_client_ip(),
                 detail=("静默 %s 分钟（%s）" % (minutes, reason or "-")) if minutes
                 else "解除静默")
        if minutes:
            flash("告警已静默 %s 分钟，截止 %s" % (
                minutes, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(until))), "ok")
        else:
            flash("告警静默已解除", "ok")
        return redirect(url_for("observe_page"))

    @_route(app, "/observe/test-alert", methods=["POST"])
    @login_required
    def observe_test_alert():
        """按当前分级规则手工发一条测试告警。"""
        from ... import alerts as _alerts
        ok, message = _alerts.test_alert()
        db.audit("alert_test", username=session.get("admin", ""), ip=_client_ip(),
                 detail=message[:200], success=bool(ok))
        flash(message, "ok" if ok else "err")
        return redirect(url_for("observe_page"))
