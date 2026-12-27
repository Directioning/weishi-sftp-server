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
from typing import Optional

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


def _as_bool(value) -> Optional[bool]:
    """严格布尔解析：只有 True/1/"true"/"1"/"yes"/"on" 算真。

    2.0.5（复核意见 04）：以前用 `bool(sign.get("signed"))`，字符串 "false"/"0"
    会被当成真值，管理台把未签名程序显示成"已签名"。这里宁可判不出来（None）
    也不猜测。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off", ""):
            return False
    return None


def signed_state(data: dict = None) -> dict:
    """构建信息里记录的签名状态：{"signed": bool, "signer": str, "reason": str}。

    注意：这里只是"构建时记录了什么"，不代表当前运行的 exe 真的有有效签名，
    真实状态见 `verify_exe()`。
    """
    data = _load() if data is None else data
    sign = data.get("sign") if isinstance(data.get("sign"), dict) else {}
    flag = _as_bool(sign.get("signed"))
    signed = bool(flag)
    reason = str(sign.get("reason") or "")
    if flag is None:
        reason = reason or ("构建信息里的签名状态字段无法识别，按未签名处理"
                            if "signed" in sign else "未配置代码签名证书")
    elif not flag and not reason:
        reason = "未配置代码签名证书"
    return {
        "signed": signed,
        "signer": str(sign.get("signer") or "") if signed else "",
        "reason": reason,
        "checked_at": str(sign.get("checked_at") or ""),
    }


_SIGN_CACHE: dict = {"key": None, "at": 0.0, "value": None}
_SIGN_CACHE_TTL = 30.0


def _authenticode_status(path: str) -> str:
    """调用 Windows 自带 Authenticode 校验，返回 status 字符串（失败返回空）。"""
    if os.name != "nt":
        return ""
    try:
        import subprocess
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
               "(Get-AuthenticodeSignature -LiteralPath '%s').Status" % path.replace("'", "''")]
        out = subprocess.run(cmd, capture_output=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return (out.stdout or b"").decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001 - 校验失败不能影响页面
        return ""


def _exe_sha256(path: str) -> str:
    try:
        import hashlib
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest().upper()
    except Exception:  # noqa: BLE001
        return ""


def verify_exe() -> dict:
    """对**当前正在运行的 exe** 做真实校验，与 build_info.json 的记录分开。

    返回 {"status": verified/unsigned/invalid/unknown, "label", "signer",
          "sha256", "path", "checked_at"}；源码运行时状态固定为 unknown。
    """
    frozen = is_frozen()
    exe = Path(sys.executable).resolve() if frozen else None
    key = (str(exe) if exe else "", _file_time(exe) if exe else "")
    now = time.time()
    if _SIGN_CACHE["value"] is not None and _SIGN_CACHE["key"] == key \
            and now - _SIGN_CACHE["at"] < _SIGN_CACHE_TTL:
        return dict(_SIGN_CACHE["value"])
    status = "unknown"
    label = "无法验证（源码运行，没有可校验的 exe）"
    signer = ""
    raw = ""
    if exe:
        raw = _authenticode_status(str(exe))
        raw_upper = raw.upper()
        if raw_upper.startswith("VALID"):
            status, label = "verified", "已验证有效"
            signer = _authenticode_signer(str(exe))
        elif "NOTSIGNED" in raw_upper or "NOT_SIGNED" in raw_upper:
            status, label = "unsigned", "未签名"
        elif raw_upper.startswith("HASHMISMATCH"):
            status, label = "invalid", "签名无效（文件已被改动）"
        elif raw_upper.startswith("NOTTRUSTED") or raw_upper.startswith("UNKNOWNERROR") \
                or raw_upper.startswith("NOTSUPPORTED"):
            status, label = "invalid", "签名无效（证书不受信任）"
        else:
            status, label = "unknown", "无法验证（Authenticode 未返回结果）"
    value = {
        "status": status,
        "label": label,
        "signer": signer,
        "raw": raw,
        "sha256": _exe_sha256(str(exe)) if exe else "",
        "path": str(exe) if exe else "",
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    _SIGN_CACHE.update({"key": key, "at": now, "value": value})
    return dict(value)


def _authenticode_signer(path: str) -> str:
    if os.name != "nt":
        return ""
    try:
        import subprocess
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
               "$s=(Get-AuthenticodeSignature -LiteralPath '%s').SignerCertificate; "
               "if ($s) { $s.Subject } else { '' }" % path.replace("'", "''")]
        out = subprocess.run(cmd, capture_output=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return (out.stdout or b"").decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        return ""


def info() -> dict:
    """固定字段的构建信息，界面与测试都按这些键取值。"""
    data = _load()
    sign = signed_state(data)
    frozen = is_frozen()
    exe = Path(sys.executable) if frozen else None
    real = verify_exe() if frozen else {"status": "unknown", "label": "无法验证（源码运行）",
                                        "signer": "", "sha256": "", "raw": "", "path": ""}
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
        "sign_recorded": sign["signed"],
        "sign_real": real["status"],
        "sign_real_label": real["label"],
        "sign_real_signer": real["signer"],
        "exe_sha256": real["sha256"],
        "info_source": str(build_info_path()) if data else "运行环境（没有 build_info.json）",
    }
