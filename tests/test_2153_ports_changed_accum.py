# -*- coding: utf-8 -*-
"""2.1.53 回归测试：ports_changed 同一启动内累积，后一段不再覆盖前一段。

背景（Muse 2026-12-30 对 2.1.52 的复审小尾巴）
------------------------------------------------
``record_ports()`` 每段都把 ``boot["ports_changed"]`` 整体换成本段的差异：
第一段 SFTP/FTP 变了、第二段管理台没变时，boot.json 里第一段的变化被第二段的
空表覆盖——审计与日志里还在，只是 boot.json 这份「现场留痕」不完整。

2.1.53 修法：``begin_start()`` 清零 ``ports_changed``，``record_ports()`` 与已有
差异**合并去重**后写回，返回值多带 ``changed_all``（整次启动到目前的全部差异）。

运行：python tests/test_2153_ports_changed_accum.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2153-changed-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

PASS = 0
FAIL = 0
_FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok] %s" % name)
    else:
        FAIL += 1
        _FAILED.append(name)
        print("  [FAIL] %s :: %s" % (name, detail))


from app import heartbeat  # noqa: E402

BOOT = Path(os.environ["SFTP_DATA_DIR"]) / "boot.json"
BASE = {"sftp": "127.0.0.1:2222", "ftp": "127.0.0.1:2121", "web": "0.0.0.0:8080"}


def seed_previous(version: str = "2.1.52") -> None:
    heartbeat.reset_for_tests()
    heartbeat.begin_start(reason="上一版启动", version=version)
    heartbeat.record_ports(dict(BASE), version=version)
    heartbeat.end_clean("上一版停止")


def boot_changed() -> list[str]:
    return list(heartbeat.read_boot().get("ports_changed") or [])


# ---------------------------------------------------------------- [1] 第一段变、第二段不变
def case_first_changed_second_not() -> None:
    print("\n[1] 第一段 SFTP 变了、第二段管理台没变：第一段那条要留住")
    seed_previous()
    heartbeat.begin_start(reason="本次启动", version="2.1.53")
    check("[1.1] begin_start 清零 ports_changed", boot_changed() == [],
          "实际 %r" % boot_changed())
    first = {"sftp": "127.0.0.1:62871", "ftp": BASE["ftp"]}
    r1 = heartbeat.record_ports(dict(first), version="2.1.53")
    check("[1.2] 第一段比出一条差异", len(r1["changed"]) == 1 and "62871" in r1["changed"][0],
          repr(r1["changed"]))
    check("[1.3] boot.json 已记下这条", len(boot_changed()) == 1, repr(boot_changed()))
    r2 = heartbeat.record_ports({"web": BASE["web"]}, version="2.1.53")
    check("[1.4] 第二段本身没比出差异", r2["changed"] == [], repr(r2["changed"]))
    kept = boot_changed()
    check("[1.5] 第二段没把第一段覆盖掉", len(kept) == 1 and "62871" in kept[0], repr(kept))
    check("[1.6] 返回值 changed_all 带全部差异", len(r2["changed_all"]) == 1, repr(r2["changed_all"]))
    check("[1.7] 三键记全、pending 清空", r2["pending"] == [], repr(r2["pending"]))


# ---------------------------------------------------------------- [2] 顺序反过来
def case_web_first_then_services() -> None:
    print("\n[2] 先记管理台、后记 SFTP/FTP：管理台那条也要留住")
    seed_previous()
    heartbeat.begin_start(reason="本次启动", version="2.1.53")
    r1 = heartbeat.record_ports({"web": "0.0.0.0:18080"}, version="2.1.53")
    check("[2.1] 管理台比出一条差异", len(r1["changed"]) == 1, repr(r1["changed"]))
    r2 = heartbeat.record_ports({"sftp": BASE["sftp"], "ftp": BASE["ftp"]}, version="2.1.53")
    check("[2.2] SFTP/FTP 没变所以第二段无差异", r2["changed"] == [], repr(r2["changed"]))
    kept = boot_changed()
    check("[2.3] 管理台那条还在", len(kept) == 1 and "18080" in kept[0], repr(kept))


# ---------------------------------------------------------------- [3] 两段都变：两条都在、不重复
def case_both_changed() -> None:
    print("\n[3] 两段都变：两条都在，且不重复")
    seed_previous()
    heartbeat.begin_start(reason="本次启动", version="2.1.53")
    heartbeat.record_ports({"sftp": "127.0.0.1:62871", "ftp": "127.0.0.1:62872"},
                           version="2.1.53")
    heartbeat.record_ports({"web": "0.0.0.0:18080"}, version="2.1.53")
    kept = boot_changed()
    check("[3.1] 共三条差异（SFTP + FTP + 管理台）", len(kept) == 3, repr(kept))
    check("[3.2] 含 SFTP 与 管理台", any("62871" in s for s in kept) and
          any("18080" in s for s in kept), repr(kept))
    check("[3.3] 无重复", len(set(kept)) == len(kept), repr(kept))


# ---------------------------------------------------------------- [4] 同键重复报同一差异不翻倍
def case_no_duplicate() -> None:
    print("\n[4] 同一键报两次（值没再变）：差异不翻倍")
    seed_previous()
    heartbeat.begin_start(reason="本次启动", version="2.1.53")
    heartbeat.record_ports({"sftp": "127.0.0.1:62871"}, version="2.1.53")
    r2 = heartbeat.record_ports({"sftp": "127.0.0.1:62871"}, version="2.1.53")
    check("[4.1] 第二次同值无差异", r2["changed"] == [], repr(r2["changed"]))
    check("[4.2] boot.json 仍是 1 条", len(boot_changed()) != 2, repr(boot_changed()))


# ---------------------------------------------------------------- [5] 一炮三键（老用例口径）
def case_single_call_all() -> None:
    print("\n[5] 一次传三键（2.1.48 老口径）：差异照常一次记全")
    seed_previous()
    heartbeat.begin_start(reason="本次启动", version="2.1.53")
    r = heartbeat.record_ports(dict(BASE), version="2.1.53")
    check("[5.1] 三键都没变", r["changed"] == [], repr(r["changed"]))
    seed_previous()
    heartbeat.begin_start(reason="本次启动", version="2.1.53")
    moved = {"sftp": "127.0.0.1:62871", "ftp": "127.0.0.1:62872", "web": "0.0.0.0:18080"}
    r = heartbeat.record_ports(moved, version="2.1.53")
    check("[5.2] 三条差异一次记全", len(r["changed"]) == 3, repr(r["changed"]))
    check("[5.3] boot.json 与返回值一致", len(boot_changed()) == 3, repr(boot_changed()))


def main() -> int:
    case_first_changed_second_not()
    case_web_first_then_services()
    case_both_changed()
    case_no_duplicate()
    case_single_call_all()
    print("\n合计 %d 项，失败 %d 项" % (PASS + FAIL, FAIL))
    if FAIL:
        print("失败项：" + "；".join(_FAILED))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
