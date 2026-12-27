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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    scripts = sorted(TESTS.glob("test_*.py"))
    if not scripts:
        print("没有找到测试脚本")
        return 1
    total = 0
    bad: list[str] = []
    for script in scripts:
        proc = subprocess.run([args.python, str(script)], capture_output=True,
                              cwd=str(ROOT))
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
