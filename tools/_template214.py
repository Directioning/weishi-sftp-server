# -*- coding: utf-8 -*-
"""2.1.4：升级页模板加数据库回退勾选与列。"""
import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
path = os.path.join(ROOT, "app", "templates", "upgrade.html")
html = io.open(path, encoding="utf-8").read()
miss = []


def sub(old, new):
    global html
    if old not in html:
        miss.append(old[:50])
        return
    html = html.replace(old, new, 1)


sub('<span class="hint">设置 + 版本元信息{% if plan.frozen %} + 当前 exe{% endif %}</span>',
    '<span class="hint">设置 + 数据库副本 + 版本元信息{% if plan.frozen %} + 当前 exe{% endif %}</span>')

sub('<th style="width:110px" scope="col">设置项</th><th style="width:110px" scope="col">程序文件</th>'
    '<th style="width:120px" scope="col">操作</th>',
    '<th style="width:96px" scope="col">设置项</th><th style="width:100px" scope="col">数据库</th>'
    '<th style="width:100px" scope="col">程序文件</th><th style="width:150px" scope="col">操作</th>')

sub("""<td>{{ snap.settings_count }}</td>
          <td>{% if snap.has_exe %}""",
    """<td>{{ snap.settings_count }}</td>
          <td>{% if (snap.db or {}).size %}<span class="badge badge-on">{{ ((snap.db.size / 1048576) | round(1)) }} MB</span>{% else %}<span class="badge">无</span>{% endif %}</td>
          <td>{% if snap.has_exe %}""")

old_form = """<form method="post" action="{{ url_for('upgrade_rollback') }}" onsubmit="return confirm('按快照 {{ snap.name }} 回滚设置？账号与审计数据不受影响。');">
              <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
              <input type="hidden" name="snapshot" value="{{ snap.name }}">
              <button class="btn btn-sm btn-ghost" type="submit">回滚到此快照</button>
            </form>"""
new_form = """<form method="post" action="{{ url_for('upgrade_rollback') }}" onsubmit="return confirm('按快照 {{ snap.name }} 回退？勾了「连数据库」时会在下次启动前替换数据库。');">
              <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
              <input type="hidden" name="snapshot" value="{{ snap.name }}">
              <label class="check" style="font-size:12px"><input type="checkbox" name="restore_db" value="1" {% if (snap.db or {}).size %}checked{% endif %}> 连数据库</label>
              <button class="btn btn-sm btn-ghost" type="submit">回退到此快照</button>
            </form>"""
sub(old_form, new_form)

sub('<span class="hint">{{ self_check.checked_at }} · 五项</span>',
    '<span class="hint">{{ self_check.checked_at }} · 七项</span>')

if miss:
    print("MISSED:", miss)
io.open(path, "w", encoding="utf-8", newline="\n").write(html)
print("upgrade.html updated")
