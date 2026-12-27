# -*- coding: utf-8 -*-
"""构建信息与代码签名状态（2.0.0 新增，审查意见 #67）。

管理台「总览」与页脚要回答两个运维最常问的问题：**这台上跑的是哪个构建**、
**这个 exe 有没有签名**。以前只能看版本号，遇到「客户现场装的是不是我们发的那份」、
「SmartScreen 为什么弹窗」这类问题没法自证。

信息来源于两处：

1. 打包时由 `tools/write_build_info.py` 写在 exe 旁边的 `build_info.json`
   （构建时间、打包用的 Python、目标平台、签名状态与签名者）；
2. 源码运行时没有这个文件，就按运行环境现算（进程是否 frozen、当前 Python 版本、未签名）。

对外只暴露一个 `info()`，字段固定，便于界面与测试依赖。
"""
from __future__ import annotations

import json
import os
import platform
import sys
import time
from pathlib import Path

from .config import APP_NAME, APP_VERSION, DATA_DIR

BUILD_INFO_NAME = "build_info.json"
SIGN_STATUS_NAME = "sign-status.json"


def _exe_dir() -> Path:
    """打包后是 exe 所在目录；源码运行是仓库根。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def build_info_path() -> Path:
    return _exe_dir() / BUILD_INFO_NAME


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _load() -> dict:
    path = build_info_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - 构建信息坏了不能影响启动
        return {}


def _file_time(path: Path) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(path.stat().st_mtime))
    except Exception:  # noqa: BLE001
        return ""


def signed_state(data: dict = None) -> dict:
    """签名状态：{"signed": bool, "signer": str, "reason": str}。"""
    data = _load() if data is None else data
    sign = data.get("sign") if isinstance(data.get("sign"), dict) else {}
    signed = bool(sign.get("signed"))
    return {
        "signed": signed,
        "signer": str(sign.get("signer") or ""),
        "reason": str(sign.get("reason") or ("" if signed else "未配置代码签名证书")),
        "checked_at": str(sign.get("checked_at") or ""),
    }


def info() -> dict:
    """固定字段的构建信息，界面与测试都按这些键取值。"""
    data = _load()
    sign = signed_state(data)
    frozen = is_frozen()
    exe = Path(sys.executable) if frozen else None
    return {
        "name": APP_NAME,
        "version": APP_VERSION,
        "frozen": frozen,
        "mode": "打包版" if frozen else "源码运行",
        "python": platform.python_version(),
        "platform": "%s %s" % (platform.system(), platform.release()),
        "machine": platform.machine(),
        "build_time": str(data.get("build_time") or ""),
        "built_on": str(data.get("built_on") or ""),
        "built_by": str(data.get("built_by") or ""),
        "exe_path": str(exe) if exe else "",
        "exe_mtime": _file_time(exe) if exe else "",
        "data_dir": str(DATA_DIR),
        "signed": sign["signed"],
        "signer": sign["signer"],
        "sign_reason": sign["reason"],
        "info_source": str(build_info_path()) if data else "运行环境（没有 build_info.json）",
    }
