# -*- coding: utf-8 -*-
"""管理台路由分组（1.9.18 由 app/web.py 拆分，审查意见 #58）。

每个子模块提供 `build(app, ctx)`：把路由注册到 Flask app 上，
endpoint 名沿用拆分前的函数名，因此模板里的 url_for 与既有测试都不需要改。
"""
from __future__ import annotations


def route(app, rule, **options):
    """替代原来的 @app.route：用函数名做 endpoint，注册后原样返回函数。"""
    def deco(func):
        app.add_url_rule(rule, func.__name__, func, **options)
        return func
    return deco


from . import auth, dashboard, ops, security, api, settings, groups, users, logs, files  # noqa: E402
from . import reports  # noqa: E402  2.0.3：审计与合规报表
from . import observe  # noqa: E402  2.0.6：可观测性（/metrics、/healthz、告警分级页）
from . import upgrade  # noqa: E402  2.0.10：安装与升级（快照、回滚、升级后自检）
from . import backupx  # noqa: E402  2.1.0：备份台账的本地验真 / 演练 / 暂存恢复
from . import setcheck  # noqa: E402  2.1.53：设置项自检面板（只读）
from . import sessalign  # noqa: E402  2.1.54：会话对账（准入 / 登记 / 回收三来源对齐，只读）

MODULES = [auth, dashboard, ops, security, api, settings, groups, users, logs, files, reports,
           observe, upgrade, backupx, setcheck, sessalign]
