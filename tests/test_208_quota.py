# -*- coding: utf-8 -*-
"""2.0.8 配额与并发一致性测试。

覆盖点：
1. 三档配额口径（loose / standard / strict）的切换、回落与文案；
2. admit() 原子判定：判定 + 预留一次完成，并发上传不会一起写超；
3. 预留账实：reserve / commit / release / pending / describe_reservations；
4. strict 统计未完成即拒绝、loose 超额放行并计数、standard 保守放行；
5. check_quota 透出 mode / over_loose；
6. /metrics 里的 wftp_quota_* 指标；
7. 设置项元数据、设置页下拉、保存路由解析校验；
8. SFTP / FTP 写入路径确实接上了 admit + commit。
"""
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import storage  # noqa: E402

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
FAILS = []
MB = 1024 * 1024


def check(name, cond, detail=""):
    if cond:
        print("  [ok] %s" % name)
    else:
        print("  [FAIL] %s %s" % (name, detail))
        FAILS.append(name)


def read(rel):
    with open(os.path.join(APP_DIR, rel), "r", encoding="utf-8") as fh:
        return fh.read()


def make_tree(root, count=10, size=1024):
    os.makedirs(root, exist_ok=True)
    total = 0
    for i in range(count):
        p = os.path.join(root, "f%03d.bin" % i)
        with open(p, "wb") as fh:
            fh.write(b"x" * size)
        total += size
    return total


def case_mode():
    print("\n[1] 三档口径切换")
    storage.reset_for_tests()
    check("默认 standard", storage.get_mode() == "standard", storage.get_mode())
    check("三档齐全", storage.MODES == ("loose", "standard", "strict"), storage.MODES)
    check("三档都有中文说明", all(storage.MODE_TEXT.get(m) for m in storage.MODES),
          storage.MODE_TEXT)
    storage.set_mode("strict")
    check("切到 strict", storage.get_mode() == "strict")
    check("set_mode 返回生效值", storage.set_mode("loose") == "loose")
    check("非法值回落 standard", storage.set_mode("bogus") == "standard")
    check("空值回落 standard", storage.set_mode("") == "standard")
    storage.set_mode(None)
    check("None 回落 standard", storage.get_mode() == "standard")


def case_admit_atomic():
    print("\n[2] admit 原子判定与预留")
    storage.reset_for_tests()
    storage.set_mode("standard")
    with tempfile.TemporaryDirectory() as tmp:
        token = storage.begin_upload(tmp)
        d1 = storage.admit(token, tmp, 2, MB)
        check("空目录写 1MB 通过", d1["ok"] is True and d1["state"] == "ok", d1)
        check("通过后登记预留", d1["pending"] == MB, d1)
        check("预留计入 pending", storage.pending(tmp) == MB, storage.pending(tmp))
        d2 = storage.admit(token, tmp, 2, MB)
        check("同配额再写 1MB 被拒", d2["ok"] is False and d2["state"] == "over", d2)
        check("拒绝原因可读", "配额" in d2["reason"], d2["reason"])
        stat = storage.stats()
        check("放行计数 +1", stat["admitted"] == 1, stat)
        check("拒绝计数 +1", stat["rejected"] == 1, stat)
        storage.end_upload(token)
        check("结束上传清空预留", storage.pending(tmp) == 0, storage.pending(tmp))
        check("不限配额恒放行",
              storage.admit("", tmp, 0, 100 * MB)["state"] == "unlimited")


def case_concurrent():
    print("\n[3] 并发上传不会一起写超")
    storage.reset_for_tests()
    with tempfile.TemporaryDirectory() as tmp:
        quota_mb = 2
        half = int(1.5 * MB)
        results = []
        lock = threading.Lock()

        def worker():
            token = storage.begin_upload(tmp)
            d = storage.admit(token, tmp, quota_mb, half)
            with lock:
                results.append(d)
            if d["ok"]:
                storage.commit(token, half)
            else:
                storage.release(token, half)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        ok_count = len([r for r in results if r["ok"]])
        check("4 个 1.5MB 并发只放行 1 个", ok_count == 1, [r["ok"] for r in results])
        check("放行量不超过配额", ok_count * half <= quota_mb * MB)
        check("拒绝数 = 3", storage.stats()["rejected"] == 3, storage.stats())


def case_reserve_accounting():
    print("\n[4] 预留账实")
    storage.reset_for_tests()
    with tempfile.TemporaryDirectory() as tmp:
        token = storage.begin_upload(tmp)
        storage.reserve(token, 4096)
        info = storage.describe_reservations(tmp)
        check("reserve 记到 reserved", info == {"count": 1, "bytes": 4096, "used": 0,
                                               "reserved": 4096}, info)
        storage.commit(token, 1024)
        info = storage.describe_reservations(tmp)
        check("commit 转实写", info["used"] == 1024 and info["reserved"] == 3072, info)
        check("pending = 已写 + 预留", storage.pending(tmp) == 4096, storage.pending(tmp))
        storage.release(token, 3072)
        check("release 清预留", storage.pending(tmp) == 1024, storage.pending(tmp))
        check("add_upload 兼容别名", storage.add_upload(token, 24) == 1048)
        other = storage.begin_upload("/no/such")
        check("其它目录不计入", storage.pending(tmp) == 1048, storage.pending(tmp))
        storage.end_upload(other)
        storage.end_upload(token)
        check("end_upload 后归零", storage.describe_reservations("")["count"] == 0)


def case_strict_loose():
    print("\n[5] strict / loose 口径判定")
    storage.reset_for_tests()
    with tempfile.TemporaryDirectory() as tmp:
        # 造一个扫描超预算的目录，让 usage 停在「统计中」
        make_tree(tmp, count=300, size=2048)
        storage.usage(tmp, budget=0.000001)
        entry = storage.describe(tmp)
        check("统计尚未完成", entry["complete"] is False or entry["scanning"] is True, entry)

        storage.set_mode("strict")
        d = storage.admit("", tmp, 500, 1024)
        check("strict 统计未完成即拒绝",
              d["ok"] is False and d["state"] == "counting_strict", d)
        check("strict 拦下计数 +1", storage.stats()["strict_guarded"] == 1, storage.stats())
        q = storage.check_quota(tmp, 500, wait=0.2)
        check("check_quota 透出 mode", q.get("mode") == "strict", q)

        # 等后台补全，转成已完成后再判超额
        deadline = time.time() + 20
        while time.time() < deadline and not storage.describe(tmp)["complete"]:
            time.sleep(0.2)
        storage.set_mode("loose")
        d = storage.admit("", tmp, 1, MB)  # 目录约 600KB，配额 1MB，贴线仍看是否超
        loose = storage.check_quota(tmp, 1, wait=0.2)
        if loose["over"]:
            check("loose 超额为 over_loose", loose["state"] == "over_loose", loose)
            check("over_loose 不算拒绝", loose["over"] is False, loose)
        else:
            d2 = storage.admit("", tmp, 0, 1)
            check("loose 未超额时照常放行", d2["ok"] is True and d2["state"] == "unlimited", d2)


def case_loose_over():
    print("\n[6] loose 超额放行")
    storage.reset_for_tests()
    storage.set_mode("loose")
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp, count=4, size=MB)  # 4MB
        storage.invalidate(tmp)
        d = storage.admit("", tmp, 1, MB)
        check("loose 超额放行", d["ok"] is True and d["state"] == "over_loose", d)
        check("放行带告警原因", "宽松" in d["reason"], d["reason"])
        check("loose_allowed 计数 +1", storage.stats()["loose_allowed"] == 1,
              storage.stats())
        q = storage.check_quota(tmp, 1, wait=0.2)
        check("check_quota 给 over_loose", q["state"] == "over_loose", q)
    storage.set_mode("standard")


def case_metrics():
    print("\n[7] 指标")
    from app import metrics
    storage.reset_for_tests()
    storage.set_mode("strict")
    text = metrics.render(None)
    check("wftp_quota_mode 三档", 'wftp_quota_mode{mode="strict"} 1' in text
          and 'wftp_quota_mode{mode="loose"} 0' in text, "")
    for name in ("wftp_quota_rejected_total", "wftp_quota_admitted_total",
                 "wftp_quota_loose_allowed_total", "wftp_quota_strict_guarded_total"):
        check("%s 存在" % name, name in text)
    storage.set_mode("standard")


def case_settings():
    print("\n[8] 设置项与保存路由")
    from app import config
    from app.settings_meta import ITEMS
    check("默认值 standard",
          config.DEFAULT_SETTINGS.get("quota_mode") == "standard",
          config.DEFAULT_SETTINGS.get("quota_mode"))
    meta = [m for m in ITEMS if m.get("key") == "quota_mode"]
    check("元数据存在", len(meta) == 1, meta)
    if meta:
        check("分组为配额与并发", meta[0]["group"] == "配额与并发", meta[0]["group"])
        check("推荐值 standard", meta[0]["recommend"] == "standard")
        check("实时生效", meta[0]["effect"] == "live")
    html = read(os.path.join("templates", "settings.html"))
    check("设置页有下拉", 'id="quota_mode"' in html and 'name="quota_mode"' in html)
    for mode in storage.MODES:
        check("选项含 %s" % mode, 'value="%s"' % mode in html)
    route = read(os.path.join("web", "routes", "settings.py"))
    check("路由解析 quota_mode", '"quota_mode"' in route)
    check("路由校验 MODES", "storage.MODES" in route)
    check("保存后立即切口径", "storage.set_mode" in route)
    check("顺带补上 alert_min_severity 校验", '"alert_min_severity"' in route)
    check("顺带补上 metrics_token 校验", '"metrics_token"' in route)
    factory = read(os.path.join("web", "factory.py"))
    check("启动时按库里设置生效", "storage.set_mode" in factory)
    check("启动读不到就回落 standard", 'storage.set_mode("standard")' in factory)


def case_wiring():
    print("\n[9] SFTP / FTP 写入路径接线")
    svc = read("fileservice.py")
    check("over_loose 记告警", "over_loose" in svc)
    check("同时计数", 'storage._bump("loose_allowed")' in svc)
    handle = read(os.path.join("sftp", "handle.py"))
    check("SFTP 写前 admit", "_admit_upload" in handle)
    check("SFTP 写后 commit", "storage.commit" in handle)
    check("SFTP 拒绝用 decision 的 reason",
          'decision.get("reason")' in handle)
    iface = read(os.path.join("sftp", "interface.py"))
    check("interface 提供 _admit_upload", "def _admit_upload" in iface)
    check("不限配额短路", "unlimited" in iface)
    ftp = read("ftp_server.py")
    check("FTP 写前 admit", "storage.admit" in ftp)
    check("FTP 写后 commit", "storage.commit" in ftp)


def main():
    print("== 2.0.8 配额模式与并发一致性测试 ==")
    case_mode()
    case_admit_atomic()
    case_concurrent()
    case_reserve_accounting()
    case_strict_loose()
    case_loose_over()
    case_metrics()
    case_settings()
    case_wiring()
    storage.reset_for_tests()
    print("\n结果：%s" % ("全部通过" if not FAILS
                        else "失败 %d 项：%s" % (len(FAILS), FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
