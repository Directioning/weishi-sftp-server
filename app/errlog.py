# -*- coding: utf-8 -*-
"""统一异常与日志约定（1.9.18，审查意见 #61）。

约定：
1. 可预期的业务错误用 `app.web.factory.AppError` 及其子类抛出，由管理台统一渲染，
   不要各自 `flash + return`。
2. 确实需要忽略的异常（清理临时文件、探测可选依赖等）必须留一行 `log.debug`，
   不允许裸 `pass`——否则线上出问题时无从判断是哪一步被跳过了。
3. 宽泛的 `except Exception` 只允许出现在进程边界的守护线程里，且必须记录。
"""
import logging

log = logging.getLogger("errlog")


def swallow(context, exc=None):
    """记录一条被有意忽略的异常（debug 级，附带堆栈）。"""
    log.debug("已忽略异常：%s", context, exc_info=bool(exc))
