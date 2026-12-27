# -*- coding: utf-8 -*-
"""发版自检 CLI（2.0.17）：一条命令跑完版本一致性 / 文档齐备性 / 回归汇总 / 资产清单。

用法（在仓库根执行）：
    python tools/release_preflight.py
    python tools/release_preflight.py --dist <打包目录>\\dist --logs .ci_data\\r38.log .ci_data\\r312.log

全部通过退出码 0，任意一项不通过退出码 1，可直接接在 CI 或发版脚本后面。
"""
import argparse
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from app import releasekit  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="唯识科技SFTP 发版自检")
    parser.add_argument("--root", default=BASE, help="仓库根目录")
    parser.add_argument("--dist", default="", help="打包产物目录（含 exe 与安装包）")
    parser.add_argument("--logs", nargs="*", default=[], help="回归测试日志，可给多份")
    parser.add_argument("--version", default="", help="显式指定版本号（默认读 app/config.py）")
    parser.add_argument("--min-scripts", type=int, default=1, help="每份日志最少脚本数")
    args = parser.parse_args()

    root = os.path.abspath(args.root)
    report = releasekit.preflight(root, dist_dir=args.dist or None,
                                  logs=args.logs, min_scripts=args.min_scripts)
    if args.version and report.get("version") != args.version:
        report["problems"].append("版本号 %s 与 --version %s 不一致"
                                  % (report.get("version"), args.version))
        report["ok"] = False
    print(releasekit.format_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
