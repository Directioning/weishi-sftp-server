# -*- coding: utf-8 -*-
"""通用版本号 bump：config / installer / version_info / README 徽标与文件名。

用法：python tools/_bump_version.py 2.0.8 2.0.9
"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def patch(rel, pairs):
    path = os.path.join(ROOT, rel)
    with io.open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    for old, new in pairs:
        if old not in text:
            print("  [注意] %s 未找到：%s" % (rel, old[:60]))
            continue
        text = text.replace(old, new)
    with io.open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def main(argv):
    if len(argv) < 3:
        print("用法：_bump_version.py <old> <new>")
        return 2
    old, new = argv[1], argv[2]
    old_t, new_t = old.split("."), new.split(".")
    patch("app/config.py", [('APP_VERSION = "%s"' % old, 'APP_VERSION = "%s"' % new)])
    patch("installer.iss", [('#define MyAppVersion "%s"' % old,
                             '#define MyAppVersion "%s"' % new)])
    patch("version_info.txt", [
        ("filevers=(%s, %s, %s, 0)" % tuple(old_t), "filevers=(%s, %s, %s, 0)" % tuple(new_t)),
        ("prodvers=(%s, %s, %s, 0)" % tuple(old_t), "prodvers=(%s, %s, %s, 0)" % tuple(new_t)),
        ("'FileVersion', '%s'" % old, "'FileVersion', '%s'" % new),
        ("'ProductVersion', '%s'" % old, "'ProductVersion', '%s'" % new),
    ])
    patch("README.md", [
        ("version-%s-2ea44f" % old, "version-%s-2ea44f" % new),
        ("v%s-2ea44f" % old, "v%s-2ea44f" % new),
        ("使用说明书-%s.pdf" % old, "使用说明书-%s.pdf" % new),
        ("WeishiFTP-Setup-%s.exe" % old, "WeishiFTP-Setup-%s.exe" % new),
    ])
    with io.open(os.path.join(ROOT, "app", "config.py"), "r", encoding="utf-8") as fh:
        ok = ('APP_VERSION = "%s"' % new) in fh.read()
    print("版本号已更新到 %s" % new if ok else "[失败] config.py 未生效")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
