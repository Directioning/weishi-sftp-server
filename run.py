"""启动入口：控制台模式、Windows 服务模式与运维命令。"""
from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
from pathlib import Path
import threading
import time
import urllib.error
import urllib.request
import webbrowser

SERVICE_NAME = "WeishiFTP"
ADMIN_URL = "http://127.0.0.1:8080"


def is_admin() -> bool:
    """当前进程是否具有管理员权限。"""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def message_box(text: str, error: bool = False) -> None:
    """windowed exe 没有控制台，用系统弹窗反馈。"""
    try:
        ctypes.windll.user32.MessageBoxW(
            None, text, "唯识科技SFTP",
            0x00000010 if error else 0x00000040,
        )
    except Exception:
        pass


def open_admin_page() -> None:
    """交给 explorer 打开默认浏览器，避免在提权进程里启动浏览器。"""
    try:
        subprocess.Popen(["explorer.exe", ADMIN_URL])
    except Exception:
        try:
            webbrowser.open(ADMIN_URL)
        except Exception:
            pass


def service_is_installed() -> bool:
    """查询 Windows 服务是否已注册（不要求管理员权限）。"""
    try:
        proc = subprocess.run(
            ["sc.exe", "query", SERVICE_NAME],
            capture_output=True, text=True, errors="ignore",
        )
        return proc.returncode == 0
    except Exception:
        return False


def start_service_and_open() -> int:
    """启动 Windows 服务并等待管理台就绪，然后打开管理台。

    非管理员会通过 UAC 重新启动本 exe（仍带 --start-service）。
    """
    # 控制台版 exe 被快捷方式拉起时会闪一下黑窗，这里立即隐藏
    try:
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:
        pass

    if not is_admin():
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, "--start-service", None, 1
        )
        if rc <= 5:
            message_box(
                "启动服务需要管理员权限。\n\n"
                "请在弹出的用户账户控制窗口中选择“是”；\n"
                "或右键快捷方式，选择“以管理员身份运行”。",
                error=True,
            )
        return 0

    proc = subprocess.run(
        ["sc.exe", "start", SERVICE_NAME],
        capture_output=True, text=True, errors="ignore",
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    already = "1056" in output or "RUNNING" in output.upper()
    if proc.returncode != 0 and not already:
        message_box(
            "Windows 服务 WeishiFTP 启动失败。\n\n"
            f"{output.strip()[-600:]}\n\n"
            "请检查：\n"
            "1. 是否已安装唯识科技SFTP；\n"
            "2. 端口 2222 / 8080 是否被其他程序占用；\n"
            "3. 数据目录 C:\\ProgramData\\WeishiFTP\\app.log。",
            error=True,
        )
        return 1

    # 服务启动后管理台通常 1~3 秒内就绪；最多等 15 秒
    for _ in range(15):
        try:
            urllib.request.urlopen(ADMIN_URL, timeout=1)
            break
        except urllib.error.HTTPError:
            break  # 401/302 也说明管理台已经在监听
        except Exception:
            time.sleep(1)

    open_admin_page()
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="WeishiFTP",
        description="唯识科技SFTP：SFTP 服务 + Web 管理台",
    )
    parser.add_argument("--data-dir", help="数据目录（数据库、主机密钥、日志）")
    parser.add_argument("--no-open", action="store_true", help="启动后不自动打开管理台")
    parser.add_argument("--service-run", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--init-only", action="store_true", help="仅初始化数据并退出（安装器调用）")
    parser.add_argument("--set-web-host", choices=["127.0.0.1", "::1", "0.0.0.0"],
                        help=argparse.SUPPRESS)
    parser.add_argument("--reset-admin", action="store_true", help="重置管理员密码并生成新密码文件")
    parser.add_argument("--start-service", action="store_true",
                        help="启动已安装的 Windows 服务并打开管理台（快捷方式使用）")
    parser.add_argument("--console", action="store_true",
                        help="已安装服务时仍强制以当前进程前台运行（调试用）")
    parser.add_argument("--version", action="store_true", help="显示版本")
    parser.add_argument("--report", choices=["week", "month", "quarter", "year", "custom"],
                        help="生成一份审计报表后退出（2.0.3）")
    parser.add_argument("--report-from", default="", help="--report custom 的起始日期 YYYY-MM-DD")
    parser.add_argument("--report-to", default="", help="--report custom 的结束日期 YYYY-MM-DD")
    parser.add_argument("--report-out", default="", help="报表输出目录（默认数据目录 reports）")
    parser.add_argument("--report-no-pdf", action="store_true", help="只出 Excel / HTML，不尝试 PDF")
    parser.add_argument("--report-deliver", action="store_true",
                        help="生成后按已配置的 SMTP / Webhook 通道投递")
    parser.add_argument("--backup", default="",
                        help="生成一份全量备份包到指定路径后退出（2.0.4）")
    parser.add_argument("--drill", default="",
                        help="对指定备份包做恢复演练（临时目录真恢复，不动生产数据）")
    parser.add_argument("--plan", default="",
                        help="对指定备份包做跨机迁移前检查，打印可迁移结论")
    # 2.1.1：看门狗（计划任务每 5 分钟跑一次 --watchdog-once）
    parser.add_argument("--watchdog-once", action="store_true",
                        help="检查一次心跳并在超时后拉起服务，然后退出（计划任务用）")
    parser.add_argument("--watchdog-loop", action="store_true", help="看门狗常驻运行")
    parser.add_argument("--watchdog-mode", choices=["service", "portable"], default="service",
                        help="拉起方式：service=sc start 服务；portable=直接跑 exe")
    parser.add_argument("--watchdog-exe", default="", help="portable 模式下要启动的 exe 路径")
    parser.add_argument("--watchdog-stale-minutes", type=float, default=0,
                        help="心跳超时阈值（分钟），0 表示读管理台设置")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.data_dir:
        os.environ["SFTP_DATA_DIR"] = os.path.abspath(args.data_dir)

    if args.version:
        from app.config import APP_NAME, APP_VERSION
        print(f"{APP_NAME} {APP_VERSION}")
        return 0

    # 2.1.1：看门狗必须在「双击 exe 会转去启动服务」那段逻辑之前处理，
    # 否则计划任务调用本 exe 会退化成「启动并打开浏览器」。
    if args.watchdog_once or args.watchdog_loop:
        from app import watchdog as watchdog_mod
        stale = int(args.watchdog_stale_minutes * 60) if args.watchdog_stale_minutes > 0 else None
        exe = args.watchdog_exe or sys.executable
        if args.watchdog_loop:
            watchdog_mod.loop(30.0, stale, args.watchdog_mode, watchdog_mod.SERVICE_NAME, exe)
            return 0
        result = watchdog_mod.run_once(stale_seconds=stale, mode=args.watchdog_mode,
                                       exe=exe)
        print(f"心跳状态：{result['state']}，动作：{result['action']}")
        if result.get("note"):
            print(f"说明：{result['note']}")
        return 0 if result["action"] in ("none", "restart") else 1

    if args.service_run:
        try:
            from app.service import run_dispatcher
        except ImportError as exc:
            print(f"缺少 Windows 服务组件 pywin32：{exc}")
            return 1
        run_dispatcher()
        return 0

    if args.start_service:
        return start_service_and_open()

    # 已安装服务时，用户双击 exe 的意图是恢复服务，而不是再起一个前台实例
    if (not args.console and not args.no_open and not args.data_dir
            and service_is_installed()):
        return start_service_and_open()

    from app.config import APP_NAME, APP_VERSION, DATA_DIR, DB_PATH
    from app.runtime import ADMIN_PASSWORD_FILE, Runtime

    if args.init_only:
        runtime = Runtime()
        print(f"数据目录：{DATA_DIR}")
        if runtime.initial_password:
            print(f"管理员初始密码：{runtime.initial_password}")
            print(f"密码文件：{ADMIN_PASSWORD_FILE}")
        else:
            print("管理员账号已存在，未重新生成密码。")
        return 0

    if args.set_web_host:
        from app.config import DB_PATH
        from app.database import init_db, set_settings, audit
        if not DB_PATH.exists():
            print("数据库不存在，请先执行 --init-only。")
            return 1
        init_db()
        set_settings({"web_host": args.set_web_host})
        audit("settings_update", username="installer",
              detail=f"安装器设置管理台监听地址为 {args.set_web_host}")
        print(f"管理台监听地址已设置为 {args.set_web_host}")
        return 0

    if args.reset_admin:
        runtime = Runtime()
        print(f"新的管理员密码：{runtime.reset_admin()}")
        print(f"密码文件：{ADMIN_PASSWORD_FILE}")
        return 0

    if args.report:
        # 2.0.3：命令行出报表，适合脚本 / 计划任务里直接出成品
        from app import report as report_mod
        from app.database import init_db
        if not DB_PATH.exists():
            print("数据库不存在，请先执行 --init-only。")
            return 1
        init_db()
        result = report_mod.generate(args.report, start=args.report_from,
                                     end=args.report_to,
                                     out_dir=(args.report_out or None),
                                     make_pdf=not args.report_no_pdf)
        print(f"数据目录：{DATA_DIR}")
        print(f"报表名：{result.get('name', '')}")
        for path in result.get("files") or []:
            print(f"  已生成：{path}")
        for err in result.get("errors") or []:
            print(f"  提示：{err}")
        if args.report_deliver and result.get("ok"):
            sent = report_mod.deliver(result["name"])
            print("投递：成功" if sent.get("ok") else
                  "投递失败：" + "；".join(sent.get("errors") or [])[:300])
        return 0 if result.get("ok") else 1

    if args.backup:
        # 2.0.4：命令行出全量备份包，便于计划任务或换机前先跑一次
        from app import backup as backup_mod
        from app.database import init_db
        if not DB_PATH.exists():
            print("数据库不存在，请先执行 --init-only。")
            return 1
        init_db()
        try:
            blob, manifest = backup_mod.create_backup()
        except backup_mod.BackupError as exc:
            print(f"备份失败：{exc}")
            return 1
        target = Path(args.backup)
        if target.is_dir():
            target = target / backup_mod.backup_filename()
        elif target.suffix.lower() != backup_mod.SUFFIX:
            target = target.with_name(backup_mod.backup_filename())
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
        print(f"备份已生成：{target}")
        print(f"  {len(blob)} 字节 · 程序 {manifest['app_version']} · "
              f"账号 {manifest['counts']['users']} · 组 {manifest['counts']['groups']} · "
              f"审计 {manifest['counts']['audit']} 条")
        print(f"  SHA256：{backup_mod._sha256_bytes(blob)}")
        return 0

    if args.drill or args.plan:
        from app import backup as backup_mod
        source = Path(args.drill or args.plan)
        if not source.exists():
            print(f"文件不存在：{source}")
            return 1
        blob = source.read_bytes()
        if args.drill:
            result = backup_mod.drill_restore(blob)
            print(f"恢复演练：{'通过' if result['ok'] else '未通过'}")
            for item in result["checks"]:
                print(f"  [{'ok' if item['ok'] else '!!'}] {item['item']}：{item['detail']}")
            if result.get("kept"):
                print(f"  临时目录已保留：{result.get('workdir')}")
            return 0 if result["ok"] else 1
        plan = backup_mod.plan_migration(blob)
        print(f"迁移前检查：{'可迁移' if plan['ok'] else '不可迁移'}")
        for item in plan["checks"]:
            print(f"  [{item['status']}] {item['item']}：{item['detail']}")
        for item in plan["conflicts"]:
            print(f"  待处理：{item}")
        return 0 if plan["ok"] else 1

    os.environ.setdefault("SFTP_START_REASON", "命令行启动")
    runtime = Runtime()
    print(f"  {APP_NAME}  v{APP_VERSION}")
    print("=" * 64)
    print(f"  数据目录 : {DATA_DIR}")
    print(f"  管理台   : {runtime.web_url()}")
    print(f"  SFTP 端口 : {runtime.sftp.bind_port if runtime.sftp.bind_port else 2222}")
    if runtime.initial_password:
        print(f"  管理员账号 : admin")
        print(f"  初始密码   : {runtime.initial_password}")
        print(f"  密码文件   : {ADMIN_PASSWORD_FILE}")
    print("=" * 64)

    for name, ok, msg in runtime.start_services():
        print(f"  {name:<9}: {msg}")
    ok_web, msg_web = runtime.start_web()
    print(f"  Web 管理台 : {msg_web}")
    print("  按 Ctrl+C 退出；作为生产环境建议注册为 Windows 服务。")
    print("=" * 64)

    if not args.no_open:
        threading.Timer(1.5, lambda: webbrowser.open(runtime.web_url())).start()

    try:
        runtime.run_forever()
    except KeyboardInterrupt:
        pass
    print("服务已退出。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
