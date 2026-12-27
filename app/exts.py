"""按账号组配置允许上传的扩展名（1.9.16 / 审查意见 #37）。

背景：实际部署里，SFTP 目录经常成了「什么都往里放」的共享盘——财务目录里躺.exe、
备份目录里出现脚本文件，事后没人说得清是谁放进来的。1.9.16 在账号组上提供两道名单：

- **允许清单**（白名单）：填了内容就只允许这些扩展名，空 = 不限；
- **禁止清单**（黑名单）：填了就一律拒绝，优先级高于允许清单。

语义约定：
- 扩展名不区分大小写，`.` 可写可不写；支持逗号、分号、顿号、空格、换行分隔；
- 无扩展名的文件用 `(none)` 表示（例如 `xlsx,pdf,(none)`）；
- 允许清单里写 `*` 等于「不限」，与留空等价；
- 两道名单都为空时，行为与 1.9.15 完全一致（不做任何扩展名限制）。

为什么放在「上传」这一侧：限制的是「新文件的写入与覆盖」，不限制读取、删除、改名，
避免破坏已有的下载与清理流程；判定在上传开始时做一次，不进入数据面循环。
"""
from __future__ import annotations

import os
import re
from typing import Any

SPLIT = re.compile(r"[,，;；、\s]+")
NONE_TOKEN = "(none)"
NONE_LABEL = "无扩展名"
MAX_LEN = 512


def parse(text: str) -> list[str]:
    """把名单文本规范成小写扩展名列表（已去点、去重、保序）。"""
    out: list[str] = []
    seen = set()
    for token in SPLIT.split(str(text or "")[:MAX_LEN * 2]):
        item = token.strip().strip(".").lower()
        if not item:
            continue
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def split_policy(allow_text: str, deny_text: str) -> tuple[list[str], list[str]]:
    return parse(allow_text), parse(deny_text)


def ext_of(filename: str) -> str:
    """取扩展名（小写、无点）；没有扩展名返回空串。"""
    base = os.path.basename(str(filename or "").replace("\\", "/"))
    if "." not in base.strip("."):
        return ""
    ext = base.rsplit(".", 1)[-1].strip().lower()
    return "" if ext == base.lower() else ext


def describe(allow: list[str], deny: list[str]) -> str:
    """给管理台/审计用的中文说明。"""
    if not allow and not deny:
        return "不限扩展名"
    parts = []
    if allow:
        if "*" in allow:
            parts.append("允许：不限")
        else:
            names = [NONE_LABEL if item == NONE_TOKEN else "." + item for item in allow]
            parts.append("允许：" + "、".join(names))
    else:
        parts.append("允许：不限")
    if deny:
        names = [NONE_LABEL if item == NONE_TOKEN else "." + item for item in deny]
        parts.append("禁止：" + "、".join(names))
    return "；".join(parts)


def check(filename: str, allow: list[str], deny: list[str]) -> tuple[bool, str]:
    """返回 (是否放行, 拒绝原因)。"""
    if not allow and not deny:
        return True, ""
    ext = ext_of(filename)
    key = ext if ext else NONE_TOKEN
    label = ("." + ext) if ext else NONE_LABEL
    if deny and key in deny:
        return False, "账号组禁止上传 %s 类型的文件" % label
    if allow and "*" not in allow and key not in allow:
        return False, "账号组只允许上传 %s 类型的文件，%s 不在允许清单内" % (
            "、".join(NONE_LABEL if item == NONE_TOKEN else "." + item for item in allow), label)
    return True, ""


def policy_from_group(group: Any) -> tuple[list[str], list[str]]:
    """从账号组记录（dict / sqlite3.Row）取两道名单。"""
    if not group:
        return [], []
    try:
        allow_text = group["upload_allow_exts"]
    except (KeyError, IndexError, TypeError):
        allow_text = ""
    try:
        deny_text = group["upload_deny_exts"]
    except (KeyError, IndexError, TypeError):
        deny_text = ""
    return split_policy(allow_text or "", deny_text or "")


def policy_from_ctx(ctx: dict[str, Any]) -> tuple[list[str], list[str]]:
    """从会话上下文取两道名单（SFTP / FTP 会话建立时注入）。"""
    ctx = ctx or {}
    return split_policy(ctx.get("ext_allow") or "", ctx.get("ext_deny") or "")


def check_in_ctx(ctx: dict[str, Any], filename: str) -> tuple[bool, str]:
    allow, deny = policy_from_ctx(ctx)
    return check(filename, allow, deny)
