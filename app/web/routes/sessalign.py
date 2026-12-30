# -*- coding: utf-8 -*-
"""会话对账页（2.1.54）：把准入排队、会话登记、会话回收三条来源摆到同一张表上。

路由单独成模块的原因：``ops.py`` 已贴着 600 行上限、``settings.py`` 590 行，
再加就破线。这里只做一件事——把 `app/sessalign.py` 的结论喂给模板。
"""
from __future__ import annotations
import logging

from flask import (jsonify, render_template, session, url_for)

from . import route as _route
from .. import helpers as _helpers

log = logging.getLogger("sessalign")


def build(app, ctx):
    globals().update(ctx)
    # 2.0.6：只摊平名字，不覆盖 __name__ / __package__ 等模块元信息
    globals().update({k: v for k, v in vars(_helpers).items() if not k.startswith('__')})

    @_route(app, "/sessions-align")
    @login_required
    def sessions_align_page():
        from ... import sessalign
        data = sessalign.build()
        return render_template("sessions_align.html", data=data, active="sessalign")

    @_route(app, "/sessions-align.json")
    @login_required
    def sessions_align_json():
        """同一份结论的 JSON 版，便于外部巡检脚本直接取（只读、不清理任何会话）。"""
        from ... import sessalign
        return jsonify(sessalign.build())
