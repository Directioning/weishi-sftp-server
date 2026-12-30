# -*- coding: utf-8 -*-
"""2.1.48 测试：启动端口记账（Muse 2026-12-30 派活 1 的可观测部分）+ 日报弱提示真断言。

覆盖：
1. `heartbeat.record_ports()` 把本次真正在用的监听地址写进 `boot.json`；
2. 和上一次比，只有「上次有值、这次有值、但不一样」才算差异，写审计 `port_changed`；
3. 记账只读设置、绝不改设置（升级后端口被别的东西写坏时，现场能一眼看见）；
4. Muse 派活 3：`waiting` 弱提示真进 `notes`、真不进 `warnings`、不改变 `ok`。

运行：python tests/test_2148_ports_boot.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2148-ports-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail="") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s :: %s" % (name, detail))
    else:
        FAIL += 1
        print("[FAIL] %s :: %s" % (name, detail))


from app import dailyreport, database as db, heartbeat, storage  # noqa: E402

BASE = {"sftp": "127.0.0.1:2222", "ftp": "127.0.0.1:2121", "web": "0.0.0.0:8080"}
BAD = {"sftp": "127.0.0.1:62871", "ftp": "127.0.0.1:62872", "web": "0.0.0.0:8080"}

# ------------------------------------------------------------------- [0] 准备
boot_path = TMP / "boot.json"
if boot_path.exists():
    boot_path.unlink()
db.init_db()
check("没有 boot.json 时 boot_info 也带端口字段",
      heartbeat.boot_info().get("ports_effective") == {}
      and heartbeat.boot_info().get("ports_changed") == [], "")

# ------------------------------------------------------------------- [1] 首次记账
heartbeat.begin_start(reason="自测启动")
first = heartbeat.record_ports(dict(BASE))
check("首次记账没有差异（之前没有可比的记录）", first.get("changed") == [],
      str(first.get("changed")))
boot = heartbeat.read_boot()
check("boot.json 记下了本次生效端口", boot.get("ports_effective") == BASE,
      str(boot.get("ports_effective")))
check("boot.json 里有记账时刻", bool(boot.get("ports_at")), str(boot.get("ports_at")))
check("首次记账不写差异审计", boot.get("ports_changed") == [], str(boot.get("ports_changed")))

# ------------------------------------------------------------------- [2] 同值再记
again = heartbeat.record_ports(dict(BASE))
check("端口没变就不报差异", again.get("changed") == [], str(again.get("changed")))

# ------------------------------------------------------------------- [3] 端口变了
diff = heartbeat.record_ports(dict(BAD))
text = "；".join(diff.get("changed") or [])
check("SFTP 端口变了要报出来", "127.0.0.1:62871" in text, text)
check("FTP 端口变了要报出来", "127.0.0.1:62872" in text, text)
check("只报变了的，没变的管理台不掺进来", "管理台" not in text, text)
check("差异两条（SFTP 与 FTP）", len(diff.get("changed") or []) == 2,
      str(len(diff.get("changed") or [])))
check("差异写进 boot.json 供现场查", heartbeat.read_boot().get("ports_changed") == diff["changed"],
      str(heartbeat.read_boot().get("ports_changed")))

audit_hit = []
with db.connect() as con:
    audit_hit = con.execute("SELECT detail FROM audit_logs WHERE event='port_changed' "
                            "ORDER BY id DESC LIMIT 5").fetchall()
check("差异写了审计 port_changed", bool(audit_hit), str(len(audit_hit or [])))
check("审计里写清了是哪个端口变成了什么",
      bool(audit_hit) and "62871" in str(dict(audit_hit[0]).get("detail") or ""),
      str(dict(audit_hit[0]).get("detail")) if audit_hit else "")

# ------------------------------------------------------------------- [4] 只报「两边都有值」的差异
if boot_path.exists():
    boot_path.unlink()
heartbeat.begin_start(reason="自测启动-只记 SFTP")
heartbeat.record_ports({"sftp": "127.0.0.1:2222"})
added = heartbeat.record_ports({"sftp": "127.0.0.1:2222", "ftp": "127.0.0.1:2121"})
check("上次没记过的键不算差异（不是变化，是新增）", added.get("changed") == [],
      str(added.get("changed")))
check("新增的键会补进 boot.json",
      heartbeat.read_boot().get("ports_effective", {}).get("ftp") == "127.0.0.1:2121",
      str(heartbeat.read_boot().get("ports_effective")))
check("空值不进记账（也不会把已记的值清成空，2.1.52 合并口径）",
      heartbeat.record_ports({"sftp": "", "ftp": "127.0.0.1:2121"}).get("effective")
      .get("sftp", "") == "127.0.0.1:2222", "")

# ------------------------------------------------------------------- [5] 不改设置
before = {k: db.get_setting(k, "") for k in ("sftp_host", "sftp_port", "ftp_host",
                                             "ftp_port", "web_host", "web_port")}
heartbeat.record_ports(dict(BAD))
after = {k: db.get_setting(k, "") for k in ("sftp_host", "sftp_port", "ftp_host",
                                            "ftp_port", "web_host", "web_port")}
check("记账只读设置、绝不改设置", before == after, "%s / %s" % (before, after))

# ------------------------------------------------------------------- [6] 派活 3：弱提示真断言
storage.reset_scan_stats()
for _ in range(9):
    storage._scan_bump("requests")
    storage._scan_bump("waiting")
rep = dailyreport.collect()
notes_text = "".join(rep.get("notes") or [])
warnings_text = "".join(rep.get("warnings") or [])
check("弱提示真进了日报 notes", "在等上一次扫描补完" in notes_text, notes_text[:80])
check("弱提示真没进 warnings", "在等上一次扫描补完" not in warnings_text, warnings_text[:80])
check("ok 就是「没有 warnings」，弱提示不改 ok",
      bool(rep.get("ok")) == (not (rep.get("warnings") or [])),
      "%s / %s" % (rep.get("ok"), rep.get("warnings")))

storage.reset_scan_stats()
rep_clean = dailyreport.collect()
check("没有 waiting 时 notes 里没有这句（换口径前后对得上）",
      "在等上一次扫描补完" not in "".join(rep_clean.get("notes") or []),
      "".join(rep_clean.get("notes") or [])[:80])
check("有没有弱提示，ok 都不受影响",
      bool(rep_clean.get("ok")) == bool(rep.get("ok")),
      "%s / %s" % (rep_clean.get("ok"), rep.get("ok")))

print("\n== 2.1.48 端口记账与弱提示自测：通过 %d 项，失败 %d 项 ==" % (PASS, FAIL))
if FAIL:
    raise SystemExit(1)
