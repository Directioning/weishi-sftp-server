# -*- coding: utf-8 -*-
"""2.1.51 回归测试：升级后端口改写可观测复核 + 设置保存路径的端口变更审计。

背景
----
真机升级 2.1.45 后端口变成了 62871 / 62872，当时查不出来，两个原因：

1. **跨重启的「上一次」丢了**：``begin_start()`` 每次都重建 ``boot.json`` 字典，
   把 ``ports_effective`` 一起丢掉。于是 2.1.48 的端口记账只能在同一个进程内比，
   「升级后这次和升级前那次不一样」这件事永远比不到——恰好是最需要看见的那一刻。
2. **设置保存路径不记端口**：审计只写一句「修改系统设置」，不记是哪一项从什么
   改成了什么，事后无法追到是谁写的。

本版两处都补上：``begin_start()`` 把上次的端口与版本带过来（``prev_app_version``），
``record_ports(version=...)`` 能判「升级后首启」并在审计/日志里写明旧版 → 新版；
settings 保存时用 ``settings_meta.listen_diff()`` 把六个监听键的变化单独记一条审计。

运行：python tests/test_2151_ports_audit.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2151-ports-"))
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


from app import database as db, heartbeat, settings_meta as sm  # noqa: E402

BASE = {"sftp": "127.0.0.1:2222", "ftp": "127.0.0.1:2121", "web": "0.0.0.0:8080"}
BAD = {"sftp": "127.0.0.1:62871", "ftp": "127.0.0.1:62872", "web": "0.0.0.0:8080"}
BOOT = Path(os.environ["SFTP_DATA_DIR"]) / "boot.json"


def reset_boot() -> None:
    if BOOT.exists():
        BOOT.unlink()


def audits(event: str, limit: int = 5) -> list[str]:
    with db.connect() as con:
        rows = con.execute(
            "SELECT detail FROM audit_logs WHERE event=? ORDER BY id DESC LIMIT ?",
            (event, limit)).fetchall()
    return [str(dict(row).get("detail") or "") for row in rows]


# ---------------------------------------------------------------- [1] listen_diff 纯函数
def case_listen_diff() -> None:
    print("\n[1] listen_diff 只列真有变化的监听键")
    same = {"sftp_host": "127.0.0.1", "sftp_port": "2222", "ftp_host": "127.0.0.1",
            "ftp_port": "2121", "web_host": "0.0.0.0", "web_port": "8080"}
    check("六个键都没变时返回空列表", sm.listen_diff(dict(same), dict(same)) == [],
          str(sm.listen_diff(dict(same), dict(same))))

    new_port = dict(same, sftp_port="62871")
    got = sm.listen_diff(dict(same), new_port)
    check("只改 SFTP 端口只报一条", len(got) == 1, str(got))
    check("报文里写清是 SFTP 端口", bool(got) and "SFTP 端口" in got[0], str(got))
    check("报文里带旧值与新值", bool(got) and "2222" in got[0] and "62871" in got[0], str(got))

    new_host = dict(same, web_host="127.0.0.1")
    got_host = sm.listen_diff(dict(same), new_host)
    check("改管理台监听地址也报出来", len(got_host) == 1 and "管理台监听地址" in got_host[0],
          str(got_host))

    both = sm.listen_diff(dict(same), dict(same, sftp_port="62871", ftp_port="62872"))
    check("两个端口同时变报两条", len(both) == 2, str(both))
    check("顺序按 SFTP → FTP", both and both[0].find("SFTP") >= 0 and both[1].find("FTP") >= 0,
          str(both))

    check("new 里没有这个键就不算变化",
          sm.listen_diff(dict(same), {"sftp_port": "62871"}) != [] and
          len(sm.listen_diff({"sftp_port": "2222"}, {})) == 0,
          str(sm.listen_diff({"sftp_port": "2222"}, {})))
    check("None 与空串视为没变",
          sm.listen_diff({"web_port": None}, {"web_port": ""}) == [],
          str(sm.listen_diff({"web_port": None}, {"web_port": ""})))
    check("首尾空白不算变化",
          sm.listen_diff({"sftp_port": " 2222 "}, {"sftp_port": "2222"}) == [],
          str(sm.listen_diff({"sftp_port": " 2222 "}, {"sftp_port": "2222"})))
    check("整数 62871 与字符串 '62871' 视为没变",
          sm.listen_diff({"sftp_port": 62871}, {"sftp_port": "62871"}) == [],
          str(sm.listen_diff({"sftp_port": 62871}, {"sftp_port": "62871"})))
    empty_to_value = sm.listen_diff({"sftp_port": ""}, {"sftp_port": "2222"})
    check("从空到有值也算变化并写明（空）",
          len(empty_to_value) == 1 and "（空）" in empty_to_value[0], str(empty_to_value))
    check("不认识的键不看", sm.listen_diff({"x": "1"}, {"x": "2"}) == [],
          str(sm.listen_diff({"x": "1"}, {"x": "2"})))


# ---------------------------------------------------------------- [2] 跨重启带上一次的端口
def case_carry_over() -> None:
    print("\n[2] 重启（含升级）后仍能比到「上一次的端口」")
    db.init_db()
    reset_boot()
    heartbeat.begin_start(reason="升级前启动", version="2.1.50")
    heartbeat.record_ports(dict(BASE), version="2.1.50")
    check("升级前那轮记账正常", heartbeat.read_boot().get("ports_effective") == BASE,
          str(heartbeat.read_boot().get("ports_effective")))
    heartbeat.end_clean("升级前停止")

    boot = heartbeat.begin_start(reason="升级后首启", version="2.1.51")
    check("boot.json 记下了上一次运行的版本",
          boot.get("prev_app_version") == "2.1.50", str(boot.get("prev_app_version")))
    check("boot.json 把上次的生效端口带过来了（以前会被丢掉）",
          boot.get("ports_effective") == BASE, str(boot.get("ports_effective")))
    check("带过来的端口有记账时刻可查", bool(boot.get("ports_prev_at")),
          str(boot.get("ports_prev_at")))
    check("重启不影响崩溃计数口径", boot.get("clean_exit") is False, str(boot.get("clean_exit")))


# ---------------------------------------------------------------- [3] 升级后首启端口变了
def case_upgrade_changed() -> None:
    print("\n[3] 升级后首启端口变了：审计与日志都写明「升级后首启」")
    result = heartbeat.record_ports(dict(BAD), version="2.1.51")
    check("判定为升级后首启", result.get("upgraded") is True, str(result.get("upgraded")))
    check("报出两处差异", len(result.get("changed") or []) == 2, str(result.get("changed")))
    check("结果里带回上一次的端口", result.get("prev") == BASE, str(result.get("prev")))

    boot = heartbeat.read_boot()
    check("boot.json 标了升级后首启", boot.get("ports_after_upgrade") is True,
          str(boot.get("ports_after_upgrade")))
    check("boot.json 记了升级来源版本", boot.get("ports_upgrade_from") == "2.1.50",
          str(boot.get("ports_upgrade_from")))
    check("boot.json 记了本次记账的版本", boot.get("ports_version") == "2.1.51",
          str(boot.get("ports_version")))
    check("boot.json 里的端口换成本次实际值", boot.get("ports_effective") == BAD,
          str(boot.get("ports_effective")))
    check("boot.json 里留了上一次的值", boot.get("ports_prev") == BASE,
          str(boot.get("ports_prev")))

    rows = audits("port_changed")
    detail = rows[0] if rows else ""
    check("写了 port_changed 审计", bool(rows), str(len(rows)))
    check("审计里写明是升级后首启", "升级后首启" in detail, detail)
    check("审计里写明旧版 → 新版", "2.1.50 → 2.1.51" in detail, detail)
    check("审计里带新端口 62871", "62871" in detail, detail)


# ---------------------------------------------------------------- [4] 升级后端口没变
def case_upgrade_same() -> None:
    print("\n[4] 升级后端口没变：不写差异审计，只留「已核对」")
    count_before = len(audits("port_changed", 50))
    reset_boot()
    heartbeat.begin_start(reason="升级前启动", version="2.1.20")
    heartbeat.record_ports(dict(BASE), version="2.1.20")
    heartbeat.begin_start(reason="升级后首启", version="2.1.51")
    result = heartbeat.record_ports(dict(BASE), version="2.1.51")
    check("仍判定为升级后首启", result.get("upgraded") is True, str(result.get("upgraded")))
    check("端口一致时没有差异", result.get("changed") == [], str(result.get("changed")))
    check("端口一致时不写 port_changed 审计",
          len(audits("port_changed", 50)) == count_before,
          str(len(audits("port_changed", 50))))
    boot = heartbeat.read_boot()
    check("boot.json 仍标了升级后首启（便于现场核对过）",
          boot.get("ports_after_upgrade") is True, str(boot.get("ports_after_upgrade")))
    check("boot.json 的差异列表为空", boot.get("ports_changed") == [],
          str(boot.get("ports_changed")))


# ---------------------------------------------------------------- [5] 非升级重启端口变了
def case_plain_restart() -> None:
    print("\n[5] 同版本重启端口变了：不冒充升级")
    reset_boot()
    heartbeat.begin_start(reason="启动 A", version="2.1.51")
    heartbeat.record_ports(dict(BASE), version="2.1.51")
    heartbeat.begin_start(reason="启动 B", version="2.1.51")
    result = heartbeat.record_ports(dict(BAD), version="2.1.51")
    check("同版本重启不算升级", result.get("upgraded") is False, str(result.get("upgraded")))
    check("差异照样报出来", len(result.get("changed") or []) == 2, str(result.get("changed")))
    detail = (audits("port_changed") or [""])[0]
    check("审计用的是「本次启动」口径", "本次启动监听端口与上次不同" in detail, detail)
    check("审计里不出现「升级后首启」", "升级后首启" not in detail, detail)
    check("boot.json 标了不是升级后首启",
          heartbeat.read_boot().get("ports_after_upgrade") is False,
          str(heartbeat.read_boot().get("ports_after_upgrade")))


# ---------------------------------------------------------------- [6] 旧格式 boot.json 兼容
def case_legacy_boot() -> None:
    print("\n[6] 2.1.48 格式的 boot.json（没有 prev_app_version）不误判升级")
    import json
    reset_boot()
    BOOT.write_text(json.dumps({
        "version": 1, "app_version": "2.1.51", "started_at": "2026-12-30 20:00:00",
        "ports_effective": dict(BASE), "ports_changed": [], "ports_at": "2026-12-30 20:00:05",
    }, ensure_ascii=False), encoding="utf-8")
    result = heartbeat.record_ports(dict(BAD), version="2.1.51")
    check("没有 prev_app_version 时不判升级", result.get("upgraded") is False,
          str(result.get("upgraded")))
    check("旧格式里的上一次端口仍能比到", len(result.get("changed") or []) == 2,
          str(result.get("changed")))


# ---------------------------------------------------------------- [7] 接线检查
def case_wiring() -> None:
    print("\n[7] 保存设置与管理台启动都接上了")
    settings_src = (ROOT / "app" / "web" / "routes" / "settings.py").read_text(encoding="utf-8")
    check("设置保存调用 listen_diff", "settings_meta.listen_diff(" in settings_src, "")
    check("端口变更写审计", "监听地址/端口变更：" in settings_src, "")
    check("端口变更同时给页面提示", "本次保存改动了监听地址/端口" in settings_src, "")
    runtime_src = (ROOT / "app" / "runtime.py").read_text(encoding="utf-8")
    check("启动记账带上版本号", "record_ports(ports, version=APP_VERSION)" in runtime_src, "")
    hb_src = (ROOT / "app" / "heartbeat.py").read_text(encoding="utf-8")
    check("begin_start 带上一次的端口", '"ports_effective": dict(baseline)' in hb_src, "")
    check("begin_start 记上一次版本", '"prev_app_version"' in hb_src, "")


def main() -> int:
    case_listen_diff()
    case_carry_over()
    case_upgrade_changed()
    case_upgrade_same()
    case_plain_restart()
    case_legacy_boot()
    case_wiring()
    print("\n==== 2.1.51 结果：通过 %d 项 / 失败 %d 项 ====" % (PASS, FAIL))
    if _FAILED:
        print("失败项：")
        for name in _FAILED:
            print("  - %s" % name)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
