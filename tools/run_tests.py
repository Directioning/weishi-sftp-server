# -*- coding: utf-8 -*-
"""统一测试运行器（1.9.13 新增）。

之前每版 README 的「测试项数」靠人工数，历史上出现过徽章与正文不一致（审查意见 #63）。
这里把计数规则固定下来，README、CHANGELOG、CI 统一引用本脚本的输出：

1. 逐个执行 tests/test_*.py，用当前解释器（默认 py38 基线）；
2. 每个脚本的项数取值优先级：
   ① 脚本自己打印的汇总（「通过 N 项，失败 M 项」/「N/M 通过」/「N 通过 / M 失败」）；
   ② 没有汇总的脚本，数断言标记行（[PASS]/[OK]/[ok]/[FAIL]），以及以 ok 结尾的用例行；
   ③ 两者都没有但退出码为 0 的，记 1 项（表示该脚本整体通过）；
3. 任一脚本退出码非 0 或自报失败项 > 0，整体判红，退出码 1。

用法：
    python tools/run_tests.py                 # 用当前解释器跑全部脚本
    python tools/run_tests.py --python PATH   # 指定解释器（如 tools/py313/Scripts/python.exe）
    python tools/run_tests.py --quiet         # 只打印汇总
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"

RE_SUMMARY_A = re.compile(r"通过 (\d+) 项，失败 (\d+) 项")
RE_SUMMARY_B = re.compile(r"结果：(\d+)/(\d+) 通过")
RE_SUMMARY_C = re.compile(r"(\d+) 通过 / (\d+) 失败")
RE_MARK = re.compile(r"^\s*\[(PASS|OK|ok|FAIL)\]", re.MULTILINE)
RE_OK_LINE = re.compile(r"\bok\b\s*$", re.MULTILINE)
RE_PASS_WORD = re.compile(r"全部通过|所有测试通过|all .*tests passed")


def count_output(text: str, code: int) -> tuple[int, int, str]:
    """返回 (项数, 失败数, 计数来源)。"""
    for pattern, kind in ((RE_SUMMARY_A, "summary"), (RE_SUMMARY_B, "summary"),
                          (RE_SUMMARY_C, "summary")):
        found = pattern.findall(text)
        if found:
            passed, failed = found[-1]
            passed, failed = int(passed), int(failed)
            if kind == "summary" and pattern is RE_SUMMARY_B:
                failed = failed - passed
            return passed, max(0, failed), "脚本汇总"
    marks = len(RE_MARK.findall(text))
    ok_lines = len(RE_OK_LINE.findall(text))
    if marks or ok_lines:
        return max(marks, ok_lines), 0, "断言标记"
    if code == 0 and RE_PASS_WORD.search(text):
        return 1, 0, "整体通过"
    return (1, 0, "整体通过") if code == 0 else (0, 1, "无输出")


def live_ports() -> list[int]:
    """看一眼本机有哪些「真实实例端口」在监听（2.1.47 硬隔离用）。"""
    import socket
    hits = []
    for port in (8080, 2222, 2121):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                hits.append(port)
        except OSError:
            continue
    return hits


ISOLATE_DIR = ROOT / "tools" / "ci_isolate"

# 本机的 py38/py312 目录里都有 `python3xx._pth`（嵌入式布局），这时 PYTHONPATH 会被
# 忽略，sitecustomize 不会被自动加载。所以隔离钩子改成用 `-c` 引导脚本显式导入，
# 再 runpy 跑测试文件——脚本里的 `__file__` / `__name__ == "__main__"` 行为不变。
ISOLATE_BOOT = (
    "import os, runpy, sys\n"
    "iso = os.environ.get('CI_ISOLATE_DIR')\n"
    "if iso:\n"
    "    sys.path.insert(0, iso)\n"
    "    try:\n"
    "        import sitecustomize  # noqa: F401  # 装上连接隔离\n"
    "    except Exception as exc:\n"
    "        print('[隔离失败] 钩子没装上：%r' % (exc,))\n"
    "script = sys.argv[1]\n"
    "sys.argv = [script]\n"
    "runpy.run_path(script, run_name='__main__')\n"
)


def isolate_env(hits: list[int]) -> dict[str, str]:
    """给子进程加上「禁止连接本机真实实例端口」的钩子环境。"""
    env = dict(os.environ)
    env["CI_ISOLATE_LIVE_PORTS"] = ",".join(str(p) for p in hits)
    env["CI_ISOLATE_DIR"] = str(ISOLATE_DIR)
    old = env.get("PYTHONPATH") or ""
    env["PYTHONPATH"] = (str(ISOLATE_DIR) + (os.pathsep + old if old else ""))
    return env


def live_instance_hint(hits: list[int]) -> str:
    """起跑前说明这一轮怎么隔离——别让回归的探针打到线上实例。

    2026-12-30 的教训：升级当天回归跑着，服务端 2222/8080 上挂着真实实例，
    日志里出现「真实实例被外部连接」的痕迹，事后分不清是测试还是用户。
    2.1.47 起默认直接挡掉，不再只是提醒。
    """
    if not hits:
        return ""
    return ("[隔离] 本机 127.0.0.1 上已有实例在监听 %s——本轮回归禁止连接这些端口"
            "（测试自己的临时端口不受影响）。要放行某个端口：设 CI_ISOLATE_ALLOW_PORTS。"
            % "/".join(str(p) for p in hits))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--require-clean", action="store_true",
                        help="（保留兼容）本机有真实实例即拒绝起跑；2.1.48 起这是默认行为")
    parser.add_argument("--isolate", action="store_true",
                        help="本机有真实实例时，隔离掉对这些端口的连接后照跑（推荐）")
    parser.add_argument("--no-isolate", action="store_true",
                        help="本机有真实实例时也照跑、且不隔离（确认要连线上才用）")
    args = parser.parse_args()

    scripts = sorted(TESTS.glob("test_*.py"))
    if not scripts:
        print("没有找到测试脚本")
        return 1
    hits = live_ports()
    # 2.1.48（Muse 2026-12-30 派活 1）：有真实实例在监听时，默认直接拒绝起跑并写明原因，
    # 不再「悄悄隔离照跑」——悄悄跑过一次，事后就分不清谁连了线上实例、谁把端口写坏了。
    if hits and not (args.isolate or args.no_isolate):
        print("[拒绝起跑] 本机 127.0.0.1 上已有实例在监听 %s。" % "/".join(str(p) for p in hits))
        print("          这轮回归会打到真实实例上，或者把它的设置改坏，所以默认不跑。")
        print("          三选一：")
        print("            1) 停掉真实实例再跑：Stop-Service WeishiFTP")
        print("            2) 照跑但禁止连这些端口：加 --isolate")
        print("            3) 确实要连线上实例：加 --no-isolate（会在日志里留下痕迹）")
        return 2
    env = dict(os.environ)
    isolated = bool(hits) and not args.no_isolate

    if isolated:
        print(live_instance_hint(hits))
        if not ISOLATE_DIR.exists():
            print("[拒绝起跑] 找不到隔离钩子 %s，不敢在不隔离的情况下跑。" % ISOLATE_DIR)
            return 2
        env = isolate_env(hits)
    total = 0
    bad: list[str] = []
    for script in scripts:
        cmd = [args.python, "-c", ISOLATE_BOOT, str(script)] if isolated \
            else [args.python, str(script)]
        proc = subprocess.run(cmd, capture_output=True, cwd=str(ROOT), env=env)
        raw = (proc.stdout or b"") + (proc.stderr or b"")
        text = raw.decode("utf-8", "replace")
        if "�" in text:
            try:
                text = raw.decode("mbcs")
            except (LookupError, UnicodeDecodeError):
                pass
        count, failed, source = count_output(text, proc.returncode)
        total += count
        status = "OK" if proc.returncode == 0 and failed == 0 else "FAIL"
        if status == "FAIL":
            bad.append(script.name)
        if not args.quiet:
            print("[%s] %-32s %3d 项（%s）" % (status, script.name, count, source))
    print("\n脚本 %d 个，合计 %d 项，失败脚本 %d 个" % (len(scripts), total, len(bad)))
    if bad:
        print("失败脚本：" + ", ".join(bad))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
