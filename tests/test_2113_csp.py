# -*- coding: utf-8 -*-
"""2.1.13 回归：CSP 内联脚本外移、/metrics 只认回环与请求头令牌、加密头去掉冗余摘要。

背景：CSP 是 `script-src 'self'` 且没有 unsafe-inline/nonce/hash，按规范模板里的
内联 <script> 一律不执行——也就是说 2.1.12 之前主题引导、窄屏抽屉、总览实时传输、
日志归档进度、账号批量操作、账号表单联动这六处脚本在实际浏览器里是死的。

覆盖：
- 所有模板里不再有内联 <script>；
- 六个外置脚本都存在、非空、带关键标识；
- 主题引导脚本放在 head 且早于样式表（首屏前执行，避免闪白）；
- 日志归档进度改用 data-status-url，脚本里不再拼模板变量；
- /metrics：回环无令牌放行、非回环无令牌拒绝、带头令牌放行、?token= 不再放行、错令牌拒绝；
- 加密头不再有 plain_sha256，但加解密与篡改检测仍然有效。

运行：python tests/test_2113_csp.py
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import time
from pathlib import Path

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t2113_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = Path(DATA)
config.ensure_dirs()

from app import backupcrypto, database as db  # noqa: E402

db.init_db()

PASS = 0
FAIL = 0
TPL = os.path.join(BASE, "app", "templates")
STATIC = os.path.join(BASE, "app", "static")


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


INLINE_RE = re.compile(r"<script(?![^>]*\bsrc=)")

# ================= 一、模板里没有内联脚本 =================
bad = []
for name in sorted(os.listdir(TPL)):
    if not name.endswith(".html"):
        continue
    text = read(os.path.join(TPL, name))
    if INLINE_RE.search(text):
        bad.append(name)
ok("模板里没有内联 <script>", not bad, bad)

# ================= 二、六个外置脚本存在且有内容 =================
EXPECT = {
    "theme-boot.js": "weishi-theme",
    "nav-drawer.js": "nav-open",
    "dashboard-transfer-live.js": "transfer",
    "logs-archive.js": "archive",
    "users-bulk.js": "batch-all",
    "user-form.js": "pubkey_only",
}
missing = []
empty = []
for fn, marker in EXPECT.items():
    path = os.path.join(STATIC, fn)
    if not os.path.exists(path):
        missing.append(fn)
        continue
    body = read(path)
    if len(body.strip()) < 80:
        empty.append(fn)
    ok("%s 带关键标识" % fn, marker.lower() in body.lower(), marker)
ok("外置脚本齐全", not missing, missing)
ok("外置脚本非空", not empty, empty)

# ================= 三、主题引导在 head 且早于样式表 =================
base = read(os.path.join(TPL, "base.html"))
i_boot = base.find("theme-boot.js")
i_css = base.find("style.css")
ok("主题脚本在 base.html 里", i_boot > 0)
ok("主题脚本在样式表之前（首屏前执行）", 0 < i_boot < i_css, (i_boot, i_css))
ok("head 里没有内联主题代码", "localStorage.getItem(\"weishi-theme\")" not in base)

# ================= 四、日志归档进度走 data 属性 =================
logs_tpl = read(os.path.join(TPL, "logs.html"))
logs_js = read(os.path.join(STATIC, "logs-archive.js"))
ok("logs.html 容器带 data-status-url", "data-status-url" in logs_tpl)
ok("logs-archive.js 读 dataset.statusUrl", "dataset.statusUrl" in logs_js)
ok("logs-archive.js 不含模板变量", "{{" not in logs_js)

# ================= 五、CSP 头本身 =================
factory_src = read(os.path.join(BASE, "app", "web", "factory.py"))
ok("CSP 仍是 script-src 'self'", "script-src 'self'" in factory_src)
script_dir = ""
for part in factory_src.split(";"):
    if "script-src" in part:
        script_dir += part
ok("script-src 里没有 unsafe-inline（style-src 保留是另一回事）",
   script_dir.strip() != "" and "unsafe-inline" not in script_dir, script_dir.strip())
ok("CSP 是正式响应头而非 Report-Only", "Content-Security-Policy" in factory_src
   and "Content-Security-Policy-Report-Only" not in factory_src)

# ================= 六、/metrics 口径 =================
from app import runtime as runtime_mod  # noqa: E402
from app.security import LoginGuard  # noqa: E402
from app.web.factory import create_app  # noqa: E402


class FakeSFTP(object):
    """最小 SFTP 门面：只回答 create_app 需要的那几个属性。"""

    running = True
    host = "127.0.0.1"
    port = 2222
    host_key_fingerprint = "SHA256:test"

    def status(self):
        return {"running": True, "connections": 0, "sessions": 0}


db.set_settings({"metrics_token": ""})
app = create_app(FakeSFTP(), LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                 LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
app.config["TESTING"] = True
client = app.test_client()

resp = client.get("/metrics")
ok("回环地址无令牌可拉", resp.status_code == 200, resp.status_code)
ok("返回 Prometheus 文本", resp.get_data(as_text=True).startswith("# HELP"), "")

# 伪造一个来自局域网的请求（Flask 测试客户端走 environ，service 里读的是 remote_addr）
lan = client.get("/metrics", environ_overrides={"REMOTE_ADDR": "10.0.0.66"})
ok("非回环无令牌被拒", lan.status_code == 403, lan.status_code)
ok("拒绝时给出提示", "token" in lan.get_data(as_text=True).lower(), lan.get_data(as_text=True)[:40])

db.set_settings({"metrics_token": "s3cr3t-token"})
ok("配了令牌后回环也要令牌", client.get("/metrics").status_code == 403)
lan_ok = client.get("/metrics", environ_overrides={"REMOTE_ADDR": "10.0.0.66"},
                    headers={"X-Metrics-Token": "s3cr3t-token"})
ok("非回环 + 请求头令牌放行", lan_ok.status_code == 200, lan_ok.status_code)
bearer = client.get("/metrics", environ_overrides={"REMOTE_ADDR": "10.0.0.66"},
                    headers={"Authorization": "Bearer s3cr3t-token"})
ok("Authorization: Bearer 同样放行", bearer.status_code == 200, bearer.status_code)
ok("?token= 不再放行（避免令牌进代理日志）",
   client.get("/metrics?token=s3cr3t-token",
              environ_overrides={"REMOTE_ADDR": "10.0.0.66"}).status_code == 403)
ok("错令牌被拒",
   client.get("/metrics", environ_overrides={"REMOTE_ADDR": "10.0.0.66"},
              headers={"X-Metrics-Token": "wrong"}).status_code == 403)
ok("空令牌值不被当成放行",
   client.get("/metrics", environ_overrides={"REMOTE_ADDR": "10.0.0.66"},
              headers={"X-Metrics-Token": ""}).status_code == 403)
db.set_settings({"metrics_token": ""})

# ================= 七、加密头去掉冗余摘要 =================
plain = b"PK\x03\x04" + os.urandom(3000)
blob = backupcrypto.encrypt_blob(plain, "Passw0rd!234")
header = backupcrypto.read_header(blob)
ok("加密头不含 plain_sha256", "plain_sha256" not in header, sorted(header.keys()))
ok("2.1.14 起明文头也不再写 plain_size", "plain_size" not in header, sorted(header.keys()))
ok("加密头标明信封模式", header.get("mode") == "passphrase" and "dek" in header)
ok("去掉摘要后仍能正确解密", backupcrypto.decrypt_blob(blob, "Passw0rd!234") == plain)
try:
    backupcrypto.decrypt_blob(blob, "wrong-pass-1")
    ok("错口令仍被拒", False)
except backupcrypto.BackupCryptoError:
    ok("错口令仍被拒", True)
tampered = bytearray(blob)
tampered[-20] ^= 0x01
try:
    backupcrypto.decrypt_blob(bytes(tampered), "Passw0rd!234")
    ok("篡改仍被 GCM 标签拦下", False)
except backupcrypto.BackupCryptoError:
    ok("篡改仍被 GCM 标签拦下", True)

print("\n== 2.1.13 CSP 与探针收口测试：通过 %d 项，失败 %d 项 ==" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
