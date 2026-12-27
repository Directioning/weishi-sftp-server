# -*- coding: utf-8 -*-
"""审计日志（列表 / 导出 / 清理 / 归档 / 校验 / 地域加白）

1.9.18（审查意见 #58）从 app/web.py 拆分，URL 与 endpoint 名保持不变。
`build(app, ctx)` 把拆分前 create_app 的局部变量注入本模块命名空间，
因此下面的路由函数体与拆分前逐字一致。
"""
from __future__ import annotations
import logging
import time

from flask import (Response, abort, current_app, flash, g, jsonify, redirect,
                   render_template, request, send_file, send_from_directory, session,
                   url_for)

from . import route as _route
from .. import helpers as _helpers

log = logging.getLogger("logs")


def build(app, ctx):
    globals().update(ctx)
    # 2.0.6：只摊平名字，不覆盖 __name__ / __package__ 等模块元信息
    globals().update({k: v for k, v in vars(_helpers).items() if not k.startswith('__')})

    @_route(app, "/logs")
    @login_required
    def logs():
        """1.9.5：改为按 id 游标翻页，百万级日志深翻页不再随页码变慢。"""
        filters = _log_filters()
        started = time.time()
        before_id = max(0, _form_int("before_id", 0, request.args))
        after_id = max(0, _form_int("after_id", 0, request.args))
        items, has_more = db.list_logs_cursor(limit=PAGE_SIZE, before_id=before_id,
                                              after_id=after_id, **filters)
        total = db.count_logs(**filters)
        # 2.0.13：审计检索留痕（条件摘要 + 命中条数 + 耗时）
        _note_query("检索审计日志", filters, total, started,
                    "本页 %d 条" % len(items))
        return render_template("logs.html", logs=items, total=total, has_more=has_more,
                               has_newer=after_id > 0,
                               newest_id=(int(items[0]["id"]) if items else 0),
                               oldest_id=(int(items[-1]["id"]) if items else 0),
                               cursor_mode=(before_id > 0 or after_id > 0),
                               **filters, active="logs")


    @_route(app, "/logs/export.csv")
    @login_required
    def logs_export():
        """1.9.5：按筛选条件流式导出全部记录（原实现只导前 5000 条）。"""
        filters = _log_filters()
        started = time.time()
        # 2.0.13：导出同样留痕（导出多少条比看多少条更该记）。
        # 命中条数按「留痕这一行之前」的数算，与响应头 X-Audit-Rows 同口径；
        # 流式导出本身随后会多带上这一条留痕行，属预期。
        total = db.count_logs(**filters)
        _note_query("导出审计日志", filters, total, started, "格式 CSV")

        def _stream():
            buf = io.StringIO()
            writer = csv.writer(buf)
            yield "\ufeff"
            writer.writerow(["时间", "事件", "账号", "来源IP", "路径", "详情", "结果"])
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate()
            for item in db.iter_logs(batch_size=2000, ascending=True, **filters):
                writer.writerow([csv_safe(item["ts"]), csv_safe(item["event"]),
                                 csv_safe(item["username"]), csv_safe(item["ip"]),
                                 csv_safe(item["path"]), csv_safe(item["detail"]),
                                 "成功" if item["success"] else "失败"])
                if buf.tell() > 32768:
                    yield buf.getvalue()
                    buf.seek(0)
                    buf.truncate()
            tail = buf.getvalue()
            if tail:
                yield tail

        headers = attachment_header(f"SFTP审计日志-{total}条.csv", "sftp-audit-logs.csv")
        headers["X-Audit-Rows"] = str(total)
        return Response(_stream(), mimetype="text/csv; charset=utf-8", headers=headers)


    @_route(app, "/logs/prune", methods=["POST"])
    @login_required
    def logs_prune():
        days = db.get_int_setting("log_retention_days", 90)
        removed = db.prune_logs(days)
        flash(f"已清理 {removed} 条超过 {days} 天的日志。", "success")
        return redirect(url_for("logs"))


    @_route(app, "/logs/clear", methods=["POST"])
    @login_required
    def logs_clear():
        total = db.clear_audit_logs()
        db.audit("log_clear", username=session["admin"], ip=_client_ip(),
                 detail=f"手动清空审计日志 {total} 条")
        flash(f"已清空 {total} 条审计日志（本次清空操作本身已记入新的日志）。", "success")
        return redirect(url_for("logs"))


    @_route(app, "/logs/geo-allow", methods=["POST"])
    @login_required
    def logs_geo_allow():
        """1.9.3：审计日志里的 geo_block 行一键把来源加入服务级白名单。"""
        ip = (request.form.get("ip") or "").strip()
        scope = (request.form.get("scope") or "ip").strip().lower()
        back = request.form.get("next") or url_for("logs")
        if not back.startswith("/") or back.startswith("//"):
            back = url_for("logs")
        # 容忍粘贴成 1.2.3.4/32 这种写法，统一取网络地址再处理
        if "/" in ip:
            try:
                ip = str(ipaddress.ip_network(ip, strict=False).network_address)
            except ValueError:
                log.debug("logs.py:104 except ValueError:", exc_info=True)

        def _fail(msg):
            db.audit("settings_update", username=session["admin"], ip=_client_ip(),
                     detail=f"审计日志加入来源白名单失败：{ip} — {msg}"[:400], success=False)
            flash(msg, "error")
            return redirect(back)

        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return _fail(f"「{ip}」不是有效的 IP 地址，未做任何修改。")
        if addr.version != 4:
            flash("IPv6 来源目前不参与地域过滤，本来就会被放行，不需要加入白名单。", "info")
            return redirect(back)
        if geo.is_local(addr):
            flash(f"{ip} 是内网 / 回环 / 链路本地地址，本来就不受地域限制影响，"
                  "不需要加入白名单。", "info")
            return redirect(back)
        mode = policy.net()["geo_mode"]
        if mode == "off":
            flash("地域限制当前是关闭的（off），所有来源都放行，不需要加入白名单。", "info")
            return redirect(back)

        if scope == "cidr24":
            entry = str(ipaddress.ip_network(f"{ip}/24", strict=False))
        elif scope == "ip":
            entry = f"{ip}/32"
        else:
            return _fail(f"未知的添加范围「{scope}」，未做任何修改。")

        note = (f"从审计日志加入 {datetime.now():%Y-%m-%d %H:%M} "
                f"（操作人 {session['admin']}）")
        res = geo.add_entry(entry, note=note)
        if not res["ok"]:
            return _fail(f"白名单写入失败：{res['error']}，未做任何修改。")
        if not res["added"]:
            db.audit("settings_update", username=session["admin"], ip=_client_ip(),
                     detail=f"审计日志加入来源白名单未变更：{entry} 已被 {res['existing']} 覆盖")
            flash(f"{entry} 已被现有条目 {res['existing']} 覆盖，没有重复写入"
                  f"（当前共 {res['count']} 条）。", "info")
            return redirect(back)
        db.audit("settings_update", username=session["admin"], ip=_client_ip(),
                 detail=f"从审计日志加入来源白名单：{entry}（共 {res['count']} 条，即时生效）")
        flash(f"已把 {entry} 加入来源白名单，共 {res['count']} 条，立即生效。"
              f"提示：固定 IP 变了以后需要重新加入，长期使用建议按网段添加。", "success")
        return redirect(back)


    @_route(app, "/logs/verify", methods=["POST"])
    @login_required
    def logs_verify():
        result = db.verify_audit_chain()
        if result.get("ok"):
            flash(f"审计哈希链校验通过，共校验 {result.get('checked', 0)} 条。", "success")
        else:
            flash(f"审计链在记录 #{result.get('bad_id')} 处校验失败，可能存在篡改。", "error")
        return redirect(url_for("logs"))


    @_route(app, "/logs/archive", methods=["POST"])
    @login_required
    def logs_archive():
        """1.9.5：后台线程流式归档，可按日期范围、可分卷，结束写 sha256 并留痕。"""
        with archive_lock:
            running = archive_state.get("state") == "running"
        if running:
            flash("上一次归档仍在进行，请等它完成后再发起。", "info")
            return redirect(url_for("logs"))
        date_from = _clean_date(request.form.get("date_from"))
        date_to = _clean_date(request.form.get("date_to"))
        part_rows = max(0, _form_int("part_rows", 0))
        if 0 < part_rows < 100:
            part_rows = 100
        filters = {"date_from": date_from, "date_to": date_to}
        total = db.count_logs(**filters)
        if total <= 0:
            flash("当前范围内没有可归档的日志（0 条），未生成文件。", "info")
            return redirect(url_for("logs"))
        archive_dir = DATA_DIR / (db.get_setting("log_archive_dir", "archive") or "archive")
        archive_dir.mkdir(parents=True, exist_ok=True)
        base = f"sftp-audit-{datetime.now():%Y%m%d-%H%M%S}"
        job = {"state": "running", "total": total, "done": 0, "files": [],
               "base": base, "dir": str(archive_dir),
               "started": f"{datetime.now():%Y-%m-%d %H:%M:%S}", "error": "",
               "parts": 1 if part_rows <= 0 else max(1, (total + part_rows - 1) // part_rows)}
        with archive_lock:
            archive_state.clear()
            archive_state.update(job)
        actor = session["admin"]
        threading.Thread(target=_run_archive, name="audit-archive", daemon=True,
                         args=(archive_state, total, archive_dir, base, part_rows, actor,
                               filters)).start()
        db.audit("log_archive_start", username=actor, ip=_client_ip(),
                 detail=(f"开始归档 {total} 条日志"
                         f"（{job['parts']} 个文件，范围 {date_from or '最早'}~{date_to or '最新'}）"))
        flash(f"已开始后台归档 {total} 条日志（{job['parts']} 个文件），进度见下方提示。", "success")
        return redirect(url_for("logs"))


    @_route(app, "/logs/archive/status")
    @login_required
    def logs_archive_status():
        with archive_lock:
            job = dict(archive_state)
        job["percent"] = (round(job.get("done", 0) * 100.0 / job["total"], 1)
                          if job.get("total") else 0)
        return jsonify(job)
