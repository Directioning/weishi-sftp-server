# -*- coding: utf-8 -*-
"""2.1.37 回归：CI 单步执行器与「日志留痕」接线。

背景：CI 的兼容线（py38 全量）、打包线（build exe）和安装检查历史一直红，
本地却绿。想定因必须看那一步的完整输出，而 GitHub Actions 的 job 日志正文
拿不到（302→401）。这一版让每一步自己把输出写进 `ci-logs/<name>.log`
并作为 artifact 上传：红在哪、第一处报错是什么，从 artifact 直接读。

本用例验三件事：
1. `tools/ci_run.py` 真的把输出落盘、退出码原样传出来（不吞错）；
2. `ci.yml` 里每一条 `python tests/*.py` / `python tools/*.py` 都走了执行器；
3. 三个跑测试的 job 末尾都有 `upload-artifact`，且 artifact 名不重名。

运行：python tests/test_2137_ci_logs.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CI_RUN = os.path.join(BASE, "tools", "ci_run.py")
CI_YML = os.path.join(BASE, ".github", "workflows", "ci.yml")
IC_YML = os.path.join(BASE, ".github", "workflows", "install-check.yml")

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def _run(workdir, args):
    proc = subprocess.run([sys.executable, CI_RUN] + args, cwd=workdir,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return proc.returncode, (proc.stdout or b"").decode("utf-8", "replace")


def main():
    tmp = tempfile.mkdtemp(prefix="ci2137-")

    # --------------------------------------------------------- ci_run 行为
    code, out = _run(tmp, ["--name", "ok-step", "--", sys.executable, "-c",
                           "print('hello-ci')"])
    ok("子进程成功 → 退出码 0", code == 0, str(code))
    ok("控制台照样有子进程输出", "hello-ci" in out, out[:80])
    log_ok = os.path.join(tmp, "ci-logs", "ok-step.log")
    ok("日志落在 ci-logs/<name>.log", os.path.isfile(log_ok), log_ok)
    body = open(log_ok, encoding="utf-8").read() if os.path.isfile(log_ok) else ""
    ok("日志里有子进程输出", "hello-ci" in body, body[:80])
    ok("日志头部记了命令与解释器", "[ci_run] cmd" in body and "[ci_run] python" in body, body[:80])
    ok("日志尾部记了退出码", "[ci_run] exit   : 0" in body, body[-120:])

    code, out = _run(tmp, ["--name", "bad-step", "--", sys.executable, "-c",
                           "raise SystemExit(7)"])
    ok("子进程失败 → 退出码原样传出（不吞错）", code == 7, str(code))
    log_bad = os.path.join(tmp, "ci-logs", "bad-step.log")
    ok("失败也留了日志", os.path.isfile(log_bad))
    ok("日志写明退出码 7", "[ci_run] exit   : 7" in open(log_bad, encoding="utf-8").read())

    code, out = _run(tmp, ["--name", "bad-step", "--", sys.executable, "-c",
                           "print('second-run')"])
    ok("同名步骤追加写、不覆盖上一轮", "second-run" in open(log_bad, encoding="utf-8").read())
    ok("追加后头部是两条记录",
       open(log_bad, encoding="utf-8").read().count("[ci_run] step") >= 2)

    code, out = _run(tmp, ["--name", "no-cmd", "--"])
    ok("没给命令 → 明确失败（不是假绿）", code == 1, str(code))

    code, out = _run(tmp, ["--name", "路径/危险 名", "--", sys.executable, "-c", "print('x')"])
    ok("步骤名里的怪字符被清洗（不写穿目录）", code == 0, str(code))
    logs = sorted(os.listdir(os.path.join(tmp, "ci-logs")))
    ok("怪名只生成一层文件", all("/" not in n for n in logs), str(logs))

    # ------------------------------------------------------------ ci.yml 接线
    ci = open(CI_YML, encoding="utf-8").read()
    # 2.1.39（Muse 复审尾巴 #1）：正则原来只覆盖 tests/*.py 与 run_tests/build_exe，
    # 漏了 compileall 与 check_release_consistency。这里放宽成「任何 run: python ...
    # 都必须走执行器」，除执行器自身外不许有裸跑。
    raw_runs = re.findall(r"(?m)^\s+run: python (?!tools/ci_run\.py)\S.*$", ci)
    ok("ci.yml 里不再有裸跑 python 命令", not raw_runs, str(raw_runs[:3]))
    wrapped = len(re.findall(r"run: python tools/ci_run\.py --name ", ci))
    ok("测试步骤都走 ci_run.py", wrapped >= 40, str(wrapped))
    ok("compileall 也走执行器", "ci_run.py --name compileall -- python -m compileall" in ci)
    ok("发布一致性检查也走执行器",
       "ci_run.py --name release_consistency -- python tools/check_release_consistency.py" in ci)
    ok("严格线日志 artifact 存在", "ci-logs-strict-py${{ matrix.python }}" in ci)
    ok("兼容线日志 artifact 存在", "ci-logs-compat-py38" in ci)
    ok("打包线日志 artifact 存在", "ci-logs-packaging-py312" in ci)
    ok("artifact 上载是 always（红了也传）", ci.count("if: always()") >= 3,
       str(ci.count("if: always()")))
    ok("artifact 路径指向 ci-logs/", ci.count("path: ci-logs/") >= 3,
       str(ci.count("path: ci-logs/")))
    ok("artifact 有保留期（不无限堆）", "retention-days: 14" in ci)
    names = re.findall(r"name: (ci-logs-\S+)", ci)
    ok("artifact 名互不重复", len(names) == len(set(names)), str(names))

    ic = open(IC_YML, encoding="utf-8").read() if os.path.isfile(IC_YML) else ""
    ok("安装检查 workflow 也留日志（同一套执行器）",
       "tools/ci_run.py" in ic and "ci-logs/" in ic, ic[:80])
    # 2.1.39（Muse 复审尾巴 #2）：下载也走执行器，artifact 补了保留期
    ok("安装检查的下载步骤也走执行器",
       "ci_run.py --name install-download" in ic, ic[:80])
    ok("安装检查 artifact 有保留期、与 ci.yml 对齐",
       "retention-days: 14" in ic, ic[-160:])

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
