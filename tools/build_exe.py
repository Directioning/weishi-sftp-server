# -*- coding: utf-8 -*-
"""2.0.2（ROADMAP）：一条命令打包 exe —— 默认用 Python 3.12，可选 3.8 legacy。

为什么要有这个脚本
------------------
以前打包是「人肉记四条命令」：PyInstaller → sign_build → write_build_info → ISCC。
换解释器时更容易漏：3.12 上没装 PyInstaller 也能跑到一半才报错，签没签、构建信息写没写，
全靠人看日志。2.0.2 把这条链收进一个脚本，并把它写死的几件事明确下来：

1. **默认 3.12**（推荐运行时），`--legacy` 走 3.8 打旧包，用来兼容老系统；
2. **解释器先校验**：没装 PyInstaller 就先说清楚装哪份 requirements，不要跑到一半才炸；
3. **顺序固定**：PyInstaller → 签名（没证书就明确跳过）→ 写 build_info.json →
   **产物冒烟（2.0.7 起：`--version` + `--init-only`，跑不起来直接失败）** → ISCC 出安装包；
4. **结束时打印产物与 SHA-256**，要粘进说明书/Release 正文时不用再手动算。

用法::

    python tools/build_exe.py                  # 3.12 打包（默认）
    python tools/build_exe.py --legacy         # 3.8 打包（兼容老系统）
    python tools/build_exe.py --no-installer    # 只出 exe
    python tools/build_exe.py --skip-smoke     # 跳过产物冒烟（仅调试用）
    python tools/build_exe.py --python C:\\Python312\\python.exe

退出码：0 成功；2 环境不满足（解释器/依赖/ISCC 缺失）；1 某一步失败。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
ISCC = Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def _local_python(version: str) -> Path | None:
    """优先用仓库自带的便携解释器（tools/py312 / tools/py38），没有就返回 None。

    2.1.31：未知版本号一律返回 None——以前任何非「3.12」的字符串都会被当成 3.8，
    于是 `_local_python("3.99")` 也能「找到」一个 3.8 解释器，属于误报可用。
    """
    tag = {"3.12": "py312", "3.8": "py38"}.get(version)
    if tag is None and version.startswith("3.12"):
        tag = "py312"
    if tag is None:
        return None
    for rel in (Path("tools") / tag / "python.exe",
                Path("tools") / tag / "Scripts" / "python.exe"):
        cand = ROOT / rel
        if cand.exists():
            return cand
    return None


def _detect_python(prefer_legacy: bool) -> Path:
    if prefer_legacy:
        found = _local_python("3.8")
        return found or Path(sys.executable)
    found = _local_python("3.12")
    if found:
        return found
    # 当前解释器恰好是 3.12 也可以直接用
    if sys.version_info[:2] == (3, 12):
        return Path(sys.executable)
    raise SystemExit("找不到 Python 3.12：请放到 tools/py312/python.exe，"
                     "或用 --python 指定解释器（老系统请用 --legacy 走 3.8）")


def _run(cmd: list[str], what: str) -> int:
    print("\n>>> %s\n    %s" % (what, " ".join(str(c) for c in cmd)))
    proc = subprocess.run([str(c) for c in cmd])
    if proc.returncode != 0:
        print("!! %s 失败（退出码 %d）" % (what, proc.returncode))
    return proc.returncode


def _check_env(py: Path) -> None:
    probe = subprocess.run([str(py), "-c",
                            "import sys, PyInstaller; print(sys.version.split()[0], PyInstaller.__version__)"],
                           capture_output=True, text=True)
    if probe.returncode != 0:
        raise SystemExit(
            "解释器 %s 不满足打包条件：需要 PyInstaller。\n"
            "  3.12：python -m pip install -r requirements/build.txt\n"
            "        （等价于老的 python -m pip install -r requirements-312.txt）\n"
            "  3.8 ：python -m pip install -r requirements/legacy.txt\n"
            "        （等价于老的 python -m pip install -r requirements.txt）\n"
            "原始错误：%s" % (py, (probe.stderr or "").strip()[:300]))
    print("解释器：%s（Python %s）" % (py, probe.stdout.strip()))


def _expected_version() -> str:
    """从 app/config.py 读 APP_VERSION，冒烟时用「版本号」比，而不是比中文串。

    Windows 控制台编码不一定是 UTF-8，产物输出的中文可能被解成乱码；
    版本号是纯 ASCII，跨编码仍然可靠。
    """
    text = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.strip().startswith("APP_VERSION"):
            return line.split("=")[1].strip().strip('"').strip("'")
    raise SystemExit("app/config.py 里找不到 APP_VERSION")


def _run_capture(cmd: list) -> tuple:
    """跑子进程并按「先 utf-8、再 gbk、最后 latin-1」解码输出。

    Windows 控制台默认 cp936：打包 exe 打印的中文是 GBK 字节，硬按 utf-8 解会 mojibake，
    版本号照样能匹配，但把乱码打回控制台会让上层捕获失败（2.1.28 实测踩到）。
    """
    proc = subprocess.run(cmd, capture_output=True)
    raw = (proc.stdout or b"") + (proc.stderr or b"")
    text = ""
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    return proc.returncode, text


def _smoke_check(exe: Path) -> int:
    """2.0.7：产物冒烟 —— 打完的 exe 必须能跑，否则这条打包链就是废的。

    只做两件不碰现场数据的事：
      1. `--version` 必须退出 0 且版本串与 app/config.py 同源；
      2. `--init-only --data-dir <临时目录>` 必须退出 0 并真的建出数据库。
    任何一步失败都返回 1，让打包直接失败，不允许「打出来了但跑不起来」的包进 Release。
    """
    import tempfile
    print("\n>>> 产物冒烟（--version / --init-only）")
    want = _expected_version()
    code, out = _run_capture([str(exe), "--version"])
    if code != 0 or want not in out:
        print("!! --version 失败（退出码 %s，期望版本 %s）：%s"
              % (code, want, out.strip().encode("ascii", "backslashreplace").decode()[:300]))
        return 1
    # 中文串不往控制台打（GBK/UTF-8 混在一起容易把捕获层带崩），只报版本号与退出码
    print("    --version → 退出 0，输出含版本 %s" % want)

    tmp = Path(tempfile.mkdtemp(prefix="wftp-smoke-"))
    try:
        code, out = _run_capture([str(exe), "--init-only", "--data-dir", str(tmp)])
        if code != 0:
            print("!! --init-only 失败（退出码 %s）：%s"
                  % (code, out.strip().encode("ascii", "backslashreplace").decode()[:500]))
            return 1
        db = list(tmp.rglob("*.db"))
        if not db:
            print("!! --init-only 退出 0 但没建出数据库：%s" % tmp)
            return 1
        print("    --init-only → 建库成功（%s）" % db[0].name)
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="打包 WeishiFTP.exe 与安装包")
    parser.add_argument("--legacy", action="store_true", help="用 Python 3.8 打包（兼容老系统）")
    parser.add_argument("--python", help="指定解释器路径（默认自动找 3.12 / 3.8）")
    parser.add_argument("--no-installer", action="store_true", help="只出 exe，不跑 Inno Setup")
    parser.add_argument("--skip-smoke", action="store_true",
                        help="跳过产物冒烟（--version / --init-only）；CI 与发版不要用")
    parser.add_argument("--clean", action="store_true", default=True, help="PyInstaller 前清缓存（默认开启）")
    args = parser.parse_args(argv)

    py = Path(args.python) if args.python else _detect_python(args.legacy)
    _check_env(py)

    # 1) PyInstaller
    cmd = [str(py), "-m", "PyInstaller", "build.spec", "--noconfirm"]
    if args.clean:
        cmd.append("--clean")
    if _run(cmd, "PyInstaller 打包") != 0:
        return 1

    exe = DIST / "WeishiFTP.exe"
    if not exe.exists():
        print("!! 没找到 %s" % exe)
        return 1

    # 2) 签名（没有证书时脚本自己会明确跳过，不算失败）
    if _run([str(py), "tools/sign_build.py", str(exe)], "代码签名") not in (0,):
        print("（签名步骤失败：exe 仍可用，但会被 SmartScreen 提示）")

    # 3) 构建信息
    if _run([str(py), "tools/write_build_info.py", str(DIST)], "写入 build_info.json") != 0:
        return 1

    # 3.5) 产物冒烟：跑不起来就不许出包
    if args.skip_smoke:
        print("\n（--skip-smoke：跳过产物冒烟）")
    elif _smoke_check(exe) != 0:
        return 1

    # 4) 安装包
    setup = None
    if args.no_installer:
        print("\n（--no-installer：跳过安装包）")
    elif not ISCC.exists():
        print("\n（未找到 Inno Setup：%s，跳过安装包）" % ISCC)
    else:
        if _run([str(ISCC), "installer.iss"], "生成安装包") != 0:
            return 1
        found = sorted(DIST.glob("WeishiFTP-Setup-*.exe"), key=lambda p: p.stat().st_mtime)
        setup = found[-1] if found else None

    print("\n===== 产物 =====")
    for item in [exe, setup]:
        if item and item.exists():
            print("  %-38s %12s 字节  %s" % (item.name, "{:,}".format(item.stat().st_size), _sha256(item)))
    print("\n完成（解释器 Python %s）。" % subprocess.run(
        [str(py), "-c", "import sys; print(sys.version.split()[0])"],
        capture_output=True, text=True).stdout.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
