"""1.9.17 回归测试：管理台可用性（审查意见 #51 - #57）。

覆盖：
- #51 手机 / 平板布局：侧栏抽屉、遮罩、窄屏样式表存在
- #52 表格自定义列 / 排序 / 列宽：列表页表格带 data-table-tools，脚本与样式齐全
- #53 保存常用筛选条件：筛选表单带 data-filter-preset
- #54 全局账号快速搜索：/api/quick-search 命中账号 / 账号组 / 页面，未登录被拒
- #55 保存配置说明是否需要重启：保存摘要与需重启服务清单
- #56 配置项中文解释与推荐值：每个表单字段都有说明，页面渲染出对照表
- #57 统一提示：flash 分类统一映射为 success / error / warning / info，失败不自动消失

运行：python tests/test_1917_ui.py
"""
import io
import os
import re
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt1917-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import settings_meta  # noqa: E402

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


def read(name, kind="tpl"):
    root = TPL if kind == "tpl" else STATIC
    return io.open(os.path.join(root, name), encoding="utf-8").read()


def main():
    # ================= 静态资源与模板 =================
    base = read("base.html")
    ok("#51 侧栏抽屉按钮", 'id="navToggle"' in base and "nav-toggle" in base)
    ok("#51 抽屉遮罩", 'id="navBackdrop"' in base and "nav-backdrop" in base)
    ok("#51 抽屉开关脚本（2.1.13 起外置到 static/nav-drawer.js）",
       "nav-drawer.js" in base and "nav-open" in read("nav-drawer.js", "static"))
    ok("#51 视口声明", 'name="viewport"' in base)

    css = read("style.css", "static")
    ok("#51 窄屏媒体查询", "@media (max-width:860px)" in css and "@media (max-width:560px)" in css)
    ok("#51 手机表格可横向滚动", "overflow-x:auto" in css)
    ok("#51 触屏隐藏列宽手柄", "@media (hover:none)" in css)

    ok("#52 表格工具脚本可访问", os.path.isfile(os.path.join(STATIC, "table-tools.js")))
    tools = read("table-tools.js", "static")
    ok("#52 列显隐", "applyHidden" in tools and "列设置" in tools)
    ok("#52 表头点击排序", "applySort" in tools and "sorted-asc" in tools)
    ok("#52 拖动列宽", "col-resizer" in tools and "mousedown" in tools)
    ok("#52 偏好本地持久化", "localStorage" in tools and "weishi:table:" in tools)
    ok("#52 表头脚本含数值与日期比较", "cellNumber" in tools and "cellDate" in tools)

    ok("#53 筛选预设脚本可访问", os.path.isfile(os.path.join(STATIC, "filter-presets.js")))
    presets = read("filter-presets.js", "static")
    ok("#53 保存当前筛选", "保存当前筛选" in presets and "weishi:filters:" in presets)
    ok("#53 应用与删除", "preset-apply" in presets and "preset-remove" in presets)

    ok("#54 顶部搜索框", 'data-quick-search' in base and 'id="quickSearch"' in base)
    ok("#54 搜索脚本可访问", os.path.isfile(os.path.join(STATIC, "quick-search.js")))
    quick = read("quick-search.js", "static")
    ok("#54 快捷键 Ctrl+K", "ctrlKey" in quick and 'toLowerCase() === "k"' in quick)
    ok("#54 上下键与回车", "ArrowDown" in quick and "Enter" in quick)

    ok("#57 提示脚本可访问", os.path.isfile(os.path.join(STATIC, "toast.js")))
    toast = read("toast.js", "static")
    ok("#57 四类提示", all(k in toast for k in ("success", "error", "warning", "info")))
    ok("#57 失败不自动消失", "error: 0" in toast)
    ok("#57 成功自动消失", "success: 4000" in toast)
    ok("#57 页面提示容器", 'id="toasts"' in base and "toast-stack" in base)
    ok("#57 提示分类映射", "{'ok': 'success'" in base and "'error': 'error'" in base
       and "'warning': 'warning'" in base)
    ok("#57 脚本已挂载", all(name in base for name in
                          ("toast.js", "table-tools.js", "filter-presets.js", "quick-search.js")))
    ok("#57 旧 alert 直出已移除", 'class="alert alert-' not in base)

    users_tpl = read("users.html")
    logs_tpl = read("logs.html")
    ok("#52 账号表挂表格工具", 'data-table-tools="users-1"' in users_tpl)
    ok("#52 审计表挂表格工具", 'data-table-tools="logs-1"' in logs_tpl)
    ok("#52 账号组表挂表格工具", 'data-table-tools="groups-1"' in read("groups.html"))
    ok("#53 账号筛选可保存", 'data-filter-preset="users"' in users_tpl)
    ok("#53 日志筛选可保存", 'data-filter-preset="logs"' in logs_tpl)

    # ================= #56 配置项元数据 =================
    ok("#56 元数据条数充足", len(settings_meta.ITEMS) >= 70, len(settings_meta.ITEMS))
    ok("#56 每条都有说明", all(item["hint"].strip() for item in settings_meta.ITEMS))
    ok("#56 每条都有推荐值", all(item["recommend"].strip() for item in settings_meta.ITEMS))
    ok("#56 生效方式合法",
       all(item["effect"] in settings_meta.EFFECT_LABELS for item in settings_meta.ITEMS))
    ok("#56 字段不重复",
       len({item["key"] for item in settings_meta.ITEMS}) == len(settings_meta.ITEMS))
    ok("#56 分组非空", len(settings_meta.GROUPS) >= 8, len(settings_meta.GROUPS))

    settings_tpl = read("settings.html")
    form_html = settings_tpl.split("</form>")[0]
    fields = []
    for name in re.findall(r'name="([a-zA-Z0-9_]+)"', form_html):
        if name not in fields:
            fields.append(name)
    skip = {"_csrf", "restart_sftp"}
    undocumented = [n for n in fields if n not in settings_meta.ITEMS_BY_KEY and n not in skip]
    ok("#56 每个表单字段都有说明", not undocumented, undocumented)

    reviewed = [k for k in settings_meta.ITEMS_BY_KEY if k not in fields]
    ok("#56 说明表没有多余字段", not reviewed, reviewed)

    ok("#56 页面渲染对照表", "配置项说明与推荐值" in settings_tpl and "settings_meta.grouped()" in settings_tpl)
    ok("#56 页面显示推荐值列", "ref-recommend" in settings_tpl)
    ok("#56 页面显示生效方式列", "ref-effect" in settings_tpl and "fx(item.effect)" in settings_tpl)
    ok("#55 卡片头标注需重启", "改地址 / 端口需重启本服务" in settings_tpl
       and "改端口 / 被动段需重启 FTP" in settings_tpl)

    # ================= #55 变更摘要 =================
    ok("#55 无变化不提示", settings_meta.describe_changes({"a": "1"}, {"a": "1"}) == "")
    old = {"sftp_port": "2222", "min_password_len": "8", "web_port": "8080"}
    new = {"sftp_port": "2200", "min_password_len": "10", "web_port": "8080"}
    changed = settings_meta.changed_keys(old, new)
    ok("#55 只统计已登记字段", set(changed) == {"sftp_port", "min_password_len"}, changed)
    summary = settings_meta.summarize(old, new)
    ok("#55 按生效方式分组", len(summary) == 2, [s["label"] for s in summary])
    ok("#55 需重启项标注服务", any(s["effect"] == "sftp" for s in summary))
    ok("#55 立即生效项标注", any(s["effect"] == "live" for s in summary))
    ok("#55 重启目标去重保序", settings_meta.restart_targets(old, new) == ["sftp"])
    note = settings_meta.describe_changes(old, new)
    ok("#55 摘要含修改条数", "本次共修改 2 项配置" in note, note)
    ok("#55 摘要含需重启提醒", "需重启" in note and "SFTP" in note, note)
    ok("#55 只改即时项时不提重启",
       "无需重启" in settings_meta.describe_changes({"min_password_len": "8"},
                                                {"min_password_len": "12"}))
    ok("#55 未登记字段被忽略",
       settings_meta.describe_changes({"unknown_key": "1"}, {"unknown_key": "2"}) == "")
    ok("#55 空值变化也算改动",
       settings_meta.changed_keys({"ftp_masquerade_address": ""},
                                  {"ftp_masquerade_address": "1.2.3.4"}) == ["ftp_masquerade_address"])
    ok("#55 生效方式中文", settings_meta.effect_label("sftp") == "需重启 SFTP 服务")
    ok("#55 未知生效方式兜底", settings_meta.effect_label("zzz") == "保存即生效")
    ok("#56 explain 含推荐值", "推荐值" in settings_meta.explain("sftp_port"))
    ok("#56 explain 未知字段返回空", settings_meta.explain("nope") == "")

    # ================= 管理台渲染与接口 =================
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

    db.update_admin_password("admin", hash_password("AdminPass12345"))
    app = create_app(_NoSFTP(), LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="sftp"),
                     LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
    app.config["TESTING"] = True
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    client.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": csrf})
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")

    # 准备一个账号组与两个账号，用于搜索
    root = db.create_group(name="财务组", root_dir=os.path.join(DATA, "finance"),
                           permissions=7, quota_mb=1024, description="测试用")
    for name in ("zhangsan", "lisi"):
        db.create_user(username=name, password_hash=hash_password("UserPass12345"),
                       group_id=root, perm_mode="custom", permissions=7, enabled=1,
                       ip_allowlist="", max_sessions=0, note="测试账号")

    resp = client.get("/settings")
    body = resp.get_data(as_text=True)
    ok("设置页 200", resp.status_code == 200, resp.status_code)
    ok("#56 设置页渲染对照表", "配置项说明与推荐值" in body)
    ok("#56 对照表有配置项说明", "SFTP 对外端口" in body and "推荐值" in body)
    ok("#55 设置页渲染重启徽标", "需重启 SFTP 服务" in body)
    ok("#57 设置页有提示容器", 'id="toasts"' in body)
    ok("#54 设置页有搜索框", 'data-quick-search' in body)
    ok("#51 设置页有抽屉按钮", 'id="navToggle"' in body)

    resp = client.get("/users")
    body = resp.get_data(as_text=True)
    ok("账号页 200", resp.status_code == 200, resp.status_code)
    ok("#52 账号页表格带工具属性", 'data-table-tools="users-1"' in body)
    ok("#53 账号页筛选带预设属性", 'data-filter-preset="users"' in body)
    ok("#54 zhangsan 出现在账号列表", "zhangsan" in body)

    # ---------- 保存设置：变更摘要 ----------
    values = db.get_settings()
    form = dict(values)
    form["_csrf"] = csrf
    form["sftp_port"] = str(int(values.get("sftp_port") or 2222) + 1)
    form["min_password_len"] = "9"
    resp = client.post("/settings", data=form, follow_redirects=True)
    body = resp.get_data(as_text=True)
    ok("#55 保存后 200", resp.status_code == 200, resp.status_code)
    ok("#55 提示本次修改条数", "本次共修改" in body, body[:200])
    ok("#55 提示需重启 SFTP", "需重启 SFTP 服务" in body)
    ok("#55 提示已保存", "设置已保存" in body)
    ok("#55 端口已入库", db.get_settings().get("sftp_port") == form["sftp_port"])
    ok("#57 摘要按警告类展示", 'toast-warning' in body or "toast-warning" in body)

    # 只改即时生效项：不应再提示重启（摘要里给「无需重启」）
    values = db.get_settings()
    form = dict(values)
    form["_csrf"] = csrf
    form["min_password_len"] = "10"
    resp = client.post("/settings", data=form, follow_redirects=True)
    body = resp.get_data(as_text=True)
    ok("#55 仅即时项时说明无需重启", "无需重启任何服务" in body, body[:300])

    # ---------- 快速搜索 ----------
    resp = client.get("/api/quick-search?q=zhang")
    data = resp.get_json() or {}
    ok("#54 搜索接口 200", resp.status_code == 200, resp.status_code)
    ok("#54 命中账号", data.get("total", 0) >= 1, data)
    labels = [item["label"] for group in data.get("groups", []) for item in group["items"]]
    ok("#54 返回账号名", "zhangsan" in labels, labels)
    ok("#54 账号带编辑链接", any("/users/" in item["url"] and item["url"].endswith("/edit")
                             for group in data.get("groups", []) for item in group["items"]))
    ok("#54 账号分组信息", any(group["name"] == "账号" for group in data.get("groups", [])))

    resp = client.get("/api/quick-search?q=财务")
    data = resp.get_json() or {}
    groups = [g["name"] for g in data.get("groups", [])]
    ok("#54 命中账号组", "账号组" in groups, groups)

    resp = client.get("/api/quick-search?q=审计")
    data = resp.get_json() or {}
    groups = [g["name"] for g in data.get("groups", [])]
    ok("#54 命中页面", "页面" in groups, groups)

    resp = client.get("/api/quick-search?q=")
    ok("#54 空关键词返回空结构", (resp.get_json() or {}).get("total") == 0)

    resp = client.get("/api/quick-search?q=" + "x" * 200)
    ok("#54 超长关键词被截断处理", resp.status_code == 200, resp.status_code)

    anon = app.test_client()
    resp = anon.get("/api/quick-search?q=zhang")
    ok("#54 未登录不能搜索", resp.status_code in (302, 401), resp.status_code)

    # ---------- 统一提示：四类 ----------
    with client.session_transaction() as sess:
        sess["_flashes"] = [("success", "成功类消息"), ("error", "失败类消息"),
                            ("warning", "警告类消息"), ("ok", "OK 类消息")]
    resp = client.get("/users")
    body = resp.get_data(as_text=True)
    ok("#57 成功类映射", 'data-kind="success"' in body and "成功类消息" in body)
    ok("#57 失败类映射", 'data-kind="error"' in body and "失败类消息" in body)
    ok("#57 警告类映射", 'data-kind="warning"' in body and "警告类消息" in body)
    ok("#57 ok 也归成功类", body.count('data-kind="success"') >= 2)
    ok("#57 失败类 role=alert", 'role="alert"' in body)

    print("\n==== 1.9.17 结果：%d 通过 / %d 失败 ====" % (PASS, FAIL))
    shutil.rmtree(DATA, ignore_errors=True)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
