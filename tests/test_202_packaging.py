# -*- coding: utf-8 -*-
"""2.0.2：3.12 打包链迁移。

覆盖：

1. 依赖口径：`requirements-312.txt` 存在、全部精确锁定、关键包版本带 cp312 轮子（PyInstaller 6 / pywin32 312 /
   cryptography 51 / paramiko 5），且不再出现只有 cp38 轮子的旧 pin；
2. 构建脚本 `tools/build_exe.py`：默认 3.12、`--legacy` 走 3.8、解释器探测、依赖预检、四步顺序、
   SHA-256 输出、退出码语义；
3. 打包配置 `build.spec`：PyInstaller 6 下仍可用（无 5.x 专有参数）、数据与隐藏导入齐全；
4. CI：测试矩阵里登记了 2.0.1 / 2.0.2 的用例，安装验证改用 3.12 + 新依赖文件；
5. 文档口径：README 的构建段与 CHANGELOG 说清楚了「默认 3.12、3.8 保留为 legacy」。

只读文件、不真的打包（打包由 `tools/build_exe.py` 在发版时执行）。
"""
import importlib.util
import os
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

FAILS = []
TOTAL = [0]


def check(name, cond, detail=""):
    TOTAL[0] += 1
    if cond:
        print("  [ok] %s" % name)
    else:
        print("  [FAIL] %s %s" % (name, detail))
        FAILS.append(name)


def load_tool(name):
    path = BASE / "tools" / (name + ".py")
    spec = importlib.util.spec_from_file_location("tool_" + name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def case_requirements():
    print("\n[1] 3.12 依赖口径")
    req = BASE / "requirements-312.txt"
    check("requirements-312.txt 存在", req.exists())
    text = req.read_text(encoding="utf-8")
    pins = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z0-9_.\-]+)==([0-9][^\s;#]*)$", line)
        if m:
            pins[m.group(1).lower()] = m.group(2)
        else:
            check("每一行都是精确锁定：%s" % line[:40], False, line)
            break
    else:
        check("每一行都是精确锁定（无 ~= / >= / 区间）", True)

    check("锁了 PyInstaller 6.x", pins.get("pyinstaller", "").startswith("6."), pins.get("pyinstaller"))
    check("锁了 pywin32 312（有 cp312 轮子）", pins.get("pywin32") == "312", pins.get("pywin32"))
    check("cryptography 版本 >= 42（3.12 可用）",
          float((pins.get("cryptography") or "0").split(".")[0]) >= 42, pins.get("cryptography"))
    check("paramiko >= 3.5 / 5.x", (pins.get("paramiko") or "0") >= "3.5", pins.get("paramiko"))
    check("含 pyinstaller-hooks-contrib", "pyinstaller-hooks-contrib" in pins)
    check("含 pyftpdlib 与 waitress", "pyftpdlib" in pins and "waitress" in pins)
    check("没有残留 3.8 专用旧 pin（cryptography 41 / pywin32 306 / pyinstaller 5）",
          pins.get("cryptography", "").split(".")[0] not in ("41", "40")
          and pins.get("pywin32") != "306"
          and not pins.get("pyinstaller", "").startswith("5."))
    check("文件头说明了为什么单独一份", "cp312" in text or "3.12" in text)

    old = (BASE / "requirements.txt").read_text(encoding="utf-8")
    check("旧 requirements.txt 保留（3.8 legacy 用）", "pyinstaller==5.13.2" in old)


def case_build_tool():
    print("\n[2] 构建脚本 build_exe.py")
    tool = load_tool("build_exe")
    src = (BASE / "tools" / "build_exe.py").read_text(encoding="utf-8")

    check("默认走 3.12", '_local_python("3.12")' in src)
    check("支持 --legacy 走 3.8", "--legacy" in src and '_local_python("3.8")' in src)
    check("支持 --python 指定解释器", "--python" in src)
    check("支持 --no-installer", "--no-installer" in src)
    check("解释器预检 PyInstaller（缺依赖先说明装哪份 requirements）",
          "requirements-312.txt" in src and "PyInstaller" in src)
    check("调用 sign_build.py", "sign_build.py" in src)
    check("调用 write_build_info.py", "write_build_info.py" in src)
    check("调用 ISCC 出安装包", "installer.iss" in src and "ISCC" in src)
    check("输出 SHA-256", "_sha256" in src)
    check("环境不满足时退出码 2", "SystemExit" in src)
    check("缺 PyInstaller 时提示 3.12 与 3.8 两套安装命令",
          "requirements-312.txt" in src and "requirements.txt" in src)

    # 纯函数行为
    check("_sha256 对同一文件稳定", tool._sha256(BASE / "run.py") == tool._sha256(BASE / "run.py"))
    check("_sha256 是大写十六进制", re.fullmatch(r"[0-9A-F]{64}", tool._sha256(BASE / "run.py")) is not None)
    check("_local_python 对不存在的版本返回 None",
          tool._local_python("3.99") is None)
    found312 = tool._local_python("3.12")
    check("_local_python 返回值要么是 None 要么是存在的文件",
          found312 is None or found312.exists(), found312)
    check("ISCC 路径指向 Inno Setup 6", "Inno Setup 6" in str(tool.ISCC))


def case_spec():
    print("\n[3] build.spec 与 PyInstaller 6 兼容")
    spec = (BASE / "build.spec").read_text(encoding="utf-8")
    check("数据目录带模板/静态/内置数据", all(k in spec for k in
                                        ('"app/templates"', '"app/static"', '"app/data"')))
    check("隐藏导入覆盖 paramiko / cryptography / pyftpdlib",
          all(k in spec for k in ("collect_submodules(\"paramiko\")",
                                  "collect_submodules(\"cryptography\")",
                                  "collect_submodules(\"pyftpdlib\")")))
    check("包含 Windows 服务相关隐藏导入",
          all(k in spec for k in ("servicemanager", "win32serviceutil", "win32event")))
    check("单文件控制台程序", "console=True" in spec and "WeishiFTP" in spec)
    check("带版本资源与图标", 'version="version_info.txt"' in spec and 'icon=["app.ico"]' in spec)
    check("不依赖 5.x 专有参数（argv_emulation 仅为兼容保留）",
          "argv_emulation" not in spec.split("EXE(")[1].replace("argv_emulation=False", ""))


def case_ci():
    print("\n[4] CI 与安装验证")
    ci = (BASE / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    check("CI 登记 2.0.1 用例", "test_201_throttle.py" in ci)
    check("CI 登记 2.0.2 用例", "test_202_packaging.py" in ci)
    check("CI 矩阵仍含 3.12", '"3.12"' in ci)
    check("CI 矩阵仍含 3.8（legacy 证明老环境可跑）", '"3.8"' in ci)

    inst = (BASE / ".github" / "workflows" / "install-check.yml").read_text(encoding="utf-8")
    check("安装验证改用 Python 3.12", 'python-version: "3.12"' in inst)
    check("安装验证装 3.12 依赖", "requirements-312.txt" in inst)
    check("安装验证仍走 verify_install.py", "verify_install.py" in inst)


def case_docs():
    print("\n[5] 文档口径")
    readme = (BASE / "README.md").read_text(encoding="utf-8")
    check("README 提到 build_exe.py", "build_exe.py" in readme)
    check("README 说明默认 3.12 打包", "3.12" in readme and ("打包" in readme))
    check("README 提到 legacy 3.8 包", "legacy" in readme.lower())
    check("README 提到 requirements-312.txt", "requirements-312.txt" in readme)

    chg = (BASE / "CHANGELOG.md").read_text(encoding="utf-8")
    check("CHANGELOG 有 2.0.2 段", "## 2.0.2" in chg)
    check("CHANGELOG 说明 3.12 打包", "3.12" in chg and "打包" in chg)


def main():
    case_requirements()
    case_build_tool()
    case_spec()
    case_ci()
    case_docs()
    print("\n2.0.2 3.12 打包链迁移：通过 %d 项，失败 %d 项" % (TOTAL[0], len(FAILS)))
    if FAILS:
        print("失败项：", FAILS)
        sys.exit(1)


if __name__ == "__main__":
    main()
