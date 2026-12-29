# -*- coding: utf-8 -*-
"""2.1.28 回归：大目录体验（扫描进度可见 + 慢目录给建议，不动扫描算法）。

口径钉住三件事：
1. **扫描算法没改**：还是 os.walk + getsize + 5 秒预算 + 后台补全；`_scan` 的返回值签名不变。
2. **进度看得见**：扫描过程中 `_progress` 有已扫目录/文件/字节/秒数，`scan_status()` 只读快照能拿到；
   扫完 `running=False`、`complete=True`、`seconds` 是真实耗时。
3. **提示只在「大/慢」时出现**：文件数 ≥ BIG_FILES(2 万) 或单次 ≥ SLOW_SECONDS(5 秒) 才给一句可执行建议；
   扫描中给「已扫 N 个文件 / M 个目录 / 已用 X 秒」；其余情况返回空串（不刷无关提示）。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DATA = tempfile.mkdtemp(prefix="sfpt2128-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import storage  # noqa: E402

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


def _tree(root: Path, count: int, shards: int = 20) -> int:
    made = 0
    for i in range(count):
        folder = root / ("d%02d" % (i % shards))
        if i < shards:
            folder.mkdir(parents=True, exist_ok=True)
        (folder / ("f%05d.bin" % i)).write_bytes(b"")
        made += 1
    return made


def case_full_scan():
    print("\n[1] 全量扫描：进度与时长可读，返回值不变")
    root = Path(DATA) / "full"
    made = _tree(root, 300)
    storage.reset_for_tests()
    total, complete = storage._scan(str(root), 0.0)
    st = storage.scan_status(str(root))
    ok("_scan 仍返回 (字节, 是否扫完)", isinstance(total, int) and complete is True, (total, complete))
    ok("扫到文件数与磁盘一致", st.get("files") == made, (st.get("files"), made))
    ok("扫到目录数正确（20 个子目录 + 根）", st.get("dirs") == 21, st.get("dirs"))
    ok("扫完 running=False / complete=True",
       st.get("running") is False and st.get("complete") is True, st)
    ok("记录真实耗时 seconds>0", float(st.get("seconds") or 0) > 0, st.get("seconds"))
    ok("300 个文件不判慢、不提示", st.get("slow") is False and st.get("hint") == "", st)


def case_budget_scan():
    print("\n[2] 5 秒预算：扫不完时进度就是「已扫到哪」")
    root = Path(DATA) / "budget"
    _tree(root, 2000)
    storage.reset_for_tests()
    total, complete = storage._scan(str(root), 0.0001)   # 极小预算，必然扫不完
    st = storage.scan_status(str(root))
    ok("预算内扫不完 → complete=False", complete is False, complete)
    ok("扫不完时 running=True（后台还会补全）", st.get("running") is True, st)
    ok("扫不完时已扫文件数 > 0 且 < 总数",
       0 < int(st.get("files") or 0) < 2000, st.get("files"))
    ok("扫描中提示含「已扫」与秒数",
       "已扫" in (st.get("hint") or "") and "秒" in (st.get("hint") or ""), st.get("hint"))


def case_unknown():
    print("\n[3] 没扫过的目录：不冒充有数据")
    st = storage.scan_status(str(Path(DATA) / "never-scanned"))
    ok("known=False", st.get("known") is False, st)
    ok("hint 为空", st.get("hint") == "", st.get("hint"))
    ok("files / dirs 为 0", st.get("files") == 0 and st.get("dirs") == 0, st)
    ok("空 root 也能查（不报错）", storage.scan_status("").get("files") == 0)


def case_hint():
    print("\n[4] 提示只在「大/慢」时出现")
    ok("阈值写死：2 万文件 / 5 秒",
       storage.BIG_FILES == 20000 and storage.SLOW_SECONDS == 5.0,
       (storage.BIG_FILES, storage.SLOW_SECONDS))
    ok("19,999 个文件 + 1 秒 → 不提示", storage.bigdir_hint(19999, 1.0) == "")
    hint = storage.bigdir_hint(20000, 2.0)
    ok("20,000 个文件 → 给建议且含拆组/清理",
       "20,000" in hint and ("拆到不同账号组" in hint or "清理" in hint), hint)
    hint2 = storage.bigdir_hint(50, 6.0)
    ok("只有慢（6 秒）也给建议", "6.0 秒" in hint2 and "建议" in hint2, hint2)
    hint3 = storage.bigdir_hint(5000, 0.3, running=True, dirs=12)
    ok("扫描中提示带目录数与已用秒数",
       "5,000" in hint3 and "12" in hint3 and "0 秒" in hint3, hint3)
    ok("扫描中优先报进度（不判慢）", "正在统计" in hint3, hint3)


def case_docs():
    print("\n[5] 实测数据与文档")
    doc = BASE / "docs" / "BIGDIR-2.1.28.md"
    ok("docs/BIGDIR-2.1.28.md 存在", doc.is_file(), str(doc))
    text = doc.read_text(encoding="utf-8") if doc.is_file() else ""
    ok("实测覆盖 2 万与 10 万两档", "2 万" in text and "10 万" in text, text[:120])
    ok("写明 20 万不作为真实场景", "20 万" in text and "不作为" in text, "")
    tool = BASE / "tools" / "bigdir_probe.py"
    ok("实测脚本 tools/bigdir_probe.py 存在", tool.is_file(), str(tool))


def case_wiring():
    print("\n[6] 页面接线（账号组页显示这句提示）")
    tpl = (BASE / "app" / "templates" / "groups.html").read_text(encoding="utf-8")
    ok("groups.html 渲染 scan.hint", "g.scan.hint" in tpl and "data-scan-hint" in tpl, "")
    route = (BASE / "app" / "web" / "routes" / "groups.py").read_text(encoding="utf-8")
    ok("groups 路由调 storage.scan_status（不触发扫描）",
       "storage.scan_status(" in route and "storage.usage(" not in route.split("/groups")[1][:600],
       "")
    ok("进度读取失败不拖垮列表页", "except Exception" in route)


def main():
    case_full_scan()
    case_budget_scan()
    case_unknown()
    case_hint()
    case_docs()
    case_wiring()
    print("\n=== 通过 %d 项，失败 %d 项 ===" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
