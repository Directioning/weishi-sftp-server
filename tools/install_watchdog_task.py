"""注册 / 查看 / 删除看门狗计划任务（2.1.1）。

看门狗不能跟被看护的进程活在同一个进程里，所以用 Windows 计划任务每 5 分钟跑一次
``--watchdog-once``：读心跳，超时就把服务拉起来，然后自己退出。这样即使 Web 管理台、
SFTP 服务同时卡死，计划任务照样能执行。

用法（管理员 PowerShell / CMD）：

    python tools/install_watchdog_task.py --show
    python tools/install_watchdog_task.py --install --exe "C:\\Program Files\\WeishiFTP\\WeishiFTP.exe"
    python tools/install_watchdog_task.py --install --mode portable --exe D:\\WeishiFTP\\WeishiFTP.exe
    python tools/install_watchdog_task.py --remove

只读操作（--show / --dry-run）不需要管理员；--install / --remove 需要管理员。
"""
from __future__ import annotations

import argparse
import subprocess
import sys

TASK_NAME = "WeishiFTP-Watchdog"
INTERVAL_MINUTES = 5


def _run(cmd: list[str]) -> tuple[int, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="ignore")
    return int(proc.returncode or 0), ((proc.stdout or "") + (proc.stderr or "")).strip()


def show() -> int:
    code, out = _run(["schtasks", "/Query", "/TN", TASK_NAME, "/V", "/FO", "LIST"])
    if code != 0:
        print(f"没有找到计划任务 {TASK_NAME}：{out[:300]}")
        return 1
    keys = ("TaskName", "Status", "Task To Run", "Start In", "Schedule Type",
            "Repeat: Every", "Run As User", "Last Run Time", "Last Result", "Next Run Time")
    for line in out.splitlines():
        line = line.strip()
        if any(line.startswith(k + ":") for k in keys):
            print(line)
    return 0


def install(exe: str, mode: str, dry_run: bool) -> int:
    if not exe:
        print("必须用 --exe 指定 WeishiFTP.exe 的绝对路径")
        return 1
    args = f'"{exe}" --watchdog-once --watchdog-mode {mode}'
    if mode == "portable":
        args += f' --watchdog-exe "{exe}"'
    cmd = ["schtasks", "/Create", "/TN", TASK_NAME, "/TR", args,
           "/SC", "MINUTE", "/MO", str(INTERVAL_MINUTES),
           "/RU", "SYSTEM", "/RL", "HIGHEST", "/F"]
    print("将执行：" + " ".join(cmd))
    if dry_run:
        return 0
    code, out = _run(cmd)
    print(out[:600] if out else f"返回码 {code}")
    if code == 0:
        print(f"已注册计划任务 {TASK_NAME}：每 {INTERVAL_MINUTES} 分钟跑一次看门狗")
        print("提示：管理台「系统设置 → 自愈与看门狗」里的「启用看门狗拉起」必须保持勾选。")
        return 0
    print("注册失败：请确认以管理员身份运行，且系统策略允许创建 SYSTEM 计划任务")
    return code


def remove(dry_run: bool) -> int:
    cmd = ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"]
    print("将执行：" + " ".join(cmd))
    if dry_run:
        return 0
    code, out = _run(cmd)
    print(out[:400] if out else f"返回码 {code}")
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="唯识科技SFTP 看门狗计划任务")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--remove", action="store_true")
    parser.add_argument("--show", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--exe", default="")
    parser.add_argument("--mode", choices=["service", "portable"], default="service")
    args = parser.parse_args(argv)
    if args.show:
        return show()
    if args.remove:
        return remove(args.dry_run)
    if args.install:
        return install(args.exe, args.mode, args.dry_run)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
