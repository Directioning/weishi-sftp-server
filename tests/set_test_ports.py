import sqlite3
from pathlib import Path

p = Path("tests/verify140/sftp.db")
c = sqlite3.connect(p)
for key, value in {
    "web_port": "18082",
    "sftp_port": "51269",
    "sftp_host": "127.0.0.1",
    "web_host": "127.0.0.1",
}.items():
    c.execute("UPDATE settings SET value=? WHERE key=?", (value, key))
c.commit()
print(c.execute("SELECT key,value FROM settings WHERE key IN ('web_port','sftp_port','web_host','sftp_host')").fetchall())
