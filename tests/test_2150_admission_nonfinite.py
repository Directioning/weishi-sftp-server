# -*- coding: utf-8 -*-
"""2.1.50 回归测试（一）：``admission_wait_advice`` 对 inf / NaN 的收口。

背景（Muse 2.1.49 复审尾巴）
----------------------------
2.1.49 承诺「非法输入按 0 处理」，但只挡了普通非数字与负数：

- ``wait=inf`` 会进 warn 分支，``_num(inf)`` 里 ``int(inf)`` 抛 ``OverflowError``
  ——设置页只要拿到一个 inf 就是 500；
- ``client_timeout_sec=NaN`` 时比较全为 False，会被判成 ``ok`` 并渲染「超时 nan 秒」。

窗口正常路径碰不到，但纯函数既然承诺了，就要真兑现。本文件专测这一条。

运行：python tests/test_2150_admission_nonfinite.py
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2150-nonfinite-"))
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


from app import settings_meta as sm  # noqa: E402


def case_num() -> None:
    print("\n[1] _num 不再对非有限值抛异常")
    check("_num(5) 是 5", sm._num(5) == "5", sm._num(5))
    check("_num(4.98) 是 4.98", sm._num(4.98) == "4.98", sm._num(4.98))
    check("_num(4.0) 去掉多余零", sm._num(4.0) == "4", sm._num(4.0))
    for bad in (float("inf"), float("-inf"), float("nan"), "inf", "NaN"):
        try:
            got = sm._num(bad)
            crashed = False
        except Exception as exc:  # noqa: BLE001 - 这里就是要抓「会不会炸」
            got = repr(exc)
            crashed = True
        check("_num(%r) 不抛异常" % (bad,), not crashed, got)
        check("_num(%r) 渲染成 0" % (bad,), (not crashed) and got == "0", got)


def case_wait_nonfinite() -> None:
    print("\n[2] wait 为 inf / NaN 时按 0 处理")
    for bad in (float("inf"), float("-inf"), float("nan")):
        try:
            got = sm.admission_wait_advice(bad)
            crashed = False
        except Exception as exc:  # noqa: BLE001
            got = {"level": "crash:%r" % exc}
            crashed = True
        label = "%s" % ("inf" if bad == float("inf") else "-inf" if bad == float("-inf") else "nan")
        check("wait=%s 不抛异常" % label, not crashed, got.get("level"))
        if crashed:
            continue
        check("wait=%s 归零" % label, got["wait"] == 0.0, got["wait"])
        check("wait=%s 判 ok" % label, got["level"] == "ok", got["level"])
        check("wait=%s 不标静默取消" % label, got["would_cancel"] is False, got["would_cancel"])
        check("wait=%s 文案是「立刻拒绝」" % label, "立刻拒绝" in got["text"], got["text"])

    negative_inf = sm.admission_wait_advice(-math.inf)
    check("-inf 的 text 里没有 inf 字样", "inf" not in negative_inf["text"].lower(),
          negative_inf["text"])

    for text_value in ("inf", "Infinity", "-inf", "nan", "NaN"):
        got = sm.admission_wait_advice(text_value)
        check("字符串 %r 归零" % text_value, got["wait"] == 0.0, got["wait"])
        check("字符串 %r 判 ok" % text_value, got["level"] == "ok", got["level"])


def case_limit_nonfinite() -> None:
    print("\n[3] client_timeout_sec 为 inf / NaN / ≤0 时回落默认 4.98")
    default = sm.CLIENT_TIMEOUT_DEFAULT_SEC
    for bad in (float("inf"), float("-inf"), float("nan"), "nan", "inf", 0, -2, "abc", None):
        try:
            got = sm.admission_wait_advice(5, client_timeout_sec=bad)
            crashed = False
        except Exception as exc:  # noqa: BLE001
            got = {"client_timeout": "crash:%r" % exc, "level": "crash"}
            crashed = True
        check("超时参数 %r 不抛异常" % (bad,), not crashed, got.get("client_timeout"))
        if crashed:
            continue
        check("超时参数 %r 回落 4.98" % (bad,),
              abs(got["client_timeout"] - default) < 1e-9, got["client_timeout"])
        check("超时参数 %r 时 5 秒判 warn" % (bad,), got["level"] == "warn", got["level"])
        check("超时参数 %r 的文案写出 4.98" % (bad,), "4.98" in got["text"], got["text"])
        check("超时参数 %r 的文案里没有 nan/inf" % (bad,),
              "nan" not in got["text"].lower() and "inf" not in got["text"].lower(),
              got["text"])


def case_normal_still_ok() -> None:
    print("\n[4] 正常路径没有被改坏")
    five = sm.admission_wait_advice(5)
    check("正常 5 秒仍判 warn", five["level"] == "warn", five["level"])
    check("正常 5 秒仍标会取消", five["would_cancel"] is True, five["would_cancel"])
    three = sm.admission_wait_advice(3)
    check("正常 3 秒仍判 ok", three["level"] == "ok", three["level"])
    custom = sm.admission_wait_advice(5, client_timeout_sec=8)
    check("自定义 8 秒仍生效", abs(custom["client_timeout"] - 8) < 1e-9, custom["client_timeout"])
    check("自定义 8 秒时 5 秒判 ok", custom["level"] == "ok", custom["level"])


def main() -> int:
    case_num()
    case_wait_nonfinite()
    case_limit_nonfinite()
    case_normal_still_ok()
    print("\n==== 2.1.50 (一) 结果：通过 %d 项 / 失败 %d 项 ====" % (PASS, FAIL))
    if _FAILED:
        print("失败项：")
        for name in _FAILED:
            print("  - %s" % name)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
