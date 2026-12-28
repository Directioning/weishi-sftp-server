# -*- coding: utf-8 -*-
"""安装与升级页（2.0.10）。

* ``/upgrade``：升级向导——当前版本、会保留什么、四步流程、预检结果、快照与台账；
* ``/upgrade/snapshot``：创建升级前快照（设置 + 版本元信息，打包版含 exe）；
* ``/upgrade/rollback``：按快照把设置写回去，并把上一版 exe 暂存到 ``restore/``；
* ``/upgrade/selfcheck``：跑升级后五项自检。

页面本身只读：预检在打开页面时实时算，不写库；只有三个 POST 动作会落快照 / 台账。
"""
from __future__ import annotations

from . import route as _route
from .. import helpers as _helpers


def build(app, ctx):
    globals().update(ctx)
    globals().update({k: v for k, v in vars(_helpers).items() if not k.startswith("__")})

    def _statuses():
        out = {}
        try:
            out["sftp"] = sftp_app.status()
        except Exception:  # noqa: BLE001 - 服务状态取不到不影响页面
            out["sftp"] = {}
        try:
            out["ftp"] = ftp_app.status()
        except Exception:  # noqa: BLE001
            out["ftp"] = {}
        return out

    @_route(app, "/upgrade")
    @login_required
    def upgrade_page():
        """升级向导页：计划 + 预检 + 快照清单 + 台账 + 回退演练。"""
        from ... import upgrade as _upgrade
        from ... import rollback_drill as _drill
        statuses = _statuses()
        return render_template(
            "upgrade.html", active="upgrade",
            plan=_upgrade.plan(), preflight=_upgrade.preflight(),
            self_check=_upgrade.self_check(statuses),
            journal_rows=_upgrade.journal(30),
            drill_info=_drill.summary())

    @_route(app, "/upgrade/drill", methods=["POST"])
    @login_required
    def upgrade_drill():
        """2.1.9：在副本上演练一次回退，主机什么都不动。"""
        from ... import rollback_drill as _drill
        name = (request.form.get("snapshot") or "").strip()
        result = _drill.drill(name, actor=session.get("admin", "system"))
        if not result.get("ok"):
            flash("演练没法开始：%s" % (result.get("detail") or "未知原因"), "err")
            return redirect(url_for("upgrade_page"))
        counts = result.get("counts") or {}
        flash("演练完成：%s（正常 %d / 注意 %d / 异常 %d）%s"
              % (result.get("level_text"), counts.get("ok", 0), counts.get("warn", 0),
                 counts.get("bad", 0),
                 "；主机未改动，副本已清理" if result.get("cleaned") else "；副本清理失败，可手动删"),
              "err" if counts.get("bad") else "ok")
        return redirect(url_for("upgrade_page"))

    @_route(app, "/upgrade/drill/promote", methods=["POST"])
    @login_required
    def upgrade_drill_promote():
        """2.1.9：演练通过后一键转正，把演练结论提交为真回退。"""
        from ... import rollback_drill as _drill
        name = (request.form.get("snapshot") or "").strip()
        result = _drill.promote(name, actor=session.get("admin", "system"))
        if not result.get("ok"):
            flash("没有转正：%s" % (result.get("detail") or "未知原因"), "err")
            return redirect(url_for("upgrade_page"))
        flash("演练转正完成：快照 %s，改写设置 %d 项。%s"
              % (result.get("snapshot"), len(result.get("changed") or []),
                 result.get("note") or ""), "ok")
        return redirect(url_for("upgrade_page"))

    @_route(app, "/upgrade/snapshot", methods=["POST"])
    @login_required
    def upgrade_snapshot():
        """创建升级前快照。"""
        from ... import upgrade as _upgrade
        label = (request.form.get("label") or "manual").strip() or "manual"
        result = _upgrade.create_snapshot(label)
        if result.get("ok"):
            meta = result.get("meta") or {}
            db.audit("upgrade_snapshot", username=session.get("admin", ""), ip=_client_ip(),
                     detail="创建升级快照 %s（设置 %d 项）"
                            % (meta.get("name"), int(meta.get("settings_count") or 0)))
            flash("已创建快照 %s（设置 %d 项%s）"
                  % (meta.get("name"), int(meta.get("settings_count") or 0),
                     "，含当前 exe" if (meta.get("exe") or {}).get("size") else ""), "ok")
        else:
            flash("创建快照失败：%s" % (result.get("detail") or "未知原因"), "err")
        return redirect(url_for("upgrade_page"))

    @_route(app, "/upgrade/rollback", methods=["POST"])
    @login_required
    def upgrade_rollback():
        """按快照回滚设置（并把上一版 exe 暂存下来）。"""
        from ... import upgrade as _upgrade
        name = (request.form.get("snapshot") or "").strip()
        restore_db = bool(request.form.get("restore_db"))
        result = _upgrade.rollback(name, restore_db=restore_db)
        if not result.get("ok"):
            flash("未回滚：%s" % (result.get("detail") or "原因未知"), "err")
            return redirect(url_for("upgrade_page"))
        db.audit("upgrade_rollback", username=session.get("admin", ""), ip=_client_ip(),
                 detail="回滚到快照 %s，改写设置 %d 项%s"
                        % (result.get("snapshot"), len(result.get("changed") or []),
                           "，数据库已排入回退队列" if result.get("db_staged") else ""))
        changed = result.get("changed") or []
        flash("已回滚到快照 %s：%s。%s"
              % (result.get("snapshot"),
                 ("改写设置 %d 项（%s）" % (len(changed), "、".join(changed[:8])))
                 if changed else "设置与快照一致，无需改动",
                 result.get("note") or ""), "ok")
        return redirect(url_for("upgrade_page"))

    @_route(app, "/upgrade/selfcheck", methods=["POST"])
    @login_required
    def upgrade_selfcheck():
        """跑一次升级后自检并把结论写台账。"""
        from ... import upgrade as _upgrade
        report = _upgrade.self_check(_statuses())
        counts = report.get("counts") or {}
        db.audit("upgrade_selfcheck", username=session.get("admin", ""), ip=_client_ip(),
                 detail="升级自检：%s（正常 %d / 注意 %d / 异常 %d）"
                        % (report.get("overall_text"), counts.get("ok", 0),
                           counts.get("warn", 0), counts.get("bad", 0)),
                 success=not counts.get("bad"))
        bad = [it["name"] for it in report.get("items") or [] if it["status"] == "bad"]
        flash("自检完成：%s%s" % (report.get("overall_text"),
                                 ("，异常项：" + "、".join(bad)) if bad else ""),
              "err" if bad else "ok")
        return redirect(url_for("upgrade_page"))
