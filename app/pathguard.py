"""共享路径护栏（2.1.12 / 审查 P0-4）。

账号组的根目录、账号的额外授权目录，最终都会成为「客户端能拿到手」的真实目录：
组根目录写错成 `C:\\` 或 `C:\\Windows`，等于把整台机器交给该组的所有账号。
原来只校验「绝对路径 + 存在 / 可创建」，没有挡这类危险位置。

这里集中一份判定，供账号组保存、授权目录挂载、目录迁移共用。原则是**只做硬拒绝、
不做自动修正**：危险目录一律报错让管理员改，不给「帮你改成子目录」这种暗中行为。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .config import BASE_DIR, DATA_DIR

# 系统目录名：命中就直接拒（含其子目录）
_SYSTEM_ENV = ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)",
               "ProgramFiles(x64)", "CommonProgramFiles", "CommonProgramFiles(x86)",
               "ProgramW6432", "ProgramData")

# 数据目录下这些子目录放着备份包、快照、诊断包与日志，一旦成为账号目录等于把凭证外放
_SENSITIVE_SUBDIRS = ("backups", "restore_pending", "snapshots", "diagnostics",
                      "daily_reports", "logs", "upgrade")


def _norm(path: str | os.PathLike) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return ""


def _is_drive_root(path: str) -> bool:
    drive, tail = os.path.splitdrive(path)
    if not drive:
        return False
    return tail in ("", "\\", "/")


def _is_within(child: str, parent: str) -> bool:
    """child 是否等于 parent 或位于 parent 之下（两边都已 normcase/abspath）。"""
    if not child or not parent:
        return False
    if child == parent:
        return True
    return child.startswith(parent.rstrip("\\/") + os.sep)


def _system_dirs() -> list[str]:
    out: list[str] = []
    for name in _SYSTEM_ENV:
        raw = os.environ.get(name)
        if raw:
            out.append(_norm(raw))
    return [item for item in out if item]


def check_root(path: str) -> str | None:
    """返回拒绝原因；安全则返回 None。

    拒绝：空路径、相对路径、盘符根、UNC 根、Windows 系统目录及其子目录、
    程序安装目录、数据目录、以及数据目录 / 安装目录的上级目录。
    """
    text = str(path or "").strip().strip('"')
    if not text:
        return "目录不能为空。"
    if not os.path.isabs(text):
        return "目录必须是绝对路径。"
    target = _norm(text)
    if not target:
        return "目录路径无法解析。"
    if _is_drive_root(target):
        return "不能把整个磁盘根目录（如 D:\\）作为账号目录。"
    if target.startswith("\\\\") and len(target.strip("\\").split("\\")) <= 2:
        return "不能把共享根（\\\\主机\\共享）直接作为账号目录，请指定子目录。"

    for sysdir in _system_dirs():
        if _is_within(target, sysdir):
            return f"不能使用 Windows 系统目录或其子目录：{sysdir}"

    # 冻结后 BASE_DIR 就是安装目录：目录里躺着 exe、模板和静态资源，不能外放。
    # 源码运行时 BASE_DIR 是仓库根，测试与现场都会在仓库下建演示目录，所以这条只对安装版生效。
    if getattr(sys, "frozen", False):
        install_dir = _norm(Path(sys.executable).resolve().parent)
        if install_dir and _is_within(target, install_dir):
            return f"不能使用程序安装目录或其子目录：{install_dir}"

    base = _norm(BASE_DIR)
    if base and _is_within(base, target):
        return f"该目录是程序目录的上级（{base} 在它下面），会把程序文件暴露给客户端。"

    data_dir = _norm(DATA_DIR)
    if data_dir:
        if target == data_dir:
            return f"不能直接把数据目录（{data_dir}）作为账号目录，里面是数据库与密钥。"
        if _is_within(data_dir, target):
            return f"该目录是数据目录的上级（{data_dir} 在它下面），会把配置与密钥暴露给客户端。"
        for name in _SENSITIVE_SUBDIRS:
            secret_dir = _norm(os.path.join(data_dir, name))
            if _is_within(target, secret_dir):
                return f"不能使用程序自身的 {name} 目录或其子目录：{secret_dir}"
    return None


def check_target_for_migrate(path: str) -> str | None:
    """目录迁移目标与新建账号目录同一套规则。"""
    return check_root(path)
