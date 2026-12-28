# -*- coding: utf-8 -*-
"""临时探针：列出表名与回收站字段。"""
import os
import sys

sys.path.insert(0, r"D:\SFTP\weishi-sftp-server")
from app import database as d  # noqa: E402

d.init_db()
with d.connect() as con:
    names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    print(sorted(names))
    for t in ("recycle_items", "version_snapshots", "pending_uploads"):
        if t in names:
            cols = [r[1] for r in con.execute("PRAGMA table_info(%s)" % t)]
            print(t, cols)
