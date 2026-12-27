# -*- coding: utf-8 -*-
"""安装 / 升级 / 卸载自动验证（审查意见 #65）。

在**干净机器**（CI 的 windows runner、或专门的测试机）上按真实用户路径跑一遍：

1. 静默安装 Setup，等它退出；
2. 检查安装目录里有主程序，`WeishiFTP.exe --version` 输出与当前版本一致；
3. 读取安装器登记的注册表数据目录，确认数据库已初始化，并写入一个标记文件；
4. **升级**：用同一个 Setup 再装一次（覆盖安装），确认标记与数据库都还在、版本仍对；
5. **卸载**：静默卸载，确认程序目录已清空，而数据目录里的标记与数据库**仍在**（默认不删用户数据）。

任一步失败即以非零码退出并打印失败原因。

⚠️ 不要在跑着正式服务的机器上执行：安装器会停止并重建 Windows 服务，卸载会删掉服务。
   本机（开发机）请用 `--dry-run` 只做静态检查。

用法：
    python tools/verify_install.py --setup dist/WeishiFTP-Setup-1.9.21.exe
    python tools/verify_install.py --dry-run
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

SETUP_TIMEOUT = 900        # 单次安装 / 卸载最长等待（秒）
SILENT = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/TASKS="]


def log(msg: str) -> None:
    print("[verify] " + msg, flush=True)


def run(cmd: list, timeout: int = SETUP_TIMEOUT) -> tuple:
    """跑一个进程，返回 (退出码, 输出)。超时返回 (124, ...)。"""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "timeout after %ds" % timeout


def read_data_dir() -> str:
    """取安装器登记的注册表数据目录；没有则退回默认 {commonappdata}\\WeishiFTP。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'Software\WeishiFTP') as k:
            val, _ = winreg.QueryValueEx(k, 'DataDir')
            if str(val).strip():
                return str(val).strip().rstrip('\\')
    except Exception:
        pass
    common = os.environ.get('ProgramData') or r'C:\ProgramData'
    return os.path.join(common, 'WeishiFTP')


def _static_checks(setup: Path) -> list:
    """dry-run 用的静态检查：安装脚本与发版脚本是否自洽。"""
    problems = []
    iss = (BASE / 'installer.iss').read_text(encoding='utf-8', errors='replace')
    for needle in ('[Setup]', '[Run]', '[UninstallRun]', 'PrivilegesRequired=admin'):
        if needle not in iss:
            problems.append('installer.iss 缺少 %s' % needle)
    if '--init-only' not in iss:
        problems.append('installer.iss 未调用 --init-only 初始化数据库')
    if 'sc.exe"; Parameters: "create' not in iss:
        problems.append('installer.iss 未注册 Windows 服务')
    if not setup.exists():
        problems.append('安装包不存在：%s' % setup)
    elif setup.stat().st_size < 10 * 1024 * 1024:
        problems.append('安装包体积异常：%d 字节' % setup.stat().st_size)

    from app.config import APP_VERSION
    if str(APP_VERSION) not in setup.name:
        problems.append('安装包文件名与版本不一致：%s != %s' % (setup.name, APP_VERSION))
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='安装 / 升级 / 卸载自动验证')
    ap.add_argument('--setup', default=None, help='安装包路径，默认取 dist 下当前版本')
    ap.add_argument('--dry-run', action='store_true', help='只做静态检查，不真装')
    ap.add_argument('--keep', action='store_true', help='验证完保留安装（默认卸载）')
    args = ap.parse_args(argv)

    from app.config import APP_VERSION
    setup = Path(args.setup) if args.setup else (BASE / 'dist' / ('WeishiFTP-Setup-%s.exe' % APP_VERSION))
    failures = []

    log('版本 %s，安装包 %s' % (APP_VERSION, setup))
    for p in _static_checks(setup):
        failures.append('静态检查：' + p)
    if args.dry_run:
        if failures:
            for f in failures:
                log('✗ ' + f)
            return 1
        log('✓ 静态检查通过（未真装；请在干净机器去掉 --dry-run 跑全流程）')
        return 0
    if failures:
        for f in failures:
            log('✗ ' + f)
        log('静态检查未通过，终止')
        return 1

    work = Path(tempfile.mkdtemp(prefix='verify_inst_'))
    app_dir = work / 'app'
    installed_exe = app_dir / 'WeishiFTP.exe'
    unins = app_dir / 'unins000.exe'

    def install(round_name: str) -> None:
        log('— %s：静默安装到 %s' % (round_name, app_dir))
        code, out = run([str(setup), '/DIR=' + str(app_dir)] + SILENT)
        if code != 0:
            failures.append('%s 安装失败（退出码 %s）\n%s' % (round_name, code, out[-2000:]))
            return
        log('  安装器退出码 0')

    # ---- 1. 首次安装
    install('首次安装')
    if failures:
        return report(failures, work)
    if not installed_exe.exists():
        failures.append('安装目录没有 WeishiFTP.exe：%s' % app_dir)
        return report(failures, work)

    code, out = run([str(installed_exe), '--version'], timeout=120)
    if code != 0 or str(APP_VERSION) not in out:
        failures.append('--version 输出不符（退出码 %s）：%s' % (code, out[-500:]))
    else:
        log('  --version = %s' % out.strip().splitlines()[-1])

    # ---- 2. 数据目录与标记
    data_dir = Path(read_data_dir())
    log('  数据目录 %s' % data_dir)
    db_file = data_dir / 'sftp.db'
    if not db_file.exists():
        failures.append('数据目录没有 sftp.db（安装器未完成初始化）')
    marker = data_dir / ('verify_marker_%d.txt' % int(time.time()))
    try:
        marker.write_text('install-verify %s' % APP_VERSION, encoding='utf-8')
    except Exception as exc:
        failures.append('无法写标记文件：%s' % exc)

    # ---- 3. 覆盖安装（模拟升级）
    install('覆盖安装（升级）')
    if failures:
        return report(failures, work)
    if not installed_exe.exists():
        failures.append('升级后安装目录缺 WeishiFTP.exe')
    if not marker.exists():
        failures.append('升级后标记文件丢失（用户数据被覆盖）')
    if not db_file.exists():
        failures.append('升级后 sftp.db 丢失')
    else:
        log('  ✓ 升级后数据仍在')
    code, out = run([str(installed_exe), '--version'], timeout=120)
    if code != 0 or str(APP_VERSION) not in out:
        failures.append('升级后 --version 不符：%s' % out[-500:])

    if args.keep:
        log('— --keep：保留安装，跳过卸载')
        return report(failures, work, keep=True)

    # ---- 4. 卸载
    log('— 静默卸载')
    if not unins.exists():
        failures.append('没有卸载程序：%s' % unins)
    else:
        code, out = run([str(unins)] + SILENT)
        if code != 0:
            failures.append('卸载失败（退出码 %s）\n%s' % (code, out[-2000:]))
        else:
            log('  卸载器退出码 0')
    time.sleep(2)
    if installed_exe.exists():
        failures.append('卸载后主程序仍在：%s' % installed_exe)
    else:
        log('  ✓ 程序目录已清理')
    if not marker.exists():
        failures.append('卸载后数据目录的标记文件被删了（默认应保留用户数据）')
    else:
        log('  ✓ 数据目录保留')
    if not db_file.exists():
        failures.append('卸载后 sftp.db 被删了（默认应保留用户数据）')
    return report(failures, work)


def report(failures: list, work: Path, keep: bool = False) -> int:
    if not failures:
        log('✓ 全部通过：安装 / 升级 / 卸载与数据保留均符合预期')
        if not keep:
            shutil.rmtree(work, ignore_errors=True)
        return 0
    log('✗ 共 %d 项失败：' % len(failures))
    for f in failures:
        log('  - ' + f.replace('\n', '\n    '))
    log('（工作目录保留在 %s 便于排查）' % work)
    return 1


if __name__ == '__main__':
    sys.exit(main())
