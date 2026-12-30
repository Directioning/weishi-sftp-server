"""2.0.18 回归测试：管理台可及性（键盘与读屏）。

覆盖：颜色对比度计算（黑白 21:1、同色 1:1、短写 #abc）、从真实 style.css 变量解析色对并全部达 AA、
深色主题键对达 AA、页面结构审计（lang / skip-link / #main / alt / 可访问名称 / 按钮文字 / th scope / 重复 id）、
片段模式不误报、全部模板审计 0 问题、base.html 骨架与 a11y.js 接线、CSS 有跳过链接与 reduced-motion。

运行：python tests/test_2018_a11y.py
"""
import io
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from app import a11y  # noqa: E402

TPL = os.path.join(BASE, "app", "templates")
STATIC = os.path.join(BASE, "app", "static")

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def read(path):
    with io.open(path, encoding="utf-8") as fh:
        return fh.read()


GOOD_PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><title>t</title></head>
<body>
<a class="skip-link" href="#main">跳到主要内容</a>
<main id="main" tabindex="-1">
  <form>
    <label for="a">名字</label><input id="a" name="a" type="text">
    <label class="check"><input type="checkbox" name="b"> 同意</label>
    <input type="text" name="c" aria-label="搜索">
    <input type="hidden" name="_csrf" value="x">
    <label for="s">选择</label><select id="s" name="s"></select>
    <textarea id="t" name="t" aria-label="备注"></textarea>
    <button type="submit">保存</button>
    <button type="button" aria-label="关闭"></button>
  </form>
  <img src="x.png" alt="示意图">
  <table><thead><tr><th scope="col">账号</th></tr></thead><tbody><tr><td>a</td></tr></tbody></table>
</main>
</body></html>
"""


def main():
    # ------------------------------------------------------------------ 1. 对比度计算
    ok("黑白对比 21:1", round(a11y.contrast_ratio("#000000", "#ffffff"), 1) == 21.0,
       a11y.contrast_ratio("#000000", "#ffffff"))
    ok("同色对比 1:1", round(a11y.contrast_ratio("#123456", "#123456"), 2) == 1.0)
    ok("顺序无关", a11y.contrast_ratio("#ffffff", "#000000") ==
       a11y.contrast_ratio("#000000", "#ffffff"))
    ok("短写 #abc 可解析", a11y.parse_hex("#abc") == (170, 187, 204), a11y.parse_hex("#abc"))
    ok("非法色值返回 None", a11y.parse_hex("red") is None)
    ok("非法色值对比返回 None", a11y.contrast_ratio("red", "#fff") is None)
    ok("相对亮度白为 1", round(a11y.relative_luminance((255, 255, 255)), 3) == 1.0)
    ok("相对亮度黑为 0", round(a11y.relative_luminance((0, 0, 0)), 3) == 0.0)

    # 门槛判定
    problems, rows = a11y.check_pairs([("极低", "#777777", "#ffffff", 4.5)])
    ok("低对比被抓", len(problems) == 1, problems)
    ok("行记录比值与门槛", rows[0]["ratio"] < 4.5 and rows[0]["ok"] is False, rows[0])
    problems, _ = a11y.check_pairs([("刚好", "#000000", "#ffffff", 21.0)])
    ok("达标不报", problems == [], problems)
    problems, _ = a11y.check_pairs([("坏色", "#zzz", "#ffffff", 4.5)])
    ok("解析失败当问题", len(problems) == 1, problems)
    problems, rows = a11y.check_pairs(CONTRAST_CHECK_PAIRS)
    ok("内置默认色对全部达标", problems == [], problems)
    ok("默认色对数量", len(rows) == len(a11y.CONTRAST_PAIRS), len(rows))

    # ------------------------------------------------------------------ 2. 从真实 CSS 取变量
    css = read(os.path.join(STATIC, "style.css"))
    light = a11y.parse_palette(css, "--bg:#f5f7fb")
    ok("解析浅色变量表", light.get("panel", "").lower() == "#ffffff", light)
    ok("浅色表里有 muted", "muted" in light, sorted(light))
    ok("成功色已提到 AA", light.get("green", "").lower() == "#0a8666", light.get("green"))
    dark = a11y.parse_palette(css, "--bg:#0f1523")
    ok("解析深色变量表", dark.get("panel", "").lower() == "#161d2d", dark)
    ok("找不到标记返回空表", a11y.parse_palette(css, "--bg:#000001") == {})

    pairs = a11y.pairs_from_css(css)
    problems, rows = a11y.check_pairs(pairs)
    ok("真实 CSS 色对全部达 AA", problems == [], problems)
    ok("浅色 + 深色共 13 对", len(pairs) == 13, len(pairs))
    light_rows = [r for r in rows if "深色" not in r["name"]]
    ok("浅色 9 对", len(light_rows) == 9, len(light_rows))
    ok("次要文字在 4.5 以上", min(r["ratio"] for r in light_rows if "次要" in r["name"]) >= 4.5)
    problems, _ = a11y.check_pairs(a11y.pairs_from_css(css, light_marker="--bg:#123456"))
    ok("变量缺失时报问题", problems != [], problems)
    text = a11y.format_report(rows, problems)
    ok("报告含 ok 标记", "[ok]" in text, text[:60])

    # ------------------------------------------------------------------ 3. 页面结构审计
    ok("合规页面无问题", a11y.audit_page(GOOD_PAGE, "good.html") == [],
       a11y.audit_page(GOOD_PAGE, "good.html"))

    bad = GOOD_PAGE.replace('<html lang="zh-CN">', "<html>")
    ok("缺 lang 被抓", any("lang" in p for p in a11y.audit_page(bad)))

    bad = GOOD_PAGE.replace('<a class="skip-link" href="#main">跳到主要内容</a>', "")
    ok("缺跳过链接被抓", any("skip-link" in p for p in a11y.audit_page(bad)))

    bad = GOOD_PAGE.replace('href="#main"', 'href="#top"')
    ok("跳转指向错被抓", any("#main" in p for p in a11y.audit_page(bad)))

    bad = GOOD_PAGE.replace('<main id="main" tabindex="-1">', '<main tabindex="-1">')
    ok("缺 #main 被抓", any("id=main" in p for p in a11y.audit_page(bad)))

    bad = GOOD_PAGE.replace('<label for="a">名字</label>', "")
    ok("输入框缺名称被抓", any("输入框缺少可访问名称" in p for p in a11y.audit_page(bad)))

    bad = GOOD_PAGE.replace(' alt="示意图"', "")
    ok("图片缺 alt 被抓", any("alt" in p for p in a11y.audit_page(bad)))

    bad = GOOD_PAGE.replace('<button type="submit">保存</button>', '<button type="submit"></button>')
    ok("空按钮被抓", any("按钮没有文字" in p for p in a11y.audit_page(bad)))

    bad = GOOD_PAGE.replace('<th scope="col">', "<th>")
    ok("表头缺 scope 被抓", any("scope" in p for p in a11y.audit_page(bad)))

    bad = GOOD_PAGE.replace('<label for="s">选择</label><select id="s" name="s"></select>',
                            '<select name="s2"></select>')
    ok("下拉框缺名称被抓", any("下拉框缺少可访问名称" in p for p in a11y.audit_page(bad)))

    bad = GOOD_PAGE.replace('<textarea id="t" name="t" aria-label="备注"></textarea>',
                            '<textarea name="t2"></textarea>')
    ok("多行输入缺名称被抓", any("多行输入" in p for p in a11y.audit_page(bad)))

    bad = GOOD_PAGE.replace('<td>a</td>', '<td id="dup">a</td><td id="dup">b</td>')
    ok("重复 id 被抓", any("id 重复" in p for p in a11y.audit_page(bad)))

    fragment = "<div><label for=\"x\">X</label><input id=\"x\" name=\"x\"></div>"
    ok("片段模式不查骨架", a11y.audit_page(fragment, "frag.html") == [],
       a11y.audit_page(fragment, "frag.html"))
    ok("片段模式仍查控件", a11y.audit_page("<input name=\"q\">", "frag.html") != [])
    ok("强制整页模式生效", a11y.audit_page(fragment, "frag.html", full_page=True) != [])

    # ------------------------------------------------------------------ 4. 全部模板体检
    problems, count = a11y.audit_templates(TPL)
    ok("模板数量 38（2.1.53 加 settings_check.html、2.1.54 加 sessions_align.html）", count == 38, count)
    ok("全部模板 0 问题", problems == [], problems[:5])
    problems, count = a11y.audit_templates(os.path.join(BASE, "no-such-dir"))
    ok("目录不存在报问题", count == 0 and problems != [], problems)

    # ------------------------------------------------------------------ 5. 骨架与静态资源接线
    base = read(os.path.join(TPL, "base.html"))
    ok("base 有跳过链接", 'class="skip-link" href="#main"' in base)
    ok("base 主区可聚焦", 'id="main" tabindex="-1"' in base)
    ok("base 引用 a11y.js", "a11y.js" in base)
    ok("base 语言声明", '<html lang="zh-CN">' in base)
    a11y_js = read(os.path.join(STATIC, "a11y.js"))
    for token in ("enhanceTables", "enhanceControls", "aria-label", "tabindex",
                  "scope", "weishi:dom-updated"):
        ok("a11y.js 含 %s" % token, token in a11y_js)
    ok("a11y.js 幂等（先查已有属性）", "getAttribute(\"aria-label\")" in a11y_js)
    style = read(os.path.join(STATIC, "style.css"))
    for token in (".skip-link", ".sr-only", "focus-visible", "prefers-reduced-motion"):
        ok("style.css 含 %s" % token, token in style)
    ok("跳过链接被移出屏幕", "left:-9999px" in style)

    # 每个内容页都不再自己写裸 th（scope 由模板与脚本双保险）
    import re
    bare = []
    for entry in sorted(os.listdir(TPL)):
        if not entry.endswith(".html"):
            continue
        text = read(os.path.join(TPL, entry))
        for m in re.finditer(r"<th(\s[^>]*)?>", text, re.I):
            if "scope=" not in (m.group(1) or ""):
                bare.append(entry)
                break
    ok("模板里没有无 scope 的表头", bare == [], bare)

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


CONTRAST_CHECK_PAIRS = a11y.CONTRAST_PAIRS


if __name__ == "__main__":
    sys.exit(main())
