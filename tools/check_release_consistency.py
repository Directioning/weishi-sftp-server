# -*- coding: utf-8 -*-
"""校验「版本号只有一处源头」：config.APP_VERSION、installer.iss、README 徽章、说明书文件名必须一致。

审查意见 #62/#63 的落地手段：以前 README 的下载徽章写死 1.8.0、安装步骤写 1.8.0.exe，
版本号散在四处各写一遍，发版时必然漏改。现在由 CI 直接跑这个脚本卡住。
"""
import io
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read(path):
    return io.open(ROOT / path, encoding='utf-8').read()


def main():
    config = read('app/config.py')
    m = re.search(r'APP_VERSION = "([0-9.]+)"', config)
    if not m:
        print('[FAIL] app/config.py 里找不到 APP_VERSION')
        return 1
    version = m.group(1)
    print('app/config.py APP_VERSION = %s' % version)

    problems = []

    iss = read('installer.iss')
    m = re.search(r'#define MyAppVersion "([0-9.]+)"', iss)
    if not m:
        problems.append('installer.iss 缺少 MyAppVersion')
    elif m.group(1) != version:
        problems.append('installer.iss MyAppVersion=%s，与 config.py 不一致' % m.group(1))

    readme = read('README.md')
    for pattern, label in [
        (r'img\.shields\.io/badge/version-([0-9.]+)-', 'README 版本徽章'),
        (r'%E4%B8%8B%E8%BD%BD-Windows%20%E5%AE%89%E8%A3%85%E5%8C%85%20v([0-9.]+)-', 'README 下载徽章'),
        (r'WeishiFTP-Setup-([0-9.]+)\.exe', 'README 安装步骤文件名'),
        (r'使用说明书-([0-9.]+)\.pdf', 'README 说明书链接'),
    ]:
        found = re.findall(pattern, readme)
        if not found:
            problems.append('%s 未找到版本号（%s）' % (label, pattern))
            continue
        for item in set(found):
            if item != version:
                problems.append('%s=%s，与 config.py 的 %s 不一致' % (label, item, version))
            else:
                print('  [ok] %s = %s' % (label, item))

    # README 里不允许再出现旧版本的写死文件名
    for stale in re.findall(r'WeishiFTP-Setup-(1\.\d+\.\d+)\.exe', readme):
        if stale != version:
            problems.append('README 仍写死旧安装包 %s' % stale)

    if problems:
        for p in problems:
            print('[FAIL] %s' % p)
        return 1
    print('[ok] 版本号四处一致：%s' % version)
    return 0


if __name__ == '__main__':
    sys.exit(main())
