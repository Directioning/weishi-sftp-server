# -*- coding: utf-8 -*-
"""可观测性页与对外探针（2.0.6）。

* `/metrics`：Prometheus 文本指标，供监控平台拉取；2.1.13 起「内网」不再算信任边界——
  没配 `metrics_token` 时只放行回环地址，配了则一律要求请求头里的令牌
  （`Authorization: Bearer` 或 `X-Metrics-Token`，不接受 `?token=`）；
* `/healthz`：健康探针（实现在 dashboard.py 里，2.0.6 起按真实状态返回 200/503）；
* `/observe`：管理台「可观测性」页，展示指标预览、告警分级与投递轨迹、静默与测试。
"""
from __future__ import annotations
import hmac as _hmac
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

    def _is_loopback():
        """只认 TCP 层的对端地址，不看 X-Forwarded-For（那个头谁都能伪造）。"""
        addr = (request.remote_addr or "").strip().lower()
        return addr in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost")

    def _metrics_allowed():
        """2.1.13：没配令牌时只放行回环地址；配了令牌一律要请求头里的令牌。

        「内网」不是信任边界——同网段任何一台被攻陷的设备都能拉指标，
        指标里含账号数、在线会话、流量，足够做侦察。所以：
        * 令牌只认请求头（`Authorization: Bearer` 或 `X-Metrics-Token`），
          不再接受 `?token=`，避免令牌进代理日志；
        * 比较用 `compare_digest`，不做前缀短路。
        """
        try:
            token = (db.get_setting("metrics_token") or "").strip()
        except Exception:  # noqa: BLE001
            token = ""
        if not token:
            return _is_loopback()
        given = (request.headers.get("X-Metrics-Token") or "").strip()
        if not given:
            auth = (request.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                given = auth[7:].strip()
        if not given:
            return False
        return _hmac.compare_digest(given.encode("utf-8"), token.encode("utf-8"))

    @_route(app, "/metrics")
    def metrics_endpoint():
        """Prometheus 文本指标（不经过登录，用可选的 metrics_token 保护）。"""
        if not _metrics_allowed():
            return Response(
                "forbidden\n# 2.1.13：/metrics 默认只允许本机拉取；"
                "要从其他机器拉，请在「系统设置 → 监控与可观测性」里配置 metrics_token，"
                "并在请求头里带 Authorization: Bearer <token> 或 X-Metrics-Token: <token>\n",
                status=403, mimetype="text/plain")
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
        from ... import thresholds as _thresholds
        return render_template(
            "observe.html", active="observe",
            metrics_text="\n".join(preview[:limit]), metrics_total=len(preview),
            metrics_data=data, alert_info=alert_info,
            trace_rows=_alerts.trace(40), dead_rows=_alerts.dead_letters(20),
            level_text=_alerts.LEVEL_TEXT, severity=_alerts.SEVERITY,
            event_text=_alerts.ALERT_EVENTS,
            threshold_rows=_thresholds.evaluate(data),
            rota=_alerts.rota_info(),
            group_stats=data.get("group_stats") or [],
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

    @_route(app, "/observe/thresholds", methods=["POST"])
    @login_required
    def observe_threshold_check():
        """2.0.11：立即按当前阈值判定一次，越线发告警、恢复发「已恢复」。"""
        from ... import thresholds as _thresholds
        result = _thresholds.check_and_notify()
        raised = result.get("raised") or []
        resolved = result.get("resolved") or []
        db.audit("threshold_check", username=session.get("admin", ""), ip=_client_ip(),
                 detail="越线 %d 项，恢复 %d 项" % (len(raised), len(resolved)))
        if raised:
            flash("阈值检查完成：%d 项越线（%s），已按分级规则发告警" % (
                len(raised), "、".join(raised)), "warn")
        elif resolved:
            flash("阈值检查完成：%d 项已恢复" % len(resolved), "ok")
        else:
            flash("阈值检查完成：全部正常", "ok")
        return redirect(url_for("observe_page"))

    @_route(app, "/observe/rota", methods=["POST"])
    @login_required
    def observe_rota_advance():
        """2.0.11：值班轮值快速切到下一位（等价于把偏移 +1 周）。"""
        from ... import alerts as _alerts
        members = _alerts.rota_members()
        if not members:
            flash("值班轮值表还是空的，请先在「系统设置 → 安全告警」里填写", "err")
            return redirect(url_for("observe_page"))
        try:
            offset = int(db.get_setting("alert_rota_offset") or 0)
        except (TypeError, ValueError):
            offset = 0
        offset = (offset + 1) % max(1, len(members))
        db.set_settings({"alert_rota_offset": str(offset)})
        info = _alerts.rota_info()
        db.audit("alert_rota_advance", username=session.get("admin", ""), ip=_client_ip(),
                 detail="轮值切至 %s" % (info.get("duty") or "-"))
        flash("轮值已切到下一位：%s" % (info.get("duty") or "（轮值表为空）"), "ok")
        return redirect(url_for("observe_page"))
