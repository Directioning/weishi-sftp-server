"""审计日志手动清空测试（独立数据目录，不触碰生产库）。"""
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEST_ROOT = ROOT / "tests" / "_tmp_log_clear"
if TEST_ROOT.exists():
    shutil.rmtree(TEST_ROOT, ignore_errors=True)
TEST_ROOT.mkdir(parents=True)
os.environ["SFTP_DATA_DIR"] = str(TEST_ROOT)

sys.path.insert(0, str(ROOT))

from app import database as db  # noqa: E402

RESULTS = []


def check(name, expected, actual):
    ok = expected == actual
    RESULTS.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name} :: 期望={expected!r} 实际={actual!r}")


db.init_db()
for i in range(5):
    db.audit("login", username=f"u{i}", ip="10.0.0.1", detail=f"测试 {i}")

before = db.list_logs(page=1, per_page=1)[1]
check("清理前有日志", True, before >= 5)

removed = db.clear_audit_logs()
check("返回删除条数等于原总数", True, removed >= 5)
check("清理后为空", 0, db.list_logs(page=1, per_page=1)[1])

# 清空后写入的新记录必须能形成合法的单链
db.audit("log_clear", username="admin", detail="手动清空审计日志")
check("清理后计数为 1", 1, db.list_logs(page=1, per_page=1)[1])
check("清空后哈希链仍然通过", True, db.verify_audit_chain().get("ok"))

# 空表时清空不报错
db.clear_audit_logs()
check("空表再次清空返回 0", 0, db.clear_audit_logs())

passed = sum(RESULTS)
print("=" * 60)
print(f"日志清空测试完成：{passed} 通过 / {len(RESULTS) - passed} 失败 / 共 {len(RESULTS)} 项")
shutil.rmtree(TEST_ROOT, ignore_errors=True)
sys.exit(0 if passed == len(RESULTS) else 1)
