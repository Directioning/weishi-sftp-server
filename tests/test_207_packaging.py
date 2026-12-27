# -*- coding: utf-8 -*-
"""2.0.7：依赖分层、锁文件、打包后冒烟与 CI 三线。

覆盖：

1. `requirements/` 五份清单 + 两份锁文件存在，每一行都是精确锁定；
2. 分层「只重新归类、不改版本」：runtime ∪ build == requirements-312.txt，legacy == requirements.txt；
3. 运行层不含打包期包（PyInstaller / pefile / altgraph），打包层含；
4. 代码里真正 import 的第三方包必须在 runtime 清单里（防止「本机能跑是因为装了打包工具」）；
5. 锁文件可解析、含关键包、不含 pip/setuptools、与清单版本不矛盾；
6. `build_exe.py` 打完做冒烟（--version / --init-only），且有 --skip-smoke；
7. CI 三条线（strict / compat / packaging）各自装对应层，打包线真的执行一次打包；
8. README 的分层说明与安装命令。
"""
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
REQ = BASE / "requirements"

FAILS = []
TOTAL = [0]


def check(name, cond, detail=""):
    TOTAL[0] += 1
    if cond:
        print("  [ok] %s" % name)
    else:
        print("  [FAIL] %s %s" % (name, detail))
        FAILS.append(name)


def parse_pins(path):
    """返回 (pins, includes)；pins 全部小写包名。"""
    pins, includes = {}, []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-r "):
            includes.append(line[3:].strip())
            continue
        m = re.match(r"^([A-Za-z0-9_.\-]+)==([0-9][^\s;#]*)$", line)
        if not m:
            raise ValueError("非精确锁定行：%s" % line)
        pins[m.group(1).lower()] = m.group(2)
    return pins, includes


STDLIB_FALLBACK = {
    "abc", "argparse", "ast", "base64", "binascii", "bisect", "calendar", "collections",
    "configparser", "contextlib", "copy", "csv", "ctypes", "datetime", "decimal", "difflib",
    "email", "enum", "errno", "fcntl", "filecmp", "fileinput", "fnmatch", "fractions",
    "ftplib", "functools", "gc", "getpass", "gettext", "glob", "gzip", "hashlib", "heapq",
    "hmac", "html", "http", "imaplib", "importlib", "inspect", "io", "ipaddress", "itertools",
    "json", "logging", "lzma", "mailbox", "math", "mimetypes", "multiprocessing", "ntpath",
    "operator", "os", "pathlib", "pickle", "platform", "plistlib", "pprint", "queue",
    "random", "re", "secrets", "select", "shlex", "shutil", "signal", "smtplib", "socket",
    "socketserver", "sqlite3", "ssl", "stat", "statistics", "string", "struct", "subprocess",
    "sys", "sysconfig", "tarfile", "tempfile", "textwrap", "threading", "time", "timeit",
    "traceback", "types", "typing", "unicodedata", "unittest", "urllib", "uuid", "venv",
    "warnings", "weakref", "webbrowser", "xml", "xmlrpc", "zipfile", "zlib", "zoneinfo",
    "dataclasses", "enum", "functools", "concurrent", "asyncio", "posixpath", "nt",
    "msvcrt", "winreg", "win32api_placeholder", "_winapi", "test", "curses", "pdb",
    "tkinter", "wave", "aifc", "array", "audioop", "chunk", "codecs", "codeop", "colorsys",
    "compileall", "cProfile", "crypt_placeholder", "dis", "doctest", "encodings", "faulthandler",
    "graphlib", "grp", "gzip", "idlelib", "keyword", "lib2to3", "linecache", "locale",
    "marshal", "mimetypes", "modulefinder", "netrc", "nis", "nntplib", "numbers", "opcode",
    "optparse", "ossaudiodev", "pdb", "pipes", "pkgutil", "poplib", "posix", "pwd",
    "py_compile", "pyclbr", "pydoc", "readline", "reprlib", "resource", "rlcompleter",
    "runpy", "sched", "shelve", "site", "sndhdr", "spwd", "stringprep", "sunau", "symtable",
    "syslog", "tabnanny", "telnetlib", "termios", "this", "token", "tokenize", "trace",
    "tracemalloc", "tty", "turtle", "uu", "warnings", "wsgiref", "xdrlib", "zipapp",
}

# import 名 -> 发行包名
DIST_MAP = {
    "flask": "flask", "werkzeug": "werkzeug", "jinja2": "jinja2", "markupsafe": "markupsafe",
    "itsdangerous": "itsdangerous", "click": "click", "blinker": "blinker",
    "paramiko": "paramiko", "bcrypt": "bcrypt", "cryptography": "cryptography",
    "nacl": "pynacl", "OpenSSL": "pyopenssl", "pyftpdlib": "pyftpdlib",
    "waitress": "waitress", "openpyxl": "openpyxl",
    "win32api": "pywin32", "win32con": "pywin32", "win32event": "pywin32",
    "win32file": "pywin32", "win32net": "pywin32", "win32security": "pywin32",
    "win32service": "pywin32", "win32serviceutil": "pywin32", "win32timezone": "pywin32",
    "win32traceutil": "pywin32", "winerror": "pywin32", "pywintypes": "pywin32",
    "pythoncom": "pywin32", "servicemanager": "pywin32", "win32com": "pywin32",
}


def stdlib_names():
    names = set(STDLIB_FALLBACK) | set(sys.builtin_module_names)
    try:
        names |= set(sys.stdlib_module_names)  # 3.10+
    except AttributeError:
        pass
    return names


def imports_in_app():
    std = stdlib_names()
    found = {}
    files = sorted(list((BASE / "app").rglob("*.py")) + [BASE / "run.py"])
    for path in files:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^\s*(?:from|import)\s+([A-Za-z_][A-Za-z0-9_]*)", line)
            if not m:
                continue
            mod = m.group(1)
            if mod in std or mod in ("__future__", "app", "tools", "tests"):
                continue
            if mod.startswith("_"):
                continue
            rel = path.relative_to(BASE).as_posix()
            found.setdefault(mod, rel)
    return found


def case_layout():
    print("\n[1] 清单与锁文件存在且格式正确")
    expect = ["runtime.txt", "build.txt", "test.txt", "production.txt", "legacy.txt",
              "lock-312.txt", "lock-38.txt"]
    for name in expect:
        check("requirements/%s 存在" % name, (REQ / name).exists())

    for name in expect[:5]:
        path = REQ / name
        if not path.exists():
            continue
        try:
            pins, inc = parse_pins(path)
            ok = True
        except ValueError as exc:
            ok = False
            pins, inc = {}, []
            check("requirements/%s 每行都是精确锁定" % name, False, str(exc))
        if ok:
            # test / production 只有 -r runtime.txt、没有自己的 pin，属正常
            check("requirements/%s 每行都是精确锁定（%d 个自带 pin%s）"
                  % (name, len(pins), "，含 -r 继承" if inc else ""), bool(pins) or bool(inc))


def case_split():
    print("\n[2] 分层只重新归类、不改版本")
    rt, rt_inc = parse_pins(REQ / "runtime.txt")
    bd, bd_inc = parse_pins(REQ / "build.txt")
    ts, ts_inc = parse_pins(REQ / "test.txt")
    pr, pr_inc = parse_pins(REQ / "production.txt")
    lg, _ = parse_pins(REQ / "legacy.txt")

    p312, _ = parse_pins(BASE / "requirements-312.txt")
    p38, _ = parse_pins(BASE / "requirements.txt")

    check("runtime ∪ build == requirements-312.txt（包集合一致）",
          set(rt) | set(bd) == set(p312),
          "多出 %s 少 %s" % (sorted(set(p312) - set(rt) - set(bd))[:5],
                            sorted((set(rt) | set(bd)) - set(p312))[:5]))
    for pkg in sorted(set(p312)):
        got = rt.get(pkg) or bd.get(pkg)
        if got != p312[pkg]:
            check("版本与 3.12 口径一致：%s" % pkg, False, "%s != %s" % (got, p312[pkg]))
            break
    else:
        check("每个包版本都与 requirements-312.txt 一致", True)
    check("runtime 与 build 无重叠", not (set(rt) & set(bd)),
          sorted(set(rt) & set(bd))[:5])
    check("legacy == requirements.txt（3.8 口径原样保留）", lg == p38,
          "差异 %s" % sorted(set(lg.items()) ^ set(p38.items()))[:5])

    check("build.txt 用 -r runtime.txt 引用运行层", "runtime.txt" in bd_inc, bd_inc)
    check("test.txt 用 -r runtime.txt", "runtime.txt" in ts_inc, ts_inc)
    check("production.txt 用 -r runtime.txt", "runtime.txt" in pr_inc, pr_inc)
    check("test/production 不额外引第三方包（只继承 runtime）", not ts and not pr,
          "test=%s production=%s" % (sorted(ts)[:3], sorted(pr)[:3]))

    check("打包层含 pyinstaller", "pyinstaller" in bd)
    check("打包层含 pefile / altgraph / pyinstaller-hooks-contrib",
          all(k in bd for k in ("pefile", "altgraph", "pyinstaller-hooks-contrib")))
    check("运行层不含打包期包（pyinstaller / pefile / altgraph / pywin32-ctypes）",
          not (set(rt) & {"pyinstaller", "pefile", "altgraph", "pywin32-ctypes"}),
          sorted(set(rt) & {"pyinstaller", "pefile", "altgraph", "pywin32-ctypes"}))
    check("运行层含 flask / paramiko / pyftpdlib / waitress / pywin32",
          all(k in rt for k in ("flask", "paramiko", "pyftpdlib", "waitress", "pywin32")))


def case_imports():
    print("\n[3] 代码实际 import 的包都在运行层")
    rt, _ = parse_pins(REQ / "runtime.txt")
    imports = imports_in_app()
    check("扫描到第三方 import（%d 个模块）" % len(imports), len(imports) >= 8, imports.keys())
    unknown = [m for m in imports if m not in DIST_MAP]
    check("所有第三方 import 都能映射到发行包", not unknown, unknown)
    missing = []
    for mod, where in sorted(imports.items()):
        dist = DIST_MAP.get(mod)
        if dist and dist not in rt:
            missing.append("%s(%s) <- %s" % (mod, dist, where))
    check("import 的包全部在 runtime 清单里", not missing, missing)
    check("win32xxx 统一映射到 pywin32（Windows 服务依赖）",
          any(m.startswith("win32") for m in imports) and "pywin32" in rt)


def case_locks():
    print("\n[4] 锁文件")
    for tag, main_file, must in (("312", "build.txt", ("pyinstaller", "flask", "paramiko")),
                                 ("38", "legacy.txt", ("pyinstaller", "flask", "paramiko"))):
        path = REQ / ("lock-%s.txt" % tag)
        if not path.exists():
            continue
        try:
            pins, _ = parse_pins(path)
            ok = True
        except ValueError as exc:
            ok = False
            pins = {}
            check("lock-%s.txt 可解析（每行精确锁定）" % tag, False, str(exc))
        if not ok:
            continue
        check("lock-%s.txt 可解析（%d 个包）" % (tag, len(pins)), True)
        check("lock-%s.txt 不含 pip / setuptools（引导工具不参与复现）" % tag,
              "pip" not in pins and "setuptools" not in pins)
        check("lock-%s.txt 含 %s" % (tag, " / ".join(must)),
              all(k in pins for k in must))
        check("lock-%s.txt 含 pywin32（Windows 服务）" % tag, "pywin32" in pins)
        main_pins, _ = parse_pins(REQ / main_file)
        conflicts = [k for k in main_pins if k in pins and pins[k] != main_pins[k]]
        check("lock-%s.txt 与 %s 版本不矛盾" % (tag, main_file), not conflicts, conflicts)

    l312, _ = parse_pins(REQ / "lock-312.txt") if (REQ / "lock-312.txt").exists() else ({}, [])
    l38, _ = parse_pins(REQ / "lock-38.txt") if (REQ / "lock-38.txt").exists() else ({}, [])
    check("3.12 锁文件与 3.8 锁文件确实不同口径（pywin32 版本不同）",
          bool(l312) and bool(l38) and l312.get("pywin32") != l38.get("pywin32"),
          "%s vs %s" % (l312.get("pywin32"), l38.get("pywin32")))


def case_build_tool():
    print("\n[5] 打包后冒烟")
    src = (BASE / "tools" / "build_exe.py").read_text(encoding="utf-8")
    check("有冒烟函数 _smoke_check", "_smoke_check" in src)
    check("冒烟执行 --version", '"--version"' in src)
    check("冒烟执行 --init-only", '"--init-only"' in src)
    check("冒烟要求真的建出数据库", 'rglob("*.db")' in src)
    check("有 --skip-smoke 开关", "--skip-smoke" in src and "skip_smoke" in src)
    check("冒烟用「版本号」比对，不依赖中文串（控制台编码不同也可靠）",
          "_expected_version" in src and "want not in out" in src)
    check("期望版本从 app/config.py 的 APP_VERSION 读", "APP_VERSION" in src)
    check("冒烟在签名/构建信息之后、安装包之前",
          src.index("_smoke_check(exe)") < src.index("installer.iss"))
    check("冒烟失败返回非 0（会中断打包）", "return 1" in src[src.index("def _smoke_check"):])
    check("依赖提示指向 requirements/build.txt 与 legacy.txt",
          "requirements/build.txt" in src and "requirements/legacy.txt" in src)
    check("仍保留老文件提示（requirements-312.txt / requirements.txt）",
          "requirements-312.txt" in src and "requirements.txt" in src)


def case_ci():
    print("\n[6] CI 三线")
    ci = (BASE / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for job in ("strict:", "compat:", "packaging:"):
        check("有独立作业 %s" % job.rstrip(":"), job in ci)
    check("严格线装 requirements/test.txt", "requirements/test.txt" in ci)
    check("兼容线装 requirements/legacy.txt", "requirements/legacy.txt" in ci)
    check("打包线装 requirements/build.txt", "requirements/build.txt" in ci)
    check("严格线不再装打包依赖（不出现 pyinstaller 安装行）",
          "pip install pyinstaller" not in ci)
    check("兼容线跑全量脚本（tools/run_tests.py）", "tools/run_tests.py" in ci)
    check("打包线真的执行 build_exe.py", "tools/build_exe.py" in ci)
    check("打包线用 --no-installer（runner 没有 Inno Setup）",
          "build_exe.py --no-installer" in ci)
    check("严格线仍含 3.12 与 3.13", '"3.12"' in ci and '"3.13"' in ci)
    check("兼容线是 3.8", '"3.8"' in ci)
    check("CI 登记 2.0.3~2.0.7 用例",
          all("tests/test_%s_" % n in ci for n in ("203", "204", "205", "206")))
    check("CI 登记本用例", "test_207_packaging.py" in ci)
    check("三条线互不掩盖（各自独立作业名）",
          ci.count("runs-on:") >= 3)

    inst = (BASE / ".github" / "workflows" / "install-check.yml").read_text(encoding="utf-8")
    check("安装验证改用分层清单（requirements/build.txt）", "requirements/build.txt" in inst)


def case_docs():
    print("\n[7] 文档")
    readme = (BASE / "README.md").read_text(encoding="utf-8")
    for token in ("requirements/runtime.txt", "requirements/build.txt",
                  "requirements/legacy.txt", "requirements/lock-312.txt"):
        check("README 提到 %s" % token, token in readme)
    check("README 有依赖分层表", "| 场景 | 安装命令 | 说明 |" in readme)
    check("README 说明不打安装包时的冒烟开关", "--skip-smoke" in readme)
    check("README 写明打包会冒烟", "冒烟" in readme and "build_exe.py" in readme)


def main():
    case_layout()
    case_split()
    case_imports()
    case_locks()
    case_build_tool()
    case_ci()
    case_docs()
    print("\n2.0.7 依赖分层与打包冒烟：通过 %d 项，失败 %d 项" % (TOTAL[0], len(FAILS)))
    if FAILS:
        print("失败项：", FAILS)
        sys.exit(1)


if __name__ == "__main__":
    main()
