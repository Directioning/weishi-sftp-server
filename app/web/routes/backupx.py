# -*- coding: utf-8 -*-
"""备份台账的本地操作（2.1.0）

从 ops.py 拆出来的一小段：备份目录里直接选一份做验真 / 演练 / 暂存恢复，不必先下载再上传。
ops.py 已经到 600 行上限（审查意见 #58 的行数红线），新功能单独成模块。

`build(app, ctx)` 与其它分组一致：ctx 由 create_app 注入，endpoint 名沿用函数名，
模板里 url_for('backup_verify') / ('backup_drill_local') / ('backup_restore_local') 直接可用。
"""
from __future__ import annotations

import os

from flask import flash, redirect, request, session, url_for

from . import route as _route
from .. import helpers as _helpers


def build(app, ctx):
    globals().update(ctx)
    globals().update({k: v for k, v in vars(_helpers).items() if not k.startswith('__')})

    def _backup_file_by_name(name: str):
        """按文件名在备份目录里找一份备份；只接受纯文件名，禁止路径穿越。"""
        from ... import autobackup
        name = (name or "").strip()
        if not name or os.path.basename(name) != name:
            return None, "备份文件名不合法。"
        target = autobackup.backup_dir() / name
        if not target.exists() or not target.is_file():
            return None, f"备份目录里没有 {name}，可能已被清理。"
        return target, ""

    @_route(app, "/backup/verify", methods=["POST"])
    @login_required
    def backup_verify():
        """对备份目录里的某一份（默认最新一份）真跑一次恢复演练并记账。"""
        denied = _owner_only()
        if denied:
            return denied
        from ... import backupwatch
        name = (request.form.get("name") or "").strip()
        if name:
            target, err = _backup_file_by_name(name)
            if err:
                flash(err, "error")
                return redirect(url_for("backup_page"))
            record = backupwatch.verify_file(target)
        else:
            record = backupwatch.verify_latest(force=True)
            if record is None:
                flash("备份目录里还没有备份，先让自动备份跑一次。", "error")
                return redirect(url_for("backup_page"))
        backupwatch.notify()
        detail = f"手工验真：{record.get('checks', 0)} 项检查，{record.get('seconds', 0)} 秒"
        if record.get("detail"):
            detail += f"，{record['detail']}"
        db.audit("backup_verify", username=session["admin"], ip=_client_ip(),
                 path=record.get("name", ""), detail=detail[:400],
                 success=bool(record.get("ok")))
        if record.get("ok"):
            flash(f"{record['name']} 验真通过：{record['checks']} 项检查全过，可以直接用于恢复。",
                  "success")
        else:
            flash(f"{record['name']} 验真未通过：{record.get('detail') or '未知原因'}"[:200],
                  "error")
        return redirect(url_for("backup_page"))

    @_route(app, "/backup/drill-local", methods=["POST"])
    @login_required
    def backup_drill_local():
        """直接对备份目录里的某一份做演练，不必先下载再上传。"""
        denied = _owner_only()
        if denied:
            return denied
        from ... import backupwatch
        target, err = _backup_file_by_name(request.form.get("name", ""))
        if err:
            flash(err, "error")
            return redirect(url_for("backup_page"))
        record = backupwatch.verify_file(target)
        db.audit("backup_restore_drill", username=session["admin"], ip=_client_ip(),
                 path=target.name,
                 detail=(f"本地演练 {target.name}：{record.get('checks', 0)} 项检查，"
                         f"{record.get('seconds', 0)} 秒，"
                         f"{'通过' if record.get('ok') else '未通过'}")[:400],
                 success=bool(record.get("ok")))
        if record.get("ok"):
            flash(f"{target.name} 演练通过，{record['checks']} 项检查全过，生产数据未改动。",
                  "success")
        else:
            flash(f"{target.name} 演练未通过：{record.get('detail') or '未知原因'}"[:200], "error")
        return redirect(url_for("backup_page"))

    @_route(app, "/backup/offsite", methods=["POST"])
    @login_required
    def backup_offsite_mark():
        """2.1.21：登记「备份已经拷到别处」，把异地留档提醒恢复掉。"""
        denied = _owner_only()
        if denied:
            return denied
        from ... import backupwatch
        note = (request.form.get("note") or "").strip()[:120]
        result = backupwatch.mark_offsite(note=note, actor=session["admin"])
        flash(f"已登记异地留档：{result['date']}。提醒周期 "
              f"{backupwatch.offsite_days()} 天后重新催。", "success")
        return redirect(url_for("backup_page"))

    @_route(app, "/backup/restore-local", methods=["POST"])
    @login_required
    def backup_restore_local():
        """从备份目录直接暂存一份恢复包（重启后生效），省掉下载再上传。"""
        denied = _owner_only()
        if denied:
            return denied
        from ... import backup as backup_mod
        target, err = _backup_file_by_name(request.form.get("name", ""))
        if err:
            flash(err, "error")
            return redirect(url_for("backup_page"))
        if (request.form.get("confirm") or "").strip().upper() != "RESTORE":
            flash("请输入 RESTORE 以确认恢复操作。", "error")
            return redirect(url_for("backup_page"))
        try:
            manifest = backup_mod.stage_restore(target.read_bytes())
        except backup_mod.BackupError as exc:
            db.audit("backup_restore_stage", username=session["admin"], ip=_client_ip(),
                     path=target.name, detail=f"暂存失败：{exc}"[:200], success=False)
            flash(str(exc), "error")
            return redirect(url_for("backup_page"))
        db.audit("backup_restore_stage", username=session["admin"], ip=_client_ip(),
                 path=target.name,
                 detail=(f"从备份目录暂存恢复：{target.name}，程序 "
                         f"{manifest.get('app_version', '')}，创建于 "
                         f"{manifest.get('created_at', '')}"))
        flash("已暂存恢复包，重启服务后生效。重启前请确认当前数据已另存一份。", "success")
        return redirect(url_for("backup_page"))
