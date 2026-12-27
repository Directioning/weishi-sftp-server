# -*- coding: utf-8 -*-
"""代码签名接入（2.0.0 新增，审查意见 #67）。

用户始终没有提供 OV/EV 证书，所以这里的原则是：**有证书就签，没证书就明确跳过并标注**，
绝不假装签过。签名结果统一写 `dist/sign-status.json`，再由
`tools/write_build_info.py` 抄进 `build_info.json`，管理台据此显示「已签名 / 未签名」。

环境变量：

* `WEISHI_SIGN_CERT`      pfx 路径（有它就走 pfx + 密码）
* `WEISHI_SIGN_PASS`      pfx 密码
* `WEISHI_SIGN_THUMBPRINT` 证书指纹（走本机证书存储时用）
* `WEISHI_SIGN_TIMESTAMP`  时间戳服务器，默认 http://timestamp.digicert.com

用法：

    python tools/sign_build.py dist\WeishiFTP.exe          # 有证书则签，无证书跳过
    python tools/sign_build.py dist\WeishiFTP.exe --require # 没证书直接失败（给 CI 用）

退出码：0 成功或按策略跳过；1 要求强制签名但无证书 / 签名失败。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.buildinfo import SIGN_STATUS_NAME  # noqa: E402

DEFAULT_TS = "http://timestamp.digicert.com"

_SIGNTOOL_GLOBS = [
    r"C:\Program Files (x86)\Windows Kits\10\bin\*\x64\signtool.exe",
    r"C:\Program Files (x86)\Windows Kits\10\bin\*\x86\signtool.exe",
    r"C:\Program Files\Windows Kits\10\bin\*\x64\signtool.exe",
]


def find_signtool() -> str:
    """找 Windows SDK 的 signtool.exe，找不到返回空串。"""
    for pattern in _SIGNTOOL_GLOBS:
        hits = sorted(glob.glob(pattern), reverse=True)
        for hit in hits:
            if Path(hit).is_file():
                return hit
    return ""


def _exe_version(exe: Path) -> str:
    try:
        out = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=60)
        return (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr).strip() else ""
    except Exception:  # noqa: BLE001
        return ""


def sign(exe: Path, require: bool = False) -> dict:
    """返回签名状态字典，并写 sign-status.json。"""
    exe = Path(exe)
    ts = os.environ.get("WEISHI_SIGN_TIMESTAMP") or DEFAULT_TS
    pfx = os.environ.get("WEISHI_SIGN_CERT") or ""
    pwd = os.environ.get("WEISHI_SIGN_PASS") or ""
    thumb = os.environ.get("WEISHI_SIGN_THUMBPRINT") or ""
    signtool = find_signtool()

    status = {
        "signed": False,
        "signer": "",
        "reason": "",
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "exe": str(exe),
        "signtool": signtool,
        "version": _exe_version(exe) if exe.exists() else "",
    }

    if not exe.exists():
        status["reason"] = "目标文件不存在：%s" % exe
        return _write(exe, status)

    # 证书路径写了却不存在，属于配置错误，先报这个（比「没装 SDK」更有用）
    if pfx and not Path(pfx).exists():
        status["reason"] = "证书文件不存在：%s" % pfx
        status["skipped"] = True
        if require:
            raise SystemExit(1)
        return _write(exe, status)

    if not signtool:
        status["reason"] = "未找到 signtool.exe（未安装 Windows SDK）"
        status["skipped"] = True
        if require:
            status["reason"] += "，且要求强制签名"
            raise SystemExit(1)
        return _write(exe, status)

    if pfx:
        cmd = [signtool, "sign", "/fd", "sha256", "/f", pfx]
        if pwd:
            cmd += ["/p", pwd]
        cmd += ["/tr", ts, "/td", "sha256", str(exe)]
    elif thumb:
        cmd = [signtool, "sign", "/fd", "sha256", "/sha1", thumb,
               "/tr", ts, "/td", "sha256", str(exe)]
    else:
        status["reason"] = "未配置代码签名证书（WEISHI_SIGN_CERT / WEISHI_SIGN_THUMBPRINT 均为空）"
        status["skipped"] = True
        if require:
            raise SystemExit(1)
        return _write(exe, status)

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        status["reason"] = "signtool 失败（退出码 %d）：%s" % (
            proc.returncode, (proc.stderr or proc.stdout).strip()[:400])
        if require:
            raise SystemExit(1)
        return _write(exe, status)

    # 签完回读证书，确认签名者名称
    verify = subprocess.run([signtool, "verify", "/pa", "/v", str(exe)],
                            capture_output=True, text=True)
    signer = ""
    for line in (verify.stdout or "").splitlines():
        low = line.lower()
        if "issued to:" in low:
            signer = line.split(":", 1)[1].strip()
            break
    status.update({"signed": verify.returncode == 0, "signer": signer,
                   "reason": "" if verify.returncode == 0 else "签名后校验未通过"})
    return _write(exe, status)


def _write(exe: Path, status: dict) -> dict:
    out = Path(exe).parent / SIGN_STATUS_NAME
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return status


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="给 exe 做代码签名（无证书则跳过并标注）")
    ap.add_argument("exe", nargs="?", default=r"dist\WeishiFTP.exe")
    ap.add_argument("--require", action="store_true", help="没有证书时视为失败（CI 用）")
    args = ap.parse_args(argv)
    status = sign(Path(args.exe), require=args.require)
    if status["signed"]:
        print("signed:", status.get("signer") or "(未知签名者)")
    else:
        print("not signed:", status["reason"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
