# -*- coding: utf-8 -*-
"""临时探针：看 _check_login 的真实返回。"""
import os
import sys

repo = r"D:\SFTP\weishi-sftp-server"
sys.path.insert(0, repo)
os.environ["SFTP_DATA_DIR"] = os.path.join(repo, ".ci_data", "probe214")
from app import config  # noqa: E402

config.DATA_DIR = config.Path(os.environ["SFTP_DATA_DIR"])
from app import database as db, upgrade  # noqa: E402

sql = ("SELECT COUNT(*) AS n, SUM(CASE WHEN TRIM(COALESCE(password_hash, '')) != '' "
       "THEN 1 ELSE 0 END) AS usable FROM admins")
with db.connect() as con:
    print(dict(con.execute(sql).fetchone()))
print(upgrade._check_login())
