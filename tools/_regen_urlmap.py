# -*- coding: utf-8 -*-
"""重新生成 tests/data/urlmap_1917.json（#58 路由快照），供新增路由后使用。"""
import io
import json
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app import database as db  # noqa: E402
db.init_db()

from app.sftp_server import SFTPServerApp  # noqa: E402
from app.security import LoginGuard  # noqa: E402
from app.web.factory import create_app  # noqa: E402

sftp_app = SFTPServerApp(LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10))
app = create_app(sftp_app, LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10),
                 LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
rules = []
for rule in app.url_map.iter_rules():
    if rule.endpoint.startswith("_selftest"):
        continue
    rules.append({"endpoint": rule.endpoint, "rule": str(rule),
                  "methods": sorted(m for m in rule.methods
                                    if m not in ("HEAD", "OPTIONS"))})
rules.sort(key=lambda r: (r["rule"], r["endpoint"]))
path = os.path.join(BASE, "tests", "data", "urlmap_1917.json")
with io.open(path, "w", encoding="utf-8", newline="") as fh:
    fh.write(json.dumps({"count": len(rules), "rules": rules},
                        ensure_ascii=False, indent=2) + "\n")
print("rules", len(rules), "->", path)
