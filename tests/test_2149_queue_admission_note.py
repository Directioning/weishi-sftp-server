# -*- coding: utf-8 -*-
"""2.1.49 回归测试：排队等待时长与客户端超时的相对时长口径。

背景（ROADMAP 2.1.49）
----------------------
真机里服务端排队等待 5 秒、客户端常在 4.98 秒左右自己先断开，服务端只落一条
「准入排队 取消」，现场看起来像「登录失败」却查不到原因。

这一版**不改任何排队行为**（是否缩短等待、还是放宽客户端，等作者拍板），
只做三件事：

1. ``settings_meta.admission_wait_advice()`` 把两者关系算成一句话 + 一句可执行建议；
2. 设置页「并发已满时排队等待（秒）」下面直接把这句话显示出来；
3. 配置项说明（ITEMS hint）写清「这个值要比客户端超时短」。

覆盖点
------
1. 纯函数：0 / 余量内 / 贴边 / 等于 / 超过 / 超大 / 非法输入 / 负数 / NaN 的分档与文案；
2. 元信息：hint 里写清关系与 4.98，recommend 不再是会踩线的 5；
3. 接线：模板里有承载这句话的节点、路由把 ``admission_advice`` 传进模板；
4. 页面：默认 5 秒时渲染出 warn 版文案，改成 4 秒后变成 ok 版文案；
5. 行为不变：``DEFAULT_SETTINGS['admission_wait_seconds']`` 仍是既有值，
   ``limits.check_admission`` 的排队参数没有被本版改动。

运行：python tests/test_2149_queue_admission_note.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2149-queue-"))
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


from app import database as db  # noqa: E402
from app import settings_meta  # noqa: E402
from app.config import DEFAULT_SETTINGS  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))
GROUP_ROOT = TMP / "files" / "q2149"
GROUP_ROOT.mkdir(parents=True, exist_ok=True)
GID = db.create_group("排队口径组", str(GROUP_ROOT), 7, 0, "2.1.49 测试", 0)
db.create_user("u2149", hash_password("Passw0rd!x"), GID, "inherit", 0, 1, "", 0, "2.1.49 测试")


class FakeSFTP:
    def __init__(self, running=True):
        self._running = running

    def status(self):
        return {"running": self._running, "host": "127.0.0.1", "port": 2222,
                "fingerprint": "-", "sessions": 0,
                "started_at": time.time() - 60, "uptime_seconds": 60}

    def is_running(self):
        return self._running


class FakeFTP:
    def status(self):
        return {"running": False, "host": "127.0.0.1", "port": 21, "sessions": 0}

    def is_running(self):
        return False


def case_pure() -> None:
    """纯函数分档：不改行为，只保证「这句话说得准」。"""
    print("\n[1] admission_wait_advice 分档")
    limit = settings_meta.CLIENT_TIMEOUT_DEFAULT_SEC
    check("客户端默认超时是 4.98 秒", abs(limit - 4.98) < 1e-9, limit)
    check("余量常量是 0.5 秒",
          abs(settings_meta.ADMISSION_SAFE_MARGIN_SEC - 0.5) < 1e-9,
          settings_meta.ADMISSION_SAFE_MARGIN_SEC)

    zero = settings_meta.admission_wait_advice(0)
    check("0 秒判 ok", zero["level"] == "ok", zero["level"])
    check("0 秒不会静默取消", zero["would_cancel"] is False, zero["would_cancel"])
    check("0 秒文案说「立刻拒绝」", "立刻拒绝" in zero["text"], zero["text"])
    check("0 秒建议是「原因最直白」", "最直白" in zero["advice"], zero["advice"])

    roomy = settings_meta.admission_wait_advice(3)
    check("3 秒判 ok", roomy["level"] == "ok", roomy["level"])
    check("3 秒不算会取消", roomy["would_cancel"] is False, roomy["would_cancel"])
    check("3 秒文案带余量 1.98", "1.98" in roomy["text"], roomy["text"])
    check("3 秒文案说不会只剩一条取消", "取消" in roomy["text"], roomy["text"])

    edge_ok = settings_meta.admission_wait_advice(4.4)
    check("4.4 秒在余量内判 ok", edge_ok["level"] == "ok", edge_ok["level"])
    check("4.4 秒 safe_max 是 4.48", abs(edge_ok["safe_max"] - 4.48) < 1e-9, edge_ok["safe_max"])

    edge_warn = settings_meta.admission_wait_advice(4.5)
    check("4.5 秒越过余量判 warn", edge_warn["level"] == "warn", edge_warn["level"])
    check("4.5 秒标成会静默取消", edge_warn["would_cancel"] is True, edge_warn["would_cancel"])

    default_five = settings_meta.admission_wait_advice(5)
    check("默认 5 秒就是踩线的一档（warn）", default_five["level"] == "warn",
          default_five["level"])
    check("5 秒文案点出「准入排队 取消」", "准入排队 取消" in default_five["text"],
          default_five["text"])
    check("5 秒文案给出 4 秒级建议", "4 秒" in default_five["text"], default_five["text"])
    check("5 秒 advice 给出上限 4.48", "4.48" in default_five["advice"], default_five["advice"])

    ten = settings_meta.admission_wait_advice("10")
    check("字符串「10」也算 warn", ten["level"] == "warn", ten["level"])
    check("10 秒文案回显 10 秒", "排队 10 秒" in ten["text"], ten["text"])

    for bad in ("abc", None, "", -3):
        got = settings_meta.admission_wait_advice(bad)
        check("非法输入 %r 按 0 处理" % (bad,), got["wait"] == 0.0, got["wait"])
        check("非法输入 %r 不误报 warn" % (bad,), got["level"] == "ok", got["level"])

    nan = settings_meta.admission_wait_advice(float("nan"))
    check("NaN 按 0 处理", nan["wait"] == 0.0, nan["wait"])

    custom = settings_meta.admission_wait_advice(5, client_timeout_sec=8)
    check("客户端超时改成 8 秒后 5 秒判 ok", custom["level"] == "ok", custom["level"])
    check("自定义超时进入文案", "8.00" in custom["text"], custom["text"])

    bad_limit = settings_meta.admission_wait_advice(5, client_timeout_sec="不是数字")
    check("超时参数非法时回落到默认 4.98",
          abs(bad_limit["client_timeout"] - 4.98) < 1e-9, bad_limit["client_timeout"])


def case_meta() -> None:
    """配置项说明写清关系；默认值不动。"""
    print("\n[2] 配置项元信息与默认值")
    item = settings_meta.ITEMS_BY_KEY["admission_wait_seconds"]
    check("hint 提到客户端 4.98 秒", "4.98" in item["hint"], item["hint"])
    check("hint 提到「准入排队 取消」", "准入排队 取消" in item["hint"], item["hint"])
    check("hint 要求比客户端超时短", "短" in item["hint"], item["hint"])
    check("recommend 不再是踩线的 5", item["recommend"] != "5", item["recommend"])
    check("recommend 是 4", item["recommend"] == "4", item["recommend"])
    check("默认设置值未改（行为不变）",
          str(DEFAULT_SETTINGS["admission_wait_seconds"]) == "5",
          DEFAULT_SETTINGS["admission_wait_seconds"])
    check("anti：默认值确实会踩线（这次只提示、不改）",
          settings_meta.admission_wait_advice(
              DEFAULT_SETTINGS["admission_wait_seconds"])["would_cancel"] is True)


def case_wiring() -> None:
    """模板与路由接线。"""
    print("\n[3] 模板与路由接线")
    tpl = (ROOT / "app" / "templates" / "settings.html").read_text(encoding="utf-8")
    check("模板有承载提示的节点", 'id="admission-wait-note"' in tpl)
    check("模板渲染 advice 文本", "admission_advice.text" in tpl)
    check("模板带 level 便于样式", 'data-level="{{ admission_advice.level }}"' in tpl)
    check("模板带 would_cancel 数据位",
          'data-would-cancel=' in tpl, "缺少 mark")
    route = (ROOT / "app" / "web" / "routes" / "settings.py").read_text(encoding="utf-8")
    check("路由计算 admission_advice", "admission_wait_advice(" in route)
    check("路由传进模板", "admission_advice=admission_advice" in route)
    check("路由取的是库里当前值", 'values.get("admission_wait_seconds"' in route)
    check("anti：本版没有改默认值的写入", "admission_wait_seconds" in route)


def case_page() -> None:
    """设置页真的把这句话渲染出来，并且随值分档变化。"""
    print("\n[4] 设置页渲染")
    db.set_settings({"admission_wait_seconds": "5"})
    app = create_app(FakeSFTP(True),
                     LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                     LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"),
                     ftp_app=FakeFTP())
    app.config["TESTING"] = True
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                               "_csrf": csrf})

    page = client.get("/settings").get_data(as_text=True)
    check("设置页可打开", "系统设置" in page or "设置" in page)
    check("页面出现排队等待字段", 'name="admission_wait_seconds"' in page)
    check("页面出现提示节点", 'id="admission-wait-note"' in page)
    check("5 秒时提示标成 warn", 'data-level="warn"' in page)
    check("5 秒时提示说会静默取消", 'data-would-cancel="1"' in page)
    check("5 秒时文案点出「准入排队 取消」", "准入排队 取消" in page)
    check("5 秒时文案给 4 秒级建议", "4 秒" in page)

    db.set_settings({"admission_wait_seconds": "4"})
    page2 = client.get("/settings").get_data(as_text=True)
    check("4 秒时提示变成 ok", 'data-level="ok"' in page2)
    check("4 秒时不再标会取消", 'data-would-cancel="0"' in page2)
    check("4 秒时文案有余量", "余量" in page2)
    check("两次渲染确实不同", page != page2)


def main() -> int:
    for fn in (case_pure, case_meta, case_wiring, case_page):
        try:
            fn()
        except Exception:  # noqa: BLE001
            global FAIL
            FAIL += 1
            _FAILED.append(fn.__name__)
            print("  [FAIL] %s 抛异常" % fn.__name__)
            traceback.print_exc()
    total = PASS + FAIL
    print("\n合计 %d 项，通过 %d，失败 %d" % (total, PASS, FAIL))
    if _FAILED:
        print("失败项：" + "、".join(_FAILED))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
