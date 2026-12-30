# -*- coding: utf-8 -*-
"""2.1.40 准入排队可观测 + 日志预测两点取样修正。

两块内容：
A. `app/limits.py`：排队状态机（开始 / 获得空位 / 超时 / 取消）逐条写进日志，
   计数补 entered / cancelled，`admission_stats()` 带 by_user 快照。
B. `app/logdiet.py`：`forecast()` 的斜率从「首末两点」改成「最近 7 天多点线性拟合」，
   最后一条采样超过 24 小时判 stale，不预测。

运行：python tests/test_2140_admission_forecast.py
"""
import logging
import os
import shutil
import sys
import threading
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.join(BASE, ".ci_data", "t2140_" + str(int(time.time())))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import limits  # noqa: E402
from app import logdiet  # noqa: E402

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


MB = 1024 * 1024
HOUR = 3600
T0 = 1_790_000_000.0


class _Catcher(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines = []

    def emit(self, record):
        try:
            self.lines.append(record.getMessage())
        except Exception:  # noqa: BLE001 - 收日志不能影响被测代码
            pass

    def text(self):
        return "\n".join(self.lines)


# ---------------------------------------------------------------- A. 日志预测
def test_forecast():
    # A1. 样本不新鲜：最后一条 30 小时前
    stale = [{"t": T0 - 40 * HOUR, "bytes": 100 * MB},
             {"t": T0 - 30 * HOUR, "bytes": 110 * MB}]
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=100 * MB, samples=stale, now=T0)
    ok("最后一条采样超 24 小时不预测", fc["state"] == "stale", str(fc.get("state")))
    ok("过期样本不编 days_left", fc["days_left"] is None, str(fc["days_left"]))
    ok("过期样本 stale 标记为真", fc["stale"] is True, str(fc.get("stale")))
    ok("过期样本文字点名 24 小时", "24 小时" in fc["text"], fc["text"])
    ok("过期样本仍报当前占多少", "当前日志占" in fc["text"], fc["text"])

    # A2. 新鲜样本正常预测
    fresh = [{"t": T0 - 24 * HOUR, "bytes": 100 * MB},
             {"t": T0 - 12 * HOUR, "bytes": 110 * MB},
             {"t": T0, "bytes": 120 * MB}]
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=120 * MB, samples=fresh, now=T0)
    ok("新鲜样本照常预测", fc["state"] in ("ok", "soon", "far"), str(fc.get("state")))
    ok("新鲜样本不走 stale", fc["stale"] is False, str(fc.get("stale")))

    # A3. 多点拟合：首末两点会被尖峰带偏，拟合应更接近真斜率
    # 真斜率 2.5 MB/小时（中间 6h 一次尖峰把首末两点的估法抬到 3.33 MB/小时）
    noisy = [{"t": T0 - 24 * HOUR, "bytes": 100 * MB},
             {"t": T0 - 18 * HOUR, "bytes": 140 * MB},
             {"t": T0 - 12 * HOUR, "bytes": 140 * MB},
             {"t": T0 - 6 * HOUR, "bytes": 140 * MB},
             {"t": T0, "bytes": 180 * MB}]
    fc = logdiet.forecast(limit_bytes=1024 * MB, current_bytes=180 * MB, samples=noisy, now=T0)
    two_point = (180 - 100) * MB / 24.0 / HOUR * 86400
    ok("拟合斜率不取首末两点口径", fc["per_day"] is not None
       and abs(fc["per_day"] - two_point) > 5 * MB, "fit=%s two=%s" % (fc["per_day"], two_point))
    ok("拟合斜率贴近 64 MB/天", fc["per_day"] is not None
       and abs(fc["per_day"] - 64 * MB) < 3 * MB, str(fc["per_day"]))
    ok("用了 5 个采样点", fc["samples_used"] == 5, str(fc["samples_used"]))
    ok("方法标记为 fit", fc["method"] == "fit", str(fc["method"]))
    ok("文字里写清几个点拟合", "5 点拟合" in fc["text"], fc["text"])
    ok("文字里仍写清几天打满", "预计" in fc["text"] and "天打满" in fc["text"], fc["text"])

    # A4. 只有两个点仍能算（退化就是直线）
    two = [{"t": T0 - 24 * HOUR, "bytes": 100 * MB}, {"t": T0, "bytes": 120 * MB}]
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=120 * MB, samples=two, now=T0)
    ok("两点仍算出每天 20 MB", fc["per_day"] is not None and abs(fc["per_day"] - 20 * MB) < 1024,
       str(fc["per_day"]))
    ok("两点时 samples_used 是 2", fc["samples_used"] == 2, str(fc["samples_used"]))

    # A5. 超出 7 天窗口的老采样不参与拟合
    wide = []
    for i in range(0, 11):
        wide.append({"t": T0 - (10 - i) * 24 * HOUR, "bytes": (100 + i) * MB})
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=140 * MB, samples=wide, now=T0)
    ok("7 天窗口外的老采样被剔掉", fc["samples_used"] < len(wide), "%d / %d" % (
        fc["samples_used"], len(wide)))
    ok("窗口内至少有 7 个点", fc["samples_used"] >= 7, str(fc["samples_used"]))

    # A6. 负增长仍判 flat（曲线下降时不编日期）
    down = [{"t": T0 - 24 * HOUR, "bytes": 120 * MB},
            {"t": T0 - 12 * HOUR, "bytes": 100 * MB},
            {"t": T0, "bytes": 80 * MB}]
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=80 * MB, samples=down, now=T0)
    ok("拟合为负仍判没有增长", fc["state"] == "flat" and fc["days_left"] is None, str(fc))


# ---------------------------------------------------------------- B. 排队可观测
def test_admission():
    catcher = _Catcher()
    logging.getLogger("limits").addHandler(catcher)
    logging.getLogger("limits").setLevel(logging.DEBUG)

    limits.clear()
    limits.reset_admission_stats()

    # B1. 取消：客户端在排队期间断开
    limits.register("s1", "sftp", "u1")
    ok_, why = limits.check_admission("u1", user_limit=1, wait_seconds=0.2,
                                     is_cancelled=lambda: True)
    ok("排队期间客户端断开时拒绝", ok_ is False, str(ok_))
    ok("原因写着取消等待", "取消等待" in why, why)
    ok("取消计 1", limits.admission_stats()["cancelled"] == 1, str(limits.admission_stats()))
    ok("取消也进了计数", limits.admission_stats()["entered"] == 1, str(limits.admission_stats()))
    ok("日志里有「准入排队 开始」", "准入排队 开始" in catcher.text(), catcher.text()[:400])
    ok("日志里有「准入排队 取消」", "准入排队 取消" in catcher.text(), catcher.text()[:400])
    ok("取消日志带计数快照", "取消=1" in catcher.text(), catcher.text()[-300:])

    # B2. 获得空位：排到中途有会话退出
    limits.clear()
    limits.reset_admission_stats()
    limits.register("s2", "sftp", "u2")

    def _release():
        time.sleep(0.12)
        limits.unregister("s2")

    th = threading.Thread(target=_release, daemon=True)
    th.start()
    ok_, _ = limits.check_admission("u2", user_limit=1, wait_seconds=0.6)
    th.join(timeout=1.0)
    st = limits.admission_stats()
    ok("等到空位后放行", ok_ is True, str(ok_))
    ok("放行计 1", st["admitted"] == 1, str(st))
    ok("日志里有「准入排队 获得空位」", "准入排队 获得空位" in catcher.text(), catcher.text()[:400])
    ok("放行日志带等待时间", "等了=" in catcher.text(), catcher.text()[-300:])

    # B3. 超时：一直没空位
    limits.clear()
    limits.reset_admission_stats()
    limits.register("s3", "sftp", "u3")
    ok_, why = limits.check_admission("u3", user_limit=1, wait_seconds=0.2)
    st = limits.admission_stats()
    ok("等不到空位就拒绝", ok_ is False, str(ok_))
    ok("拒绝原因说明排了多久", "已排队" in why and "仍无空位" in why, why)
    ok("超时计 1", st["rejected"] == 1, str(st))
    ok("最长等待被记录", st["max_wait_ms"] > 0, str(st))
    ok("日志里有「准入排队 超时」", "准入排队 超时" in catcher.text(), catcher.text()[:400])

    # B4. 计数快照口径
    st = limits.admission_stats()
    ok("stats 带 by_user 快照", isinstance(st.get("by_user"), dict), str(type(st.get("by_user"))))
    ok("排队结束后 by_user 清空", st["by_user"] == {}, str(st["by_user"]))
    ok("stats 在排人数归零", st["waiting"] == 0, str(st["waiting"]))
    ok("stats 带 entered 与 cancelled 字段",
       "entered" in st and "cancelled" in st, str(sorted(st.keys())))
    modes = ("在排=", "峰值=", "进入=", "放行=", "超时=", "取消=", "最长=")
    ok("计数快照含全部七个字段", all(m in catcher.text() for m in modes), catcher.text()[-300:])

    # B5. 不排队（wait_seconds = 0）时不写排队日志、不计数
    catcher.lines.clear()
    limits.clear()
    limits.reset_admission_stats()
    limits.register("s4", "sftp", "u4")
    ok_, why = limits.check_admission("u4", user_limit=1, wait_seconds=0)
    st = limits.admission_stats()
    ok("0 秒等待照旧立刻拒绝", ok_ is False and "仍无空位" not in why, why)
    ok("0 秒等待不进排队计数", st["entered"] == 0 and st["rejected"] == 0, str(st))
    ok("0 秒等待不写排队日志", "准入排队" not in catcher.text(), catcher.text()[:200])

    logging.getLogger("limits").removeHandler(catcher)


def main():
    test_forecast()
    test_admission()
    print("\n合计 %d 项通过，%d 项失败" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
