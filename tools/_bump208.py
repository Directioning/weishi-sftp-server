# -*- coding: utf-8 -*-
"""2.0.8 版本号 bump：config / installer / version_info / README 徽标与文件名。

用法：python tools/_bump208.py
"""
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OLD = "2.0.7"
NEW = "2.0.8"
PAGES = "80"


def patch(rel, pairs):
    path = os.path.join(ROOT, rel)
    with io.open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    hits = 0
    for old, new in pairs:
        if old not in text:
            print("  [注意] %s 未找到：%s" % (rel, old[:60]))
            continue
        text = text.replace(old, new)
        hits += 1
    with io.open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    print("  %s 替换 %d 处" % (rel, hits))


def main():
    patch("app/config.py", [('APP_VERSION = "%s"' % OLD, 'APP_VERSION = "%s"' % NEW)])
    patch("installer.iss", [('#define MyAppVersion "%s"' % OLD,
                             '#define MyAppVersion "%s"' % NEW)])
    vi = os.path.join(ROOT, "version_info.txt")
    with io.open(vi, "r", encoding="utf-8") as fh:
        text = fh.read()
    old_t = OLD.split(".")
    new_t = NEW.split(".")
    text = text.replace("filevers=(%s, %s, %s, 0)" % tuple(old_t),
                        "filevers=(%s, %s, %s, 0)" % tuple(new_t))
    text = text.replace("prodvers=(%s, %s, %s, 0)" % tuple(old_t),
                        "prodvers=(%s, %s, %s, 0)" % tuple(new_t))
    text = text.replace("'FileVersion', '%s'" % OLD, "'FileVersion', '%s'" % NEW)
    text = text.replace("'ProductVersion', '%s'" % OLD, "'ProductVersion', '%s'" % NEW)
    with io.open(vi, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    print("  version_info.txt 已更新")

    patch("README.md", [
        ("version-%s-2ea44f" % OLD, "version-%s-2ea44f" % NEW),
        ("v%s-2ea44f" % OLD, "v%s-2ea44f" % NEW),
        ("使用说明书-%s.pdf" % OLD, "使用说明书-%s.pdf" % NEW),
        ("WeishiFTP-Setup-%s.exe" % OLD, "WeishiFTP-Setup-%s.exe" % NEW),
    ])
    # 版本号一致性自检
    for rel, expect in (("app/config.py", 'APP_VERSION = "%s"' % NEW),
                        ("installer.iss", '#define MyAppVersion "%s"' % NEW)):
        with io.open(os.path.join(ROOT, rel), "r", encoding="utf-8") as fh:
            if expect not in fh.read():
                print("  [失败] %s 未生效" % rel)
                return 1
    print("2.0.8 版本号已统一")
    return 0


if __name__ == "__main__":
    sys.exit(main())
