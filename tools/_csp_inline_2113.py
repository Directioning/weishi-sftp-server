# -*- coding: utf-8 -*-
"""2.1.13：把 6 处内联 <script> 搬到 static/*.js（CSP script-src 'self' 下内联脚本一律不执行）。

1. base.html 第八行附近的主题引导脚本 -> static/theme-boot.js（留在 head，保证首屏前执行）
2. base.html 底部的窄屏抽屉脚本 -> static/nav-drawer.js
3. dashboard.html 的实时传输轮询 -> static/dashboard-transfer-live.js
4. logs.html 的归档进度 -> static/logs-archive.js（URL 改用 data 属性）
5. user_form.html -> static/user-form.js
6. users.html -> static/users-bulk.js
"""
from pathlib import Path
import re

ROOT = Path(r"D:\SFTP\weishi-sftp-server")
TPL = ROOT / "app" / "templates"
STATIC = ROOT / "app" / "static"

JOBS = [
    ("base.html", 8, "theme-boot.js"),
    ("base.html", 232, "nav-drawer.js"),
    ("dashboard.html", 632, "dashboard-transfer-live.js"),
    ("logs.html", 134, "logs-archive.js"),
    ("user_form.html", 291, "user-form.js"),
    ("users.html", 182, "users-bulk.js"),
]

report = []
by_file = {}
for name, start, js_name in JOBS:
    by_file.setdefault(name, []).append((start, js_name))

for name, jobs in by_file.items():
    path = TPL / name
    lines = path.read_text(encoding="utf-8").split("\n")
    # 从后往前替换，避免行号漂移
    for start, js_name in sorted(jobs, reverse=True):
        idx = start - 1
        assert lines[idx].strip() == "<script>", (name, start, lines[idx])
        end = idx
        while "</script>" not in lines[end]:
            end += 1
        body = lines[idx + 1:end]
        code = "\n".join(body).rstrip() + "\n"
        if "{{" in code:
            code = code.replace("'{{ url_for(\"logs_archive_status\") }}'", "box.dataset.statusUrl")
            code = code.replace("'{{ url_for('logs_archive_status') }}'", "box.dataset.statusUrl")
            assert "{{" not in code, (name, "还有模板变量未处理")
        indent = "  " if js_name == "theme-boot.js" else ""
        (STATIC / js_name).write_text(code, encoding="utf-8")
        if js_name == "theme-boot.js":
            repl = ['  <script src="{{ url_for(\'static\', filename=\'theme-boot.js\') }}?v={{ APP_VERSION }}"></script>']
        else:
            repl = ["<script src=\"{{ url_for('static', filename='%s') }}?v={{ APP_VERSION }}\"></script>" % js_name]
        lines[idx:end + 1] = repl
        report.append("%s -> static/%s（原 %d-%d 行，%d 行代码）" % (name, js_name, start, end + 1, len(body)))
    path.write_text("\n".join(lines), encoding="utf-8")

print("\n".join(report))

# logs.html：给 #archive-progress 加 data-status-url
lp = TPL / "logs.html"
lt = lp.read_text(encoding="utf-8")
if "data-status-url" not in lt:
    m = re.search(r'<[^>]*id="archive-progress"[^>]*>', lt)
    if m:
        tag = m.group(0)
        new = tag[:-1] + " data-status-url=\"{{ url_for('logs_archive_status') }}\">"
        lt = lt.replace(tag, new, 1)
        lp.write_text(lt, encoding="utf-8")
        print("logs.html：#archive-progress 已加 data-status-url")
    else:
        print("logs.html：没找到 archive-progress 容器")

# 校验：模板里不应再有内联 script
left = []
for f in TPL.glob("*.html"):
    for i, line in enumerate(f.read_text(encoding="utf-8").split("\n"), 1):
        if re.search(r"<script(?![^>]*src=)", line):
            left.append("%s:%d" % (f.name, i))
print("剩余内联 script：", left or "无")
