# -*- coding: utf-8 -*-
"""CI 单步执行器：边跑边落日志，失败照样失败，但日志留得下来。

背景（2.1.37）：CI 的兼容线（py38 全量）、打包线（build exe）和安装检查
历史一直红，本地却绿；想定因必须看那一步的完整输出，可 Actions 的 job
日志接口拿不到正文（302→401）。与其等权限，不如让每一步自己把输出写进
`ci-logs/<name>.log` 当作 artifact 上传：红在哪、第一处报错是什么，
从 artifact 就能直接读到。

用法（在 workflow 里替代原来的 `python tests/xxx.py`）：

    python tools/ci_run.py --name selftest -- python tests/selftest.py

行为：
- 子进程 stdout/stderr 合并，实时转印到控制台（Actions 里照样看得见）；
- 同时追加写 `ci-logs/<name>.log`，头部记命令、Python 版本、平台、时间；
- 子进程退出码原样返回 —— 红就是红，不吞错；
- 起不来（找不到命令之类）记一条并返回 1。
"""
from __future__ import annotations

import argparse
import datetime
import os
import platform
import subprocess
import sys
from pathlib import Path

LOG_DIR = Path("ci-logs")


def _safe(name: str) -> str:
    safe = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in str(name or "step"))
    return (safe or "step")[:60]


def _open_log(name: str) -> "tuple[Path, object]":
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / ("%s.log" % (_safe(name),))
    try:
        fh = open(path, "a", encoding="utf-8", errors="replace")
    except OSError as exc:
        print("[ci_run] 打不开日志文件 %s（%r），只输出到控制台" % (path, exc))
        return path, None
    return path, fh


def _header(name: str, cmd: list[str]) -> list[str]:
    now = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")
    return [
        "=" * 78,
        "[ci_run] step   : %s" % name,
        "[ci_run] cmd    : %s" % " ".join(cmd),
        "[ci_run] python : %s" % sys.version.split()[0],
        "[ci_run] plat   : %s %s" % (platform.system(), platform.release()),
        "[ci_run] cwd    : %s" % os.getcwd(),
        "[ci_run] start  : %s" % now,
    ]


def run(name: str, cmd: list[str]) -> int:
    path, fh = _open_log(name)
    header = _header(name, cmd)

    def emit(line: str) -> None:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
        if fh is not None:
            fh.write(line + "\n")
            fh.flush()

    for line in header:
        emit(line)

    if not cmd:
        emit("[ci_run] 没给命令，直接失败")
        code = 1
    else:
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                bufsize=1, universal_newlines=True,
                encoding="utf-8", errors="replace",
            )
        except OSError as exc:
            emit("[ci_run] 启动子进程失败：%r" % (exc,))
            proc = None
            code = 1
        if proc is not None:
            assert proc.stdout is not None
            for line in proc.stdout:
                emit(line.rstrip("\r\n"))
            code = proc.wait()

    emit("[ci_run] exit   : %d" % code)
    emit("[ci_run] log    : %s" % path.as_posix())
    if fh is not None:
        fh.close()
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CI 单步执行器（带日志落盘）")
    parser.add_argument("--name", required=True, help="步骤名，日志文件名用它")
    parser.add_argument("cmd", nargs=argparse.REMAINDER, help="要跑的命令，前面可带 --")
    args = parser.parse_args(argv)
    cmd = list(args.cmd or [])
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    return run(args.name, cmd)


if __name__ == "__main__":
    sys.exit(main())
