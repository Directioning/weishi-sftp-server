# -*- coding: utf-8 -*-
"""2.1.62 回归测试：端口核对提示接进状态页总评。

要点：
- 五类检查照旧（仍是 5 项、档位判定不变），端口只做**附注**，不新增一项、不升级告警；
- 核对未完（有段没报到）/ 核对未知（没读到记账）时，总评 headline 尾巴点一句，
  并明说「这里的结论不含端口核对」；核对完整时一个字都不加（不制造噪音）；
- 端口附注**现算**：落盘报告可能是上一次启动时算的，页面要按当前 boot.json 重算；
- 只读：不写审计、不改设置。

运行：python tests/test_2162_porttip.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2162-porttip-"))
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


from app import selfcheck  # noqa: E402


def boot_of(reported=None, pending=None, at="2026-12-31 08:00:00") -> dict:
    data = {"ports_at": at}
    if reported is not None:
        data["ports_reported"] = reported
    if pending is not None:
        data["ports_pending"] = pending
    return data


# ---------------------------------------------------------- [1] 附注本身
def case_note() -> None:
    print("\n[1] 端口附注：三档只给一句话，不碰档位")
    note = selfcheck.ports_note(boot_of(reported=["sftp", "ftp", "web"], pending=[]))
    check("[1.1] 三段都报到 → 附注是 ok、一个字也不写",
          note.get("level") == "ok" and note.get("text") == "", str(note))

    note = selfcheck.ports_note(boot_of(reported=["sftp"], pending=["ftp", "web"]))
    check("[1.2] 有段没报到 → warn", note.get("level") == "warn", str(note))
    check("[1.3] 点名缺哪几段（FTP / 管理台）",
          "FTP" in note.get("pending_text", "") and "管理台" in note.get("pending_text", ""),
          str(note.get("pending_text")))
    check("[1.4] 说明里写「还没报到」", "还没报到" in note.get("text", ""), note.get("text"))
    check("[1.5] 明说「没报到不等于没变化」", "不等于没变化" in note.get("text", ""), note.get("text"))
    check("[1.6] 指路到总览页的「端口留痕时间线」",
          "端口留痕时间线" in note.get("text", ""), note.get("text"))
    check("[1.7] 带当时算的记账时间", note.get("at") == "2026-12-31 08:00:00", note.get("at"))
    check("[1.8] 带 2.1.57 那一档的名字（核对未完）",
          note.get("label") == "核对未完", note.get("label"))

    note = selfcheck.ports_note({})
    check("[1.9] 没读到记账 → read", note.get("level") == "read", str(note))
    check("[1.10] read 档说明写「看不出来」而不是猜「没问题」",
          "看不出来" in note.get("text", ""), note.get("text"))
    check("[1.11] read 档也带档位名（核对未知）", note.get("label") == "核对未知", note.get("label"))

    note = selfcheck.ports_note(["这不是 dict"])
    check("[1.12] 传垃圾值不炸，仍按「没读到」处理",
          isinstance(note, dict) and note.get("level") == "read", str(note))
    check("[1.13] 字段齐（level/label/pending_text/at/text）",
          all(k in note for k in ("level", "label", "pending_text", "at", "text")),
          str(sorted(note)))


# ---------------------------------------------------------- [2] headline 尾巴
def case_tail() -> None:
    print("\n[2] 总评尾巴：只加句子，不改档位")
    check("[2.1] 核对完整 → 尾巴空串", selfcheck._ports_tail({"level": "ok"}) == "", "")
    tail = selfcheck._ports_tail({"level": "warn", "pending_text": "管理台"})
    check("[2.2] warn 尾巴点名缺的那段", "管理台" in tail, tail)
    check("[2.3] warn 尾巴明说结论不含端口核对", "不含端口核对" in tail, tail)
    tail = selfcheck._ports_tail({"level": "read"})
    check("[2.4] read 尾巴写「端口记账没读到」", "端口记账没读到" in tail, tail)
    check("[2.5] 传 None / 非 dict → 空串（不炸）",
          selfcheck._ports_tail(None) == "" and selfcheck._ports_tail("x") == "", "")
    check("[2.6] 未知档位 → 不加尾巴", selfcheck._ports_tail({"level": "weird"}) == "", "")

    counts_ok = {selfcheck.OK: 5, selfcheck.WARN: 0, selfcheck.BAD: 0}
    level, text = selfcheck._headline(counts_ok, {})
    check("[2.7] 旧两参数调用不变（兼容 2.1.5 口径）",
          level == selfcheck.OK and text == "全部正常", (level, text))
    level, text = selfcheck._headline(counts_ok, {}, {"level": "warn", "pending_text": "管理台"})
    check("[2.8] 全绿 + 核对未完：档位仍是 ok（不升级告警）", level == selfcheck.OK, (level, text))
    check("[2.9] 全绿 + 核对未完：headline 带尾巴", "端口核对没做完" in text, text)
    level, text = selfcheck._headline({selfcheck.OK: 4, selfcheck.WARN: 1, selfcheck.BAD: 0}, {},
                                      {"level": "read"})
    check("[2.10] 有注意 + 核对未知：档位维持 warn、尾巴说未知",
          level == selfcheck.WARN and "端口核对未知" in text, (level, text))
    level, text = selfcheck._headline({selfcheck.OK: 4, selfcheck.WARN: 0, selfcheck.BAD: 1}, {},
                                      {"level": "warn", "pending_text": "FTP"})
    check("[2.11] 有异常时仍先说要处理", level == selfcheck.BAD and "需要处理" in text, (level, text))
    level, text = selfcheck._headline(counts_ok, {"crashed": True}, {"level": "ok"})
    check("[2.12] 崩溃自愈尾巴与端口尾巴不互相吞掉",
          "自愈" in text and "端口" not in text, (level, text))
    level, text = selfcheck._headline(counts_ok, {"degraded": True}, {"level": "warn",
                                                                     "pending_text": "管理台"})
    check("[2.13] 只读降级 + 核对未完：两个尾巴都在",
          level == selfcheck.WARN and "降级" in text and "端口核对没做完" in text, (level, text))


# ---------------------------------------------------------- [3] run / summary
def case_run() -> None:
    print("\n[3] 跑一遍：报告里存得下、读得回、老报告不炸")
    from app import database as db  # noqa: E402
    from app import heartbeat  # noqa: E402

    db.init_db()
    selfcheck.reset_for_tests()
    heartbeat._write_json(heartbeat.path_of(heartbeat.BOOT_NAME),
                          boot_of(reported=["sftp", "ftp", "web"], pending=[]))
    report = selfcheck.run(trigger="manual")
    check("[3.1] 仍是五个检查项（端口不占一项）", len(report["items"]) == 5, len(report["items"]))
    check("[3.2] counts 合计仍是 5", sum(report["counts"].values()) == 5, report["counts"])
    check("[3.3] 报告带 ports 字段", isinstance(report.get("ports"), dict), str(report.get("ports")))
    check("[3.4] 报告带 headline_base（不带尾巴的原句）",
          bool(report.get("headline_base")), report.get("headline_base"))
    check("[3.5] 核对完整时 headline == headline_base（没多一句）",
          report["headline"] == report["headline_base"], report["headline"])
    check("[3.6] level 没被端口带偏", report["level"] in (selfcheck.OK, selfcheck.WARN,
                                                          selfcheck.BAD), report["level"])

    heartbeat._write_json(heartbeat.path_of(heartbeat.BOOT_NAME),
                          boot_of(reported=["sftp"], pending=["ftp", "web"]))
    report = selfcheck.run(trigger="manual")
    check("[3.7] 核对未完时 headline 带尾巴", "端口核对没做完" in report["headline"],
          report["headline"])
    check("[3.8] headline_base + 尾巴 == headline",
          report["headline"] == report["headline_base"] + selfcheck._ports_tail(report["ports"]),
          report["headline"])
    check("[3.9] headline_base 里不含尾巴（避免页面重拼时叠两遍）",
          "端口核对" not in report["headline_base"], report["headline_base"])

    info = selfcheck.summary()
    check("[3.10] summary 带 ports 与 headline_base",
          isinstance(info.get("ports"), dict) and bool(info.get("headline_base")),
          str(sorted(info)))
    check("[3.11] summary.headline 与落盘一致", info.get("headline") == report["headline"],
          info.get("headline"))

    # 旧格式报告（2.1.61 及以前没有 headline_base / ports 两个键）
    path = selfcheck.report_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    for run in data.get("runs") or []:
        run.pop("headline_base", None)
        run.pop("ports", None)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(json.dumps(data, ensure_ascii=False))
    info = selfcheck.summary()
    check("[3.12] 老报告没有 ports 也不炸", info.get("available") is True
          and info.get("ports") == {}, str(info.get("ports")))
    check("[3.13] 老报告 headline_base 回退成 headline（不显示空标题）",
          info.get("headline_base") == info.get("headline"), info.get("headline_base"))


# ---------------------------------------------------------- [4] overall 现算
def case_overall() -> None:
    print("\n[4] 状态页总评：端口永远现算，不吃旧报告")
    from app import heartbeat  # noqa: E402

    selfcheck.reset_for_tests()
    heartbeat._write_json(heartbeat.path_of(heartbeat.BOOT_NAME), boot_of(reported=["sftp"]))
    info = selfcheck.overall()
    check("[4.1] 没报告时现场算，也带 ports", isinstance(info.get("ports"), dict),
          str(sorted(info)))
    check("[4.2] 现场算的 headline 带尾巴", "端口核对" in info.get("headline", ""),
          info.get("headline"))

    # 落盘时是「全报到」，之后 boot.json 变成「缺段」：总评要按现在说
    heartbeat._write_json(heartbeat.path_of(heartbeat.BOOT_NAME),
                          boot_of(reported=["sftp", "ftp", "web"], pending=[]))
    selfcheck.run(trigger="manual")
    saved = selfcheck.last()
    check("[4.3] 落盘时核对完整（headline 无尾巴）", "端口核对" not in saved.get("headline", ""),
          saved.get("headline"))
    heartbeat._write_json(heartbeat.path_of(heartbeat.BOOT_NAME),
                          boot_of(reported=["sftp"], pending=["ftp", "web"]))
    info = selfcheck.overall()
    check("[4.4] 现算覆盖落盘：level 仍是落盘档位", info.get("level") == saved.get("level"),
          (info.get("level"), saved.get("level")))
    check("[4.5] 现算覆盖落盘：headline 按现在的 boot 重拼出尾巴",
          "端口核对没做完" in info.get("headline", ""), info.get("headline"))
    check("[4.6] ports 是现算值（warn）", info.get("ports", {}).get("level") == "warn",
          str(info.get("ports")))
    check("[4.7] 现算不落盘：报告里存的还是当时那句",
          selfcheck.last().get("headline") == saved.get("headline"), selfcheck.last().get("headline"))

    # 反过来：落盘是缺段，现在补齐了 —— 尾巴要撤掉
    heartbeat._write_json(heartbeat.path_of(heartbeat.BOOT_NAME),
                          boot_of(reported=["sftp"], pending=["ftp", "web"]))
    selfcheck.run(trigger="manual")
    heartbeat._write_json(heartbeat.path_of(heartbeat.BOOT_NAME),
                          boot_of(reported=["sftp", "ftp", "web"], pending=[]))
    info = selfcheck.overall()
    check("[4.8] 补齐后尾巴撤掉（不拿旧账说现在）",
          "端口核对" not in info.get("headline", ""), info.get("headline"))


# ---------------------------------------------------------- [5] 页面
def case_web() -> None:
    print("\n[5] 体检页：一屏总评里点一句")
    from app import database as db  # noqa: E402
    from app import heartbeat  # noqa: E402
    from app.security import LoginGuard, hash_password  # noqa: E402
    from app.web import create_app  # noqa: E402

    db.init_db()
    db.update_admin_password("admin", hash_password("AdminPass12345"))
    selfcheck.reset_for_tests()
    heartbeat._write_json(heartbeat.path_of(heartbeat.BOOT_NAME),
                          boot_of(reported=["sftp"], pending=["ftp", "web"]))

    class FakeSFTP:
        max_sessions_global = 0

        def status(self):
            return {"running": True, "host": "127.0.0.1", "port": 2222,
                    "fingerprint": "-", "sessions": 0, "started_at": "",
                    "uptime_seconds": 0, "uptime_text": "0天 00:00:00", "logins_24h": 0}

        def is_running(self):
            return True

        def online_sessions(self):
            return []

        def kick_session(self, sid):
            return False

        def kick_user(self, username):
            return 0

    app = create_app(FakeSFTP(),
                     LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                     LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
    app.config["TESTING"] = True
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    resp = client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                       "_csrf": csrf})
    check("[5.1] 登录成功", resp.status_code in (302, 303), resp.status_code)

    logs_before = db.count_logs()
    setting_before = db.get_setting("sftp_port")
    resp = client.get("/health")
    body = resp.get_data(as_text=True)
    check("[5.2] 体检页 200", resp.status_code == 200, resp.status_code)
    check("[5.3] 页内有「端口核对附注」一行", "端口核对附注" in body, body[:200])
    check("[5.4] 附注带档位标记（warn）", 'data-ports-note="warn"' in body, "")
    check("[5.5] 附注点名没报到的段", "FTP" in body and "管理台" in body, "")
    check("[5.6] 总评 headline 里也点了（不只靠下面那行）",
          "端口核对没做完" in body, "")
    check("[5.7] 五类明细表仍在（备份验真 / 数据完整性 / 审计链 / 磁盘余量 / 授权许可）",
          all(x in body for x in ("备份验真", "数据完整性", "审计链", "磁盘余量", "授权许可")), "")
    check("[5.8] 只读：设置没被页面改", db.get_setting("sftp_port") == setting_before, "")
    check("[5.9] 只读：访问页面不新增审计行", db.count_logs() == logs_before, "")

    heartbeat._write_json(heartbeat.path_of(heartbeat.BOOT_NAME),
                          boot_of(reported=["sftp", "ftp", "web"], pending=[]))
    body = client.get("/health").get_data(as_text=True)
    check("[5.10] 核对完整后附注不再出现（不制造噪音）", "端口核对附注" not in body, "")


# ---------------------------------------------------------- [6] 兼容
def case_compat() -> None:
    print("\n[6] 兼容：既有口径一个没动")
    from app import portlink  # noqa: E402
    from app import selflines  # noqa: E402

    cov = portlink.coverage(boot_of(reported=["sftp"], pending=["ftp", "web"]))
    check("[6.1] 2.1.57 完整度三档口径没变",
          cov.get("level") == "warn" and cov.get("label") == "核对未完", str(cov))
    cov = portlink.coverage({})
    check("[6.2] 没记账仍是 read", cov.get("level") == "read", str(cov))
    check("[6.3] 五类检查清单仍是 5 项", len(selfcheck.CHECKS) == 5, len(selfcheck.CHECKS))
    check("[6.4] 端口没被塞进检查清单",
          all(getattr(f, "__name__", "") != "check_ports" for f in selfcheck.CHECKS), "")
    check("[6.5] 2.1.59 三项自检入口还在（没被这版改动牵动）",
          callable(getattr(selflines, "for_page", None)), "")
    check("[6.6] 附注函数对外可见（供页面与用例复用）",
          callable(getattr(selfcheck, "ports_note", None)), "")

    tpl = Path(ROOT) / "app" / "templates"
    count = len([p for p in tpl.iterdir() if p.suffix == ".html"])
    check("[6.7] 模板数仍是 38（只往体检页加一行，不新增模板）", count == 38, count)

    src = (Path(ROOT) / "app" / "selfcheck.py").read_text(encoding="utf-8").split("\n")
    bad = []
    for idx, line in enumerate(src):
        if line.strip().startswith("except") and line.rstrip().endswith(":"):
            nxt = ""
            for follow in src[idx + 1:]:
                if follow.strip():
                    nxt = follow.strip()
                    break
            if nxt in ("pass", "continue"):
                bad.append(idx + 1)
    check("[6.8] selfcheck 无 except: pass / continue 静默忽略", not bad, str(bad))
    check("[6.9] 本版没在 selfcheck 里碰写操作（不写审计、不改设置）",
          "db.set_setting" not in "\n".join(src), "")


def main() -> int:
    case_note()
    case_tail()
    case_run()
    case_overall()
    case_web()
    case_compat()
    print("\n结果：%d/%d 通过" % (PASS, PASS + FAIL))
    if FAIL:
        print("失败项：" + ", ".join(_FAILED))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
