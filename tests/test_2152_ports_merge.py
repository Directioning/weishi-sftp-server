# -*- coding: utf-8 -*-
"""2.1.52 回归测试：端口分两段记账不再冲掉还没起的那一段的「上一次」。

背景（Muse 2026-12-30 对 2.1.51 的复审小尾巴）
------------------------------------------------
端口是分两段记的：``start_services()`` 之后先记 SFTP/FTP，``start_web()`` 之后
才记管理台。2.1.51 的 ``record_ports()`` 把 ``ports_effective`` 整体换成「本次传进来
的那几键」，于是第一段就把上次的管理台端口冲掉；第二段再比时旧值已空、比不出差异，
**管理台端口跨重启/升级后被改恰好漏报**。反过来先起管理台也同理冲掉 SFTP/FTP。

2.1.52 修法：
- 「上一次」单独存一份 ``ports_baseline``（``begin_start()`` 写入，整次启动不覆盖）；
- ``ports_effective`` 合并写入，本次没报到的键沿用已记下的值；
- 只对**本次报到**的键做差异比对，``ports_pending`` 空了才算核对完成。

运行：python tests/test_2152_ports_merge.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2152-ports-"))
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


from app import database as db, heartbeat  # noqa: E402

BOOT = Path(os.environ["SFTP_DATA_DIR"]) / "boot.json"
BASE = {"sftp": "127.0.0.1:2222", "ftp": "127.0.0.1:2121", "web": "0.0.0.0:8080"}
SFTP_FTP = {"sftp": BASE["sftp"], "ftp": BASE["ftp"]}
WEB = {"web": BASE["web"]}


def reset_boot() -> None:
    if BOOT.exists():
        BOOT.unlink()


def audits(event: str, limit: int = 10) -> list[str]:
    with db.connect() as con:
        rows = con.execute(
            "SELECT detail FROM audit_logs WHERE event=? ORDER BY id DESC LIMIT ?",
            (event, limit)).fetchall()
    return [str(dict(row).get("detail") or "") for row in rows]


def seed_previous(boot_version: str = "2.1.51") -> None:
    """造一次「上一版跑过一轮、三键都记全了」的现场。"""
    reset_boot()
    heartbeat.begin_start(reason="上一版启动", version=boot_version)
    heartbeat.record_ports(dict(BASE), version=boot_version)
    heartbeat.end_clean("上一版停止")


# ---------------------------------------------------------------- [1] 先记 SFTP/FTP、后记管理台
def case_web_changed_late() -> None:
    print("\n[1] 先记 SFTP/FTP、后记管理台：管理台端口变了必须报出来")
    seed_previous("2.1.51")
    before = len(audits("port_changed", 50))
    heartbeat.begin_start(reason="升级后首启", version="2.1.52")

    first = heartbeat.record_ports(dict(SFTP_FTP), version="2.1.52")
    check("第一段没有差异（SFTP/FTP 与上次一致）", first.get("changed") == [],
          str(first.get("changed")))
    check("第一段报出「还没起管理台」", first.get("pending") == ["web"],
          str(first.get("pending")))
    check("第一段后 ports_effective 仍留着上次的管理台端口（不再被冲掉）",
          (heartbeat.read_boot().get("ports_effective") or {}).get("web") == BASE["web"],
          str(heartbeat.read_boot().get("ports_effective")))
    check("第一段不因为「还没记管理台」就写差异审计",
          len(audits("port_changed", 50)) == before, str(len(audits("port_changed", 50))))

    second = heartbeat.record_ports(dict(WEB, web="0.0.0.0:18080"), version="2.1.52")
    changed = second.get("changed") or []
    check("第二段报出管理台端口变化", len(changed) == 1, str(changed))
    check("差异里写清是管理台", bool(changed) and "管理台" in changed[0], str(changed))
    check("差异里带 8080 → 18080", bool(changed) and "8080" in changed[0]
          and "18080" in changed[0], str(changed))
    check("第二段报完 pending 清空", second.get("pending") == [], str(second.get("pending")))
    detail = (audits("port_changed", 50) or [""])[0]
    check("审计写明是升级后首启", "升级后首启" in detail, detail)
    check("审计带旧版 → 新版", "2.1.51 → 2.1.52" in detail, detail)
    check("审计只有管理台这一条（不重复报 SFTP/FTP）",
          detail.count("SFTP") == 0 and detail.count("FTP") == 0, detail)

    boot = heartbeat.read_boot()
    check("基线整次启动不被覆盖（仍是上一版的三键）",
          boot.get("ports_baseline") == BASE, str(boot.get("ports_baseline")))
    check("ports_effective 合并成这次的真实值",
          boot.get("ports_effective") == dict(BASE, web="0.0.0.0:18080"),
          str(boot.get("ports_effective")))
    check("记下本次报到过的键", sorted(boot.get("ports_reported") or []) ==
          ["ftp", "sftp", "web"], str(boot.get("ports_reported")))


# ---------------------------------------------------------------- [2] 反过来先记管理台
def case_sftp_changed_late() -> None:
    print("\n[2] 反过来先起管理台、后起 SFTP/FTP：SFTP 端口变了照样报出来")
    seed_previous("2.1.52")
    heartbeat.begin_start(reason="同版本重启", version="2.1.52")
    heartbeat.record_ports(dict(WEB), version="2.1.52")
    check("只报管理台时 pending 是 SFTP/FTP",
          heartbeat.read_boot().get("ports_pending") == ["sftp", "ftp"],
          str(heartbeat.read_boot().get("ports_pending")))
    result = heartbeat.record_ports(dict(SFTP_FTP, sftp="127.0.0.1:62871"), version="2.1.52")
    changed = result.get("changed") or []
    check("第二段报出 SFTP 端口变化", len(changed) == 1 and "SFTP" in changed[0], str(changed))
    check("同版本重启不冒充升级", result.get("upgraded") is False, str(result.get("upgraded")))
    detail = (audits("port_changed", 50) or [""])[0]
    check("审计用「本次启动」口径", "本次启动监听端口与上次不同" in detail, detail)
    check("审计里没有「升级后首启」", "升级后首启" not in detail, detail)


# ---------------------------------------------------------------- [3] 幂等与不误报
def case_idempotent() -> None:
    print("\n[3] 同一份数据重复记账不重复报差异；没报到的键不参与比对")
    seed_previous("2.1.52")
    before = len(audits("port_changed", 50))
    heartbeat.begin_start(reason="启动", version="2.1.52")
    heartbeat.record_ports(dict(BASE), version="2.1.52")
    again = heartbeat.record_ports(dict(BASE), version="2.1.52")
    check("第二次记同样的值没有差异", again.get("changed") == [], str(again.get("changed")))
    check("也没有多写审计", len(audits("port_changed", 50)) == before,
          str(len(audits("port_changed", 50))))
    only_sftp = heartbeat.record_ports({"sftp": BASE["sftp"]}, version="2.1.52")
    check("只报 SFTP 且值没变时不报差异", only_sftp.get("changed") == [],
          str(only_sftp.get("changed")))
    heartbeat.begin_start(reason="再启动", version="2.1.52")
    partial = heartbeat.record_ports({"sftp": BASE["sftp"]}, version="2.1.52")
    check("只报 SFTP 时另两键仍在 pending",
          sorted(partial.get("pending") or []) == ["ftp", "web"],
          str(partial.get("pending")))
    check("只报 SFTP 时不把没报到的键当成已核对",
          heartbeat.read_boot().get("ports_reported") == ["sftp"],
          str(heartbeat.read_boot().get("ports_reported")))


# ---------------------------------------------------------------- [4] 旧格式兼容
def case_legacy_boot() -> None:
    print("\n[4] 2.1.51 及更早的 boot.json（没有 ports_baseline）退回用 ports_effective")
    reset_boot()
    BOOT.write_text(json.dumps({
        "version": 1, "app_version": "2.1.52", "started_at": "2026-12-30 21:00:00",
        "ports_effective": dict(BASE), "ports_changed": [],
        "ports_at": "2026-12-30 21:00:03",
    }, ensure_ascii=False), encoding="utf-8")
    first = heartbeat.record_ports(dict(SFTP_FTP), version="2.1.52")
    check("老格式下第一段仍不比管理台", first.get("changed") == [], str(first.get("changed")))
    second = heartbeat.record_ports({"web": "0.0.0.0:18080"}, version="2.1.52")
    changed = second.get("changed") or []
    check("老格式下第二段也能比出管理台变化", len(changed) == 1 and "管理台" in changed[0],
          str(changed))
    check("老格式的 boot 不带 prev_app_version、版本又相同时不判升级",
          second.get("upgraded") is False, str(second.get("upgraded")))


# ---------------------------------------------------------------- [5] 一次记全仍然正常
def case_all_at_once() -> None:
    print("\n[5] 一次记全三键（老调用方式）行为不变")
    seed_previous("2.1.52")
    heartbeat.begin_start(reason="启动", version="2.1.52")
    result = heartbeat.record_ports(dict(BASE, sftp="127.0.0.1:62871"), version="2.1.52")
    check("一次记全也报出差异", len(result.get("changed") or []) == 1,
          str(result.get("changed")))
    check("一次记全时 pending 为空", result.get("pending") == [], str(result.get("pending")))
    check("reported 三键齐全", sorted(result.get("reported") or []) == ["ftp", "sftp", "web"],
          str(result.get("reported")))


# ---------------------------------------------------------------- [6] 接线检查
def case_wiring() -> None:
    print("\n[6] boot.json 字段与 runtime 的两次记账都还在")
    hb_src = (ROOT / "app" / "heartbeat.py").read_text(encoding="utf-8")
    check("begin_start 写基线", '"ports_baseline"' in hb_src, "")
    check("record_ports 合并而非整体替换", "effective.update(reported)" in hb_src, "")
    check("record_ports 只比本次报到的键", "if key not in reported:" in hb_src, "")
    runtime_src = (ROOT / "app" / "runtime.py").read_text(encoding="utf-8")
    check("start_services 之后记一次", "self.record_ports()\n        return results" in runtime_src, "")
    check("start_web 之后记一次", "self.web_server = server\n        self.record_ports()" in runtime_src, "")


def main() -> int:
    db.init_db()
    case_web_changed_late()
    case_sftp_changed_late()
    case_idempotent()
    case_legacy_boot()
    case_all_at_once()
    case_wiring()
    print("\n==== 2.1.52 端口分两段记账：通过 %d 项 / 失败 %d 项 ====" % (PASS, FAIL))
    if _FAILED:
        print("失败项：")
        for name in _FAILED:
            print("  - %s" % name)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
