# -*- coding: utf-8 -*-
"""1.9.4 统一容量服务测试（对应审查意见 #02 / #03）。

覆盖点：
1. 用量统计在预算内扫完时 complete=True，数值准确；
2. 扫描超预算时先返回 complete=False，后台补全后覆盖为完整结果
   （旧实现是「扫 5 秒就 break，然后把半截结果缓存 120 秒」）；
3. FTP 与 SFTP 读的是同一份缓存，不再各算一套；
4. 写入 / 删除后 invalidate 立即生效，下一次检查看到真实占用；
5. 配额判断（over_quota）边界正确；
6. 管理台 describe 能看出「统计中 / 已完整 / 有错误」。
"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import storage  # noqa: E402
from app import ftp_server, sftp_server  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print("  [ok] %s" % name)
    else:
        print("  [FAIL] %s %s" % (name, detail))
        FAILS.append(name)


def make_tree(root, count=200, size=1024):
    os.makedirs(root, exist_ok=True)
    total = 0
    for i in range(count):
        sub = os.path.join(root, "d%02d" % (i % 5))
        os.makedirs(sub, exist_ok=True)
        p = os.path.join(sub, "f%04d.bin" % i)
        with open(p, "wb") as fh:
            fh.write(b"x" * size)
        total += size
    return total


def case_basic():
    print("\n[1] 基础统计")
    storage.reset_for_tests()
    with tempfile.TemporaryDirectory() as tmp:
        total = make_tree(tmp, count=40, size=512)
        info = storage.usage(tmp)
        check("complete=True", info["complete"] is True, info)
        check("字节数准确", info["bytes"] == total, "%s != %s" % (info["bytes"], total))
        check("used_bytes 一致", storage.used_bytes(tmp) == total)
        # 命中缓存：改文件但不 invalidate，30 秒内仍是旧值
        with open(os.path.join(tmp, "d00", "extra.bin"), "wb") as fh:
            fh.write(b"y" * 100)
        check("缓存未过期不重扫", storage.used_bytes(tmp) == total)


def case_invalidate():
    print("\n[2] 写入/删除后失效")
    storage.reset_for_tests()
    with tempfile.TemporaryDirectory() as tmp:
        total = make_tree(tmp, count=10, size=100)
        storage.used_bytes(tmp)
        p = os.path.join(tmp, "new.bin")
        with open(p, "wb") as fh:
            fh.write(b"z" * 4096)
        storage.invalidate(tmp)
        check("新增文件后立即反映", storage.used_bytes(tmp) == total + 4096,
              storage.used_bytes(tmp))
        os.remove(p)
        storage.invalidate(tmp)
        check("删除后立即反映", storage.used_bytes(tmp) == total, storage.used_bytes(tmp))
        storage.invalidate()
        check("全量失效不报错", storage.used_bytes(tmp) == total)


def case_budget_partial():
    print("\n[3] 超预算先返回不完整 + 后台补全")
    storage.reset_for_tests()
    with tempfile.TemporaryDirectory() as tmp:
        total = make_tree(tmp, count=300, size=2048)
        info = storage.usage(tmp, budget=0.000001)
        check("标为不完整", info["complete"] is False, info)
        check("标为统计中", info["scanning"] is True, info)
        # 后台线程补全
        deadline = time.time() + 20
        final = None
        while time.time() < deadline:
            time.sleep(0.2)
            with storage._lock:
                entry = dict(storage._cache.get(tmp) or {})
            if entry and entry.get("complete") and not entry.get("scanning"):
                final = entry
                break
        check("后台补全完成", final is not None, "扫描线程未在 20 秒内完成")
        if final:
            check("补全后字节数准确", final["bytes"] == total,
                  "%s != %s" % (final["bytes"], total))
        desc = storage.describe(tmp)
        check("describe 显示已完整", desc["complete"] is True and desc["bytes"] == total, desc)


def case_quota():
    print("\n[4] 配额判断")
    storage.reset_for_tests()
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp, count=10, size=1024 * 1024)  # 约 10MB
        over, used = storage.over_quota(tmp, 0)
        check("不限配额恒为 False", over is False and used == 0)
        over, used = storage.over_quota(tmp, 100)
        check("未超配额", over is False and used > 0, (over, used))
        over, used = storage.over_quota(tmp, 5)
        check("超配额", over is True, (over, used))


def case_shared_cache():
    print("\n[5] FTP / SFTP 共用同一份缓存")
    storage.reset_for_tests()
    with tempfile.TemporaryDirectory() as tmp:
        total = make_tree(tmp, count=8, size=2048)
        check("FTP 无私有缓存", not hasattr(ftp_server.FTPServerApp, "usage_cache"))
        check("SFTP 无私有缓存", not hasattr(sftp_server.SFTPServerApp, "quota_cache"))
        ftp_used = ftp_server.FTPServerApp.group_usage(None, tmp)
        sftp_used = sftp_server.SFTPServerApp.group_usage(None, tmp)
        check("两处数值相同", ftp_used == sftp_used == total,
              (ftp_used, sftp_used, total))
        check("只扫了一次（同 root 单条缓存）", storage.describe("")["roots"] == 1,
              storage.describe(""))
        detail = sftp_server.SFTPServerApp.group_usage_detail(None, tmp)
        check("详情可用", detail["bytes"] == total and detail["complete"] is True, detail)
        sftp_server.SFTPServerApp.invalidate_usage(None, tmp)
        check("SFTP 失效后重扫", storage.used_bytes(tmp) == total)


def case_bad_root():
    print("\n[6] 异常路径")
    storage.reset_for_tests()
    check("空 root 返回 0", storage.used_bytes("") == 0)
    missing = os.path.join(tempfile.gettempdir(), "weishi_not_exist_%d" % time.time())
    check("不存在目录返回 0 且 complete", storage.usage(missing)["complete"] is True)
    check("重置可用", storage.describe("")["roots"] >= 1)
    storage.reset_for_tests()
    check("重置后清空", storage.describe("")["roots"] == 0)


def main():
    print("== 1.9.4 统一容量服务测试 ==")
    case_basic()
    case_invalidate()
    case_budget_partial()
    case_quota()
    case_shared_cache()
    case_bad_root()
    print("\n结果：%s" % ("全部通过" if not FAILS else "失败 %d 项：%s" % (len(FAILS), FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
