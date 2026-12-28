# -*- coding: utf-8 -*-
"""审计与合规报表（2.0.3）：生成 / 下载 / 删除 / 投递 / 投递轨迹。

页面只做四件事：选周期生成、下载成品、按通道投递、看投递轨迹。
统计与渲染全部在 `app/report.py`，这里只负责把结果喂给模板。
"""
from __future__ import annotations
import logging

from flask import (abort, current_app, flash, g, redirect, render_template, request,
                   send_file, session, url_for)

from . import route as _route
from .. import helpers as _helpers

log = logging.getLogger("reports")


def build(app, ctx):
    globals().update(ctx)
    # 2.0.6：只摊平名字，不覆盖 __name__ / __package__ 等模块元信息
    globals().update({k: v for k, v in vars(_helpers).items() if not k.startswith('__')})

    @_route(app, "/reports")
    @login_required
    def reports_page():
        try:
            items = report.list_reports()
        except Exception:  # noqa: BLE001
            log.exception("读取报表目录失败")
            items = []
        return render_template("reports.html", items=items,
                               state=report.schedule_state(),
                               deliveries=report.deliveries(20),
                               periods=report.PERIOD_CHOICES,
                               summary=report.summary(),
                               active="reports")

    @_route(app, "/reports/generate", methods=["POST"])
    @login_required
    def reports_generate():
        period = (request.form.get("period") or "month").strip()
        if period not in report.PERIOD_CHOICES:
            flash("不支持的报表周期", "error")
            return redirect(url_for("reports_page"))
        result = report.generate(period, make_pdf=True)
        if not result.get("ok"):
            flash("生成失败：" + "；".join(result.get("errors") or ["未知原因"])[:300], "error")
        else:
            note = f"已生成 {result['name']}（{len(result['files'])} 个文件）"
            if result.get("errors"):
                note += "；提示：" + result["errors"][0]
            flash(note, "ok")
        return redirect(url_for("reports_page"))

    @_route(app, "/reports/download/<name>/<fmt>")
    @login_required
    def reports_download(name, fmt):
        if fmt not in ("xlsx", "html", "pdf"):
            abort(404)
        folder = report.report_dir()
        target = folder / f"{name}.{fmt}"
        if not target.exists():
            abort(404)
        # 2.0.13：报表下载也留痕（下载了哪份、多大），与检索 / 导出同一口径
        try:
            db.audit("audit_query", username=session.get("admin", ""), ip=_client_ip(),
                     detail=("下载报表：%s.%s，%d 字节"
                             % (name, fmt, int(target.stat().st_size)))[:400])
        except Exception:  # noqa: BLE001 - 留痕失败不影响下载
            log.debug("写报表下载留痕失败", exc_info=True)
        return send_file(str(target), as_attachment=True, download_name=target.name)

    @_route(app, "/reports/delete", methods=["POST"])
    @login_required
    def reports_delete():
        name = (request.form.get("name") or "").strip()
        if not name:
            flash("缺少报表名", "error")
            return redirect(url_for("reports_page"))
        removed = report.delete_report(name)
        db.audit("report_delete", username=session.get("admin", ""),
                 ip=_client_ip(), detail=f"删除审计报表 {name}（{removed} 个文件）")
        flash(f"已删除 {name}" if removed else "文件已不存在", "ok" if removed else "error")
        return redirect(url_for("reports_page"))

    @_route(app, "/reports/deliver", methods=["POST"])
    @login_required
    def reports_deliver():
        name = (request.form.get("name") or "").strip()
        if not name:
            flash("缺少报表名", "error")
            return redirect(url_for("reports_page"))
        result = report.deliver(name)
        if result.get("ok"):
            flash(f"{name} 已投递成功", "ok")
        else:
            flash("投递失败：" + "；".join(result.get("errors") or ["未配置通道"])[:300], "error")
        return redirect(url_for("reports_page"))

    @_route(app, "/reports/run-schedule", methods=["POST"])
    @login_required
    def reports_run_schedule():
        result = report.run_scheduled(force=True)
        if result.get("ok"):
            flash(f"已按定时配置生成 {result.get('name', '')}", "ok")
        else:
            flash("生成失败：" + "；".join(result.get("errors") or ["未知原因"])[:300], "error")
        return redirect(url_for("reports_page"))

    @_route(app, "/onepager/export", methods=["POST"])
    @login_required
    def onepager_export():
        """2.1.8：日报 + 体检 + 备份验真合并成一页（HTML 可打印 / Markdown）。

        这是在「交报表」的场景里最小的一份，所以放在报表组；写入与断点续打都在
        `app/onepager.py`，这里只负责取格式参数、把成品当附件发回去。
        """
        from ... import onepager as _onepager
        result = _onepager.export((request.form.get("fmt") or "html").strip().lower())
        if not result.get("ok"):
            flash("单页导出失败：%s%s" % (result.get("error", "未知原因"),
                                        "（中间态已保留，重试会接着写完）" if result.get("resumable") else ""),
                  "error")
            return redirect(url_for("health_page"))
        return send_file(result["path"], as_attachment=True, download_name=result["name"])
