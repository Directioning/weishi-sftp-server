# -*- coding: utf-8 -*-
"""管理台（Web）子系统。

1.9.18 起由单文件 app/web.py 拆成包（审查意见 #58）：
  factory.create_app  应用装配、模板全局、钩子、错误页
  helpers             共用辅助函数
  routes/*            按业务分组的 86 条路由

`from app.web import create_app` 与拆分前一致；辅助函数（含下划线开头的）
也从这里透出，拆分前 `from app.web import _xxx` 的写法不受影响。
"""
from . import helpers as _helpers

# 拆分前 web.py 是单文件，模块级辅助函数（含 `_` 前缀）都能被 import；
# 这里把 helpers 的命名空间摊平回包命名空间，保持这一行为。
globals().update({k: v for k, v in vars(_helpers).items() if not k.startswith("__")})

from .factory import (AppError, ConflictError, NotFoundError, PermissionDeniedError,  # noqa: E402
                      ValidationError, create_app)

__all__ = ["create_app", "AppError", "ValidationError", "NotFoundError",
           "PermissionDeniedError", "ConflictError"]
