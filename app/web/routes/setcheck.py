# -*- coding: utf-8 -*-
"""设置项自检面板（2.1.53）：只读页，核对关键设置与建议值的偏差。

路由单独成模块的原因：``ops.py`` 已贴着 600 行上限，设置页 ``settings.py`` 也已经
590 行，再加就破线。这里只做一件事——把 `app/settingscheck.py` 的结论喂给模板。
"""
from __future__ import annotations
import logging

from flask import (jsonify, render_template, session, url_for)

from . import route as _route
from .. import helpers as _helpers

log = logging.getLogger("setcheck")


def build(app, ctx):
    globals().update(ctx)
    # 2.0.6：只摊平名字，不覆盖 __name__ / __package__ 等模块元信息
    globals().update({k: v for k, v in vars(_helpers).items() if not k.startswith('__')})

    @_route(app, "/settings-check")
    @login_required
    def settings_check_page():
        from ... import settingscheck
        data = settingscheck.snapshot()
        return render_template("settings_check.html", data=data, active="setcheck")

    @_route(app, "/settings-check.json")
    @login_required
    def settings_check_json():
        """同一份结论的 JSON 版，便于外部巡检脚本直接取（只读、不含敏感值）。"""
        from ... import settingscheck
        return jsonify(settingscheck.snapshot())
