# -*- coding: utf-8 -*-
"""把当前管理台的路由表（rule / endpoint / methods）导出为 JSON 快照。

重构（拆分 web.py）前后各跑一次，比对两份快照，确保对外 URL 与 endpoint 完全不变。
用法：python tools/dump_urlmap.py <输出 json>
"""
import json
import os
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfptmap-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402


class _NoSFTP:
    def status(self):
        return {"running": False, "host": "127.0.0.1", "port": 2222,
                "fingerprint": "-", "sessions": 0}

    def is_running(self):
        return False

    def online_sessions(self):
        return []

    def kick_session(self, sid):
        return False

    def kick_user(self, username):
        return 0


def main(out_path):
    if not db.get_admin("admin"):
        db.create_admin("admin", "AdminPass12345", "管理员")
    app = create_app(_NoSFTP(),
                     LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="sftp"),
                     LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
    rows = []
    for rule in app.url_map.iter_rules():
        rows.append({
            "rule": str(rule),
            "endpoint": rule.endpoint,
            "methods": sorted(m for m in rule.methods if m not in ("HEAD", "OPTIONS")),
            "defaults": sorted((rule.defaults or {}).keys()),
        })
    rows.sort(key=lambda r: (r["rule"], r["endpoint"]))
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"count": len(rows), "rules": rows}, f, ensure_ascii=False, indent=1)
    print("routes:", len(rows), "->", out_path)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(BASE, "tools", "urlmap.json"))
