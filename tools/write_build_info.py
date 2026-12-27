# -*- coding: utf-8 -*-
"""把构建信息写到 exe 旁边（2.0.0 新增，审查意见 #67）。

用法（打包后执行）：

    python tools/write_build_info.py dist            # 写到 dist/
    python tools/write_build_info.py dist --sign-signer "某某公司"

产出 `dist/build_info.json`，字段被 `app/buildinfo.py` 读取，管理台「总览」
的「版本与构建」卡片与页脚签名徽标据此显示。设计原则：

* 只写一份纯 JSON，不依赖任何第三方库；
* 记不到的东西写空串，宁可缺也不编；
* 签名状态默认「未签名」，只有 `tools/sign_build.py` 真正签名成功才改成 true。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.buildinfo import BUILD_INFO_NAME, SIGN_STATUS_NAME  # noqa: E402
from app.config import APP_VERSION  # noqa: E402


def _git_short() -> str:
    exe = None
    for cand in ("git", r"D:\tools\git\cmd\git.exe"):
        try:
            subprocess.run([cand, "--version"], capture_output=True, check=True)
            exe = cand
            break
        except Exception:  # noqa: BLE001
            continue
    if not exe:
        return ""
    try:
        out = subprocess.run([exe, "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, check=True)
        return out.stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def _sign_state(target: Path) -> dict:
    """签名状态优先取 sign_build.py 落下的 sign-status.json，否则算未签名。"""
    status_file = target.parent / SIGN_STATUS_NAME
    if status_file.exists():
        try:
            data = json.loads(status_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:  # noqa: BLE001
            pass
    return {"signed": False, "signer": "", "reason": "未配置代码签名证书",
            "checked_at": ""}


def build_payload(target: Path, signer: str = "") -> dict:
    exe = target if target.suffix.lower() == ".exe" else target / "WeishiFTP.exe"
    sign = _sign_state(exe)
    if signer and not sign.get("signed"):
        sign = dict(sign, signer=signer)
    return {
        "name": "唯识科技SFTP",
        "version": APP_VERSION,
        "build_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "built_on": "%s %s" % (platform.system(), platform.release()),
        "built_by": os.environ.get("USERNAME") or os.environ.get("USER") or "",
        "python": platform.python_version(),
        "machine": platform.machine(),
        "git": _git_short(),
        "sign": sign,
    }


def write(target: str, signer: str = "") -> Path:
    path = Path(target)
    if not path.is_absolute():
        path = ROOT / path
    out_dir = path if path.is_dir() else path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = build_payload(path if path.is_dir() else path, signer)
    out = out_dir / BUILD_INFO_NAME
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="写入 build_info.json")
    ap.add_argument("target", nargs="?", default="dist", help="打包输出目录（含 WeishiFTP.exe）")
    ap.add_argument("--sign-signer", default="", help="签名者名称（未签到时仅作记录）")
    args = ap.parse_args(argv)
    out = write(args.target, args.sign_signer)
    print("written:", out)
    print(out.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
