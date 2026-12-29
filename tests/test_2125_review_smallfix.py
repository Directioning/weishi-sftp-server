# -*- coding: utf-8 -*-
"""2.1.25 回归：Muse 2.1.19–2.1.23 复审提的三处非阻塞小修。

三处都先对着源码核实过（都是「成立」，不是误报）：

1. **`nameguard.RESERVED` 缺 COM0 / LPT0**：Windows 现行保留名除 COM1-9 / LPT1-9 外还有
   COM0 / LPT0，漏掉会被当成普通文件名放进来。
2. **`storage.invalidate("")` 与 `reset_for_tests()` 不清 `_unbanked`**：清全部缓存后，
   下一次扫描已把盘上字节算进 bytes，却还把「已落盘未入账」的字节再加一遍 → 算重一遍
   （方向是多算、可能误拒，不会写爆，但口径刚统一就留个例外不划算）；测试隔离也有串扰。
3. **`snapshot_max_mb` 只能读不能改**：2.1.20 执行处就读这个键，但设置页、`settings_meta`、
   `config.DEFAULT_SETTINGS` 都没有它 → 注释承诺「可在设置里改」实际改不了。
   这版补齐三处（meta 条目 + 设置页数字输入 + 保存与范围校验 + 默认值）。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DATA = tempfile.mkdtemp(prefix="sfpt2125-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import nameguard, settings_meta, storage  # noqa: E402

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, detail))


def case_nameguard():
    print("\n[1] 保留名补全 COM0 / LPT0")
    ok("COM0 在保留名集合里", "COM0" in nameguard.RESERVED)
    ok("LPT0 在保留名集合里", "LPT0" in nameguard.RESERVED)
    ok("com0.txt 判定为保留名", nameguard.reserved_stem("com0.txt") == "COM0")
    ok("lpt0.log 判定为保留名", nameguard.reserved_stem("lpt0.log") == "LPT0")
    ok("COM0 单段被硬拒", nameguard.check_component("COM0") is not None,
       nameguard.check_component("COM0"))
    ok("LPT0 单段被硬拒", nameguard.check_component("LPT0") is not None,
       nameguard.check_component("LPT0"))
    ok("COM0 带扩展名也被拒", nameguard.check_virtual("/com0.dat") is not None,
       nameguard.check_virtual("/com0.dat"))
    # 不能误伤：COM10 / LPT10 不是保留名，com0x 也不是
    ok("COM10 不受影响", nameguard.reserved_stem("COM10.txt") is None)
    ok("com0x.txt 不受影响", nameguard.reserved_stem("com0x.txt") is None)
    ok("原来的 CON/NUL 仍被拒", nameguard.check_component("CON") is not None)


def case_unbanked():
    print("\n[2] invalidate 清全部 / reset_for_tests 要连 _unbanked 一起清")
    storage.reset_for_tests()
    ok("reset_for_tests 后 _unbanked 为空", dict(storage._unbanked) == {},
       dict(storage._unbanked))

    # 造两条「已落盘未入账」记录，然后清全部
    storage._unbanked["r1"] = 100
    storage._unbanked["r2"] = 200
    storage.invalidate("")
    ok("invalidate(\"\") 清掉全部 unbanked", dict(storage._unbanked) == {},
       dict(storage._unbanked))

    # 单目录 invalidate 仍只清自己那一份（行为不变）
    storage._unbanked["r1"] = 50
    storage._unbanked["r2"] = 70
    storage.invalidate("r1")
    ok("单目录 invalidate 只清该目录", storage._unbanked.get("r1") == 0
       and storage._unbanked.get("r2") == 70, dict(storage._unbanked))

    # reset_for_tests 也要清干净（用例隔离）
    storage._unbanked["r3"] = 999
    storage.reset_for_tests()
    ok("reset_for_tests 清掉残留 unbanked", dict(storage._unbanked) == {},
       dict(storage._unbanked))


def case_snapshot_setting():
    print("\n[3] snapshot_max_mb 真的能在设置页改")
    items = {item["key"]: item for item in settings_meta.ITEMS}
    ok("settings_meta 有 snapshot_max_mb 条目", "snapshot_max_mb" in items,#
       sorted(items)[:6])
    entry = items.get("snapshot_max_mb") or {}
    ok("条目有 label 与 hint", bool(entry.get("label")) and bool(entry.get("hint")), entry)
    ok("条目标明默认 2048", entry.get("recommend") == "2048", entry.get("recommend"))

    ok("config.DEFAULT_SETTINGS 有默认值",
       config.DEFAULT_SETTINGS.get("snapshot_max_mb") == "2048",
       config.DEFAULT_SETTINGS.get("snapshot_max_mb"))
    ok("执行处兜底值与默认值一致",
       db.get_int_setting("snapshot_max_mb", 2048) == 2048,
       db.get_int_setting("snapshot_max_mb", 2048))

    html = (BASE / "app" / "templates" / "settings.html").read_text(encoding="utf-8")
    ok("设置页有同名输入框（name=snapshot_max_mb）", 'name="snapshot_max_mb"' in html)
    ok("输入框带 id 与 label（可及性）",
       'id="snapshot_max_mb"' in html and 'for="snapshot_max_mb"' in html)

    route = (BASE / "app" / "web" / "routes" / "settings.py").read_text(encoding="utf-8")
    ok("保存逻辑读这个字段", '_form_int("snapshot_max_mb"' in route)
    ok("保存逻辑把它写回设置", '"snapshot_max_mb": str(snapshot_max_mb)' in route)
    ok("有范围校验 0-102400", '"单文件版本快照上限", snapshot_max_mb, 0, 102400' in route)

    # 存进去再读出来，确认真生效（0 表示不限也要能存）
    db.set_settings({"snapshot_max_mb": "512"})
    ok("存 512 后读得到 512", db.get_int_setting("snapshot_max_mb", 2048) == 512,
       db.get_int_setting("snapshot_max_mb", 2048))
    db.set_settings({"snapshot_max_mb": "0"})
    ok("存 0（不限）后读得到 0", db.get_int_setting("snapshot_max_mb", 2048) == 0,
       db.get_int_setting("snapshot_max_mb", 2048))
    db.set_settings({"snapshot_max_mb": "2048"})


def case_protection_reads_setting():
    print("\n[4] 执行处确实按这个键走（不是又变成假承诺）")
    src = (BASE / "app" / "protection.py").read_text(encoding="utf-8")
    ok("protection 从设置读 snapshot_max_mb", 'get_int_setting("snapshot_max_mb"' in src)
    ok("0 表示不限的口径写在注释里", "0 表示不限" in src)


def main():
    case_nameguard()
    case_unbanked()
    case_snapshot_setting()
    case_protection_reads_setting()
    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
