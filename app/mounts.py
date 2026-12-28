"""一账号多授权目录（1.9.15 / 审查意见 #33）。

背景：过去一个账号只能落在一个账号组根目录里，要给别人「两个部门各一个目录」的权限，
只能建两个账号、或者把两个目录做成同一个父目录下的兄弟目录（等于顺带把父目录暴露出去）。

做法：给账号挂「额外授权目录」。主目录（账号组根目录）仍然挂在 `/`，
每个额外目录挂在 `/<挂载名>`，客户端看到的是一棵统一的树：

    /                  → 账号组根目录
    /财务共享           → D:\\data\\finance
    /工程图纸           → E:\\drawings

约束：
- 挂载名不能含斜杠、`.`、`..`，长度 1–32，同一账号内唯一；
- 挂载名不能与主目录下现有的同名条目冲突（否则同一个路径有两种解释）；
- 挂载点本身不能被删除或重命名（删的是挂载关系，不是数据）；
- 配额仍按账号组根目录统计（挂载目录不计入组配额，避免同一块盘被重复计），
  但磁盘低空间保护按「实际要写入的那块盘」判断。
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any

from . import database as db

log = logging.getLogger("mounts")

NAME_BAD = re.compile(r"[\\/:*?\"<>|\x00-\x1f]")
MAX_NAME = 32


def clean_name(value: str) -> tuple[str, str]:
    """返回 (规范名, 错误说明)。空字符串表示合法。"""
    name = (value or "").strip().strip("/")
    if not name:
        return "", "挂载名不能为空"
    if len(name) > MAX_NAME:
        return name, "挂载名最多 %d 个字符" % MAX_NAME
    if name in {".", ".."}:
        return name, "挂载名不能是 . 或 .."
    if NAME_BAD.search(name):
        return name, "挂载名不能包含 \\ / : * ? \" < > | 等字符"
    return name, ""


def clean_path(value: str) -> tuple[str, str]:
    path = (value or "").strip().strip('"')
    if not path:
        return "", "目录路径不能为空"
    if not os.path.isabs(path):
        return path, "目录路径必须是绝对路径，例如 D:\\data\\finance"
    # 2.1.12（审查 P0-4）：与账号组根目录同一套护栏（盘符根 / 系统目录 / 程序目录 / 数据目录）
    from . import pathguard
    danger = pathguard.check_root(path)
    if danger:
        return path, danger
    if not os.path.isdir(path):
        return path, "目录不存在或不可访问：%s" % path
    return os.path.normpath(path), ""


def list_for_user(user_id: int) -> list[dict[str, Any]]:
    try:
        return db.list_user_roots(int(user_id or 0))
    except Exception:  # noqa: BLE001
        log.debug("读取账号额外目录失败 user_id=%s", user_id, exc_info=True)
        return []


def as_mounts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """整理成解析用结构：name / path / available。"""
    out: list[dict[str, Any]] = []
    for row in rows or []:
        name = str(row.get("name") or "")
        path = str(row.get("path") or "")
        if not name or not path:
            continue
        out.append({"id": row.get("id"), "name": name, "path": path,
                    "available": os.path.isdir(path)})
    return out


def split(vpath: str, mounts: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
    """把虚拟路径拆成 (命中的挂载点, 挂载内相对路径)。未命中返回 (None, vpath)。"""
    text = vpath or "/"
    first = text.strip("/").split("/", 1)[0]
    if not first:
        return None, "/"
    for mount in mounts or []:
        if mount["name"] == first:
            rest = text.strip("/")
            rest = rest[len(first):].strip("/")
            return mount, ("/" + rest) if rest else "/"
    return None, text


def children(vpath: str, mounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """返回该虚拟目录下还应补上的挂载点（只有一层，挂在根下）。"""
    if (vpath or "/").strip("/"):
        return []
    return list(mounts or [])


def reserve(user_id: int, name: str, path: str, primary_root: str) -> tuple[bool, str]:
    """新增挂载。primary_root 用于遮挡检查。"""
    name, err = clean_name(name)
    if err:
        return False, err
    path, err = clean_path(path)
    if err:
        return False, err
    existing = list_for_user(user_id)
    for row in existing:
        if str(row.get("name") or "") == name:
            return False, "账号下已有同名挂载「%s」" % name
        if os.path.normcase(str(row.get("path") or "")) == os.path.normcase(path):
            return False, "该目录已经被挂载为「%s」" % row.get("name")
    if primary_root and os.path.exists(os.path.join(primary_root, name)):
        return False, "主目录下已有同名条目「%s」，换个挂载名以免路径歧义" % name
    try:
        db.add_user_root(int(user_id), name, path)
    except Exception as exc:  # noqa: BLE001
        return False, "保存失败：%s" % exc
    return True, "已挂载 %s → /%s" % (path, name)
