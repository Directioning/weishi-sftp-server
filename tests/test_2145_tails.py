# -*- coding: utf-8 -*-
"""2.1.45 测试：Muse 2.1.44 / 2.1.43 复审尾巴收口。

覆盖：
1. 长稳对象核对「什么都不声明反而能过」的口子（L1）——没摸到 exe、说不出源码运行时，
   一律记 problem、默认拒绝起跑；
2. 声明的 exe 路径带空格（`D:\Program Files\WeishiFTP\WeishiFTP.exe` 正是实际安装路径）
   不再被截断（L2）；
3. 版本号正则加边界：IP `192.168.2.1` 不再抽成 `2.168.2`，也不抽「参考 2.1.28」那个（L3）；
4. waiting 的独立弱提示：不判退化、不参与日报 ok，但页面上看得见（Muse 2.1.43 尾巴 #1）。

运行：python tests/test_2145_tails.py
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2145-tails-"))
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


def load_longrun():
    spec = importlib.util.spec_from_file_location("wftp_longrun_2145",
                                                  str(ROOT / "tools" / "longrun.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lr = load_longrun()

from app import database as db  # noqa: E402
from app import dailyreport, storage  # noqa: E402

db.init_db()

# ------------------------------------------------------------------- [1]
print("\n[1] 什么都不声明反而能过的口子（Muse 2.1.44 尾巴 #1）")
plain = lr.subject_check("打包版")
check("只写「打包版」判不通过", plain["ok"] is False, str(plain.get("problems")))
check("原因写明「既没摸到 exe 也看不出源码运行时」",
      any("源码运行时" in p and "没摸到" in p for p in plain["problems"]),
      str(plain["problems"]))
check("报告行不再是含糊的「未能定位实际 exe」就放行",
      "核对不通过" in lr.subject_text(plain), lr.subject_text(plain))

empty = lr.subject_check("")
check("空声明同样判不通过", empty["ok"] is False, str(empty.get("problems")))

only_ver = lr.subject_check("exe 2.1.45")
check("只写版本、摸不到 exe 也判不通过", only_ver["ok"] is False, str(only_ver.get("problems")))

# 源码运行时要能落地：进程镜像是 python.exe，单独记 runtime_image，不参与核对
bogus = lr.subject_check("源码运行时", pid=999999)
check("探测失败（pid 不存在）也判不通过，不臆断", bogus["ok"] is False,
      str(bogus.get("problems")))
check("探测失败不抛异常，路径给空串", lr.process_image_path(999999) == "")

src2 = lr.subject_check("源码运行时", pid=os.getpid())
check("源码运行时（进程是 python）判通过", src2["ok"] is True, str(src2.get("problems")))
check("进程镜像记为 runtime_image", Path(src2["runtime_image"]).name.lower().startswith("python"),
      src2["runtime_image"])
check("报告写「源码运行时（非打包 exe）」", "源码运行时" in lr.subject_text(src2),
      lr.subject_text(src2))

# ------------------------------------------------------------------- [2]
print("\n[2] 声明的 exe 路径带空格不再被截断（Muse 2.1.44 尾巴 #2）")
tree = TMP / "Program Files" / "WeishiFTP"
tree.mkdir(parents=True, exist_ok=True)
fake = tree / "WeishiFTP.exe"
fake.write_bytes(b"fake-exe-body-2145")
fake_hash = hashlib.sha256(fake.read_bytes()).hexdigest()
fake_path = str(fake)

parsed = lr.parse_subject("exe D:\\Program Files\\WeishiFTP\\WeishiFTP.exe")
check("带空格的盘符路径整条抽出（全等）",
      parsed["exe"] == "D:\\Program Files\\WeishiFTP\\WeishiFTP.exe", parsed["exe"])
check("不再只抽出 Files\\... 这种尾巴",
      not parsed["exe"].lower().startswith("files"), parsed["exe"])

quoted = lr.parse_subject('exe "D:\\Program Files\\WeishiFTP\\WeishiFTP.exe" 2.1.45')
check("引号包裹的路径同样取全", quoted["exe"] == "D:\\Program Files\\WeishiFTP\\WeishiFTP.exe",
      quoted["exe"])

# 真存在的带空格路径：声明即核对通过（原来这条会判「路径不存在」拒绝起跑）
hit = lr.subject_check("exe %s / %s" % (fake_path, fake_hash))
check("带空格的真路径核对通过", hit["ok"] is True, str(hit.get("problems")))
check("用的是声明那条路径", hit["exe_path"] == fake_path, hit["exe_path"])
check("来源标「声明」", hit["exe_source"] == "声明", hit["exe_source"])

# 声明里先给旧路径、后给真路径：挑盘上真存在的那个
two = lr.subject_check("参考 D:\\不存在\\WeishiFTP.exe 实际 %s" % fake_path)
check("多候选时挑存在的那个", two["exe_path"] == fake_path, two["exe_path"])
check("候选清单留证据", len(two["exe_candidates"]) >= 2, str(two["exe_candidates"]))

# ------------------------------------------------------------------- [3]
print("\n[3] 版本号正则加边界（Muse 2.1.44 尾巴 #3）")
ip = lr.parse_subject("核对 192.168.2.1 上跑的 exe")
check("IP 不再被抽成版本号", ip["version"] == "", ip["version"])
two_ver = lr.parse_subject("参考 2.1.28 清单，实际 2.1.45")
check("取最后那个能独立成立的版本", two_ver["version"] == "2.1.45", two_ver["version"])
adjacent = lr.parse_subject("build 12.1.45x")
check("紧挨数字时不误抽", adjacent["version"] == "", adjacent["version"])
normal = lr.parse_subject("WeishiFTP.exe 2.1.45 / 72h")
check("正常写法照旧抽得出", normal["version"] == "2.1.45", normal["version"])

# ------------------------------------------------------------------- [4]
print("\n[4] waiting 的独立弱提示（Muse 2.1.43 尾巴 #1）")
storage.reset_scan_stats()
# waiting 占大头、但 hits+misses < 8：原来既不判退化也不给任何话
for _ in range(9):
    storage._scan_bump("requests")
    storage._scan_bump("waiting")
stats = storage.scan_stats()
check("这种情形不判退化", stats.get("degraded") is False, str(stats.get("hint")))
check("但给了一句 waiting 弱提示", bool(stats.get("note")), str(stats.get("degraded")))
check("提示写清「在等上一次扫描补完、不是缓存被清」",
      "在等上一次扫描补完" in stats.get("note", "") and "不是缓存被清" in stats.get("note", ""),
      stats.get("note"))

scan = dailyreport._capacity_scan()
check("日报能看到这句弱提示", bool(scan.get("note")), str(scan.get("note")))
check("这种情形日报不判退化、hint 为空",
      scan.get("degraded") is False and not (scan.get("hint") or ""),
      "%s / %s" % (scan.get("degraded"), scan.get("hint")))
# 2.1.48（Muse 派活 3）：原来只查 hint 里有没有字面量 "note"，等于没查。
# 现在真去看日报成品：弱提示必须在 notes 里、绝不能进 warnings，也不改变 ok。
rep = dailyreport.collect()
check("弱提示真进日报 notes", "在等上一次扫描补完" in "".join(rep.get("notes") or []),
      "".join(rep.get("notes") or [])[:80])
check("弱提示真没进日报 warnings",
      "在等上一次扫描补完" not in "".join(rep.get("warnings") or []),
      "".join(rep.get("warnings") or [])[:80])
check("日报 ok 仍按「有没有 warnings」判，弱提示不改 ok",
      bool(rep.get("ok")) == (not (rep.get("warnings") or [])),
      "%s / %s" % (rep.get("ok"), rep.get("warnings")))

storage.reset_scan_stats()
for _ in range(5):
    storage._scan_bump("requests")
    storage._scan_bump("hits")
for _ in range(3):
    storage._scan_bump("requests")
    storage._scan_bump("waiting")
stats2 = storage.scan_stats()
check("waiting 不占大头时不给弱提示", stats2.get("note") == "", stats2.get("note"))

storage.reset_scan_stats()
storage._scan_bump("requests")
storage._scan_bump("errors")
storage._scan_bump("waiting")
stats3 = storage.scan_stats()
check("已判退化时不再另说弱提示（hint 已经说了）",
      stats3.get("degraded") is True and stats3.get("note") == "",
      "%s / %s" % (stats3.get("degraded"), stats3.get("note")))

print("\n== 2.1.45 尾巴收口自测：通过 %d 项，失败 %d 项 ==" % (PASS, FAIL))
if FAIL:
    raise SystemExit(1)
