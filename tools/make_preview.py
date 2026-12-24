"""生成管理台静态预览图（用于交付展示，不进入安装包）。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
TEST_DATA = BASE / "tests" / "testenv" / "data"
os.environ["SFTP_DATA_DIR"] = str(TEST_DATA)
sys.path.insert(0, str(BASE))

from app.runtime import Runtime  # noqa: E402

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
OUT = BASE / "preview"


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)

    runtime = Runtime()
    started, message = runtime.start_sftp()
    print(f"SFTP preview start: {started} {message}")
    admin_pwd = ""
    pw_file = TEST_DATA / "管理员初始密码.txt"
    for line in pw_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("初始密码："):
            admin_pwd = line.split("：", 1)[1].strip()

    client = runtime.app.test_client()
    login_page = client.get("/login")
    token = re.search(rb'name="_csrf" value="([^"]+)"', login_page.data).group(1).decode()
    rv = client.post("/login", data={"username": "admin", "password": admin_pwd,
                                    "_csrf": token}, follow_redirects=False)
    assert rv.status_code == 302, rv.status_code

    css = (BASE / "app" / "static" / "style.css").read_text(encoding="utf-8")
    pages = {
        "dashboard": "/",
        "users": "/users",
        "groups": "/groups",
        "logs": "/logs",
        "settings": "/settings",
        "browse": "/browse?pick=1&path=E%3A%5C",
    }
    for name, path in pages.items():
        rv = client.get(path)
        html = rv.data.decode("utf-8")
        html = re.sub(r'<link rel="stylesheet"[^>]*>', f"<style>{css}</style>", html)
        html = re.sub(r'<script src="[^"]*app.js"></script>', "", html)
        (OUT / f"{name}.html").write_text(html, encoding="utf-8")
        print(f"HTML {name}: {rv.status_code} {len(html)} bytes")

    for name in pages:
        png = OUT / f"{name}.png"
        subprocess.run([
            CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
            "--hide-scrollbars", "--force-device-scale-factor=1",
            "--window-size=1440,1500",
            f"--screenshot={png}",
            (OUT / f"{name}.html").as_uri(),
        ], timeout=90, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"PNG {png.name}: {png.stat().st_size} bytes")
    runtime.stop_sftp()
    return 0


if __name__ == "__main__":
    sys.exit(main())
