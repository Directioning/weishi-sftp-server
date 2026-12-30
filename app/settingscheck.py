# -*- coding: utf-8 -*-
"""2.1.53 管理台设置项自检面板。

自用 + 写字楼客户装机，没有人天天翻设置页；真正出事时往往不是「功能不对」，
而是某个关键值被人改歪了却没人知道。这里把四类最容易改歪、改歪后后果最直接的
设置集中核对一遍：**当前值 vs 建议值**，偏差直接说后果。

四组口径（与 ROADMAP 2.1.53 一致）：

1. **并发上限**：单账号 / 全站并发，改大了吃带宽与句柄，改小了第二个人就被拒；
2. **排队时长**：并发超额时先排队等空位，0 等于不排队直接拒绝；
3. **日志上限**：单卷日志 / 审计的大小阈值，改太大会把磁盘吃满；
4. **保留策略**：回收站、未完成上传、日志保留天数，改太短会「东西不见了」，
   改太长会「磁盘一直不降」。

本模块只读不写：不修设置、不改库、不发告警，只把偏差摊开给人看。所以它可以在
任何时刻被打开，也可以被自检脚本反复调用。
"""
from __future__ import annotations

from datetime import datetime

from .config import DEFAULT_SETTINGS

GROUP_ORDER = ("并发上限", "排队时长", "日志上限", "保留策略")

# 每项：key / group / label / unit / recommend / low / high / 说明
# low..high 是「不必改的区间」；落在区间外才算偏差，偏差按偏小 / 偏大分别给后果。
ITEMS = [
    dict(key="max_sessions_per_user", group="并发上限", label="单账号并发连接上限",
         unit="路", recommend=3, low=1, high=10, zero_ok=True,
         low_note="1 路时，同一个账号开第二个窗口（或同时跑脚本与客户端）就必然被拒，"
                  "用户会以为是服务坏了",
         high_note="超过 10 路时，一个账号就能把出口带宽与文件句柄吃满，其他用户的新会话"
                   "被挤掉，而且很难看出是某个客户端在狂开连接"),
    dict(key="max_sessions_global", group="并发上限", label="全站并发连接上限",
         unit="路", recommend=0, low=0, high=200, zero_ok=True,
         low_note="全站上限比单账号上限还小，第二个人登录就会被拒；即使有排队也会一直卡在队里",
         high_note="全站上限超过 200 路时，服务端线程与内存压力会明显上升，"
                   "不如用单账号上限去约束"),
    dict(key="max_server_threads", group="并发上限", label="TCP 处理线程硬上限",
         unit="个", recommend=128, low=64, high=512,
         low_note="低于 64 时并发稍高就会排队等线程，表现为「连上了但很慢」",
         high_note="超过 512 时线程切换开销盖过收益，故障时也更容易把内存撑爆"),
    dict(key="admission_wait_seconds", group="排队时长", label="并发超额时的排队等待",
         unit="秒", recommend=5, low=1, high=10,
         low_note="0 表示不排队、并发一满就立刻拒绝（与 0 秒同义），小于 1 秒也几乎等于不排队："
                  "客户端只看到「并发已达上限」，现场容易被当成服务端抽风",
         high_note="超过 10 秒时客户端多半已经先超时断开，服务端还在替它排队，"
                   "队列里堆着没人要的空位"),
    dict(key="idle_timeout", group="排队时长", label="空闲断连",
         unit="秒", recommend=900, low=60, high=3600, zero_ok=True,
         low_note="短于 60 秒时，用户看一眼本地文件再回来就被断开，长任务也容易被误杀",
         high_note="超过 1 小时不清空闲连接，被占着的会话会挡住后来者的并发名额"),
    dict(key="auth_timeout_sec", group="排队时长", label="认证阶段超时",
         unit="秒", recommend=10, low=5, high=60,
         low_note="短于 5 秒时弱网用户来不及输完密码，失败还会累加进封禁计数",
         high_note="超过 60 秒等于给扫描器留了长时间挂着的未认证连接，白占并发"),
    dict(key="log_max_mb", group="日志上限", label="应用日志单卷上限",
         unit="MB", recommend=256, low=32, high=1024,
         low_note="小于 32 MB 时一卷日志几下就满，滚动太频繁，出事时的上下文被切碎",
         high_note="超过 1 GB 时单个日志文件不好打开也不好传，磁盘吃紧时一次性掉一大块"),
    dict(key="audit_max_mb", group="日志上限", label="审计日志单卷上限",
         unit="MB", recommend=128, low=16, high=512,
         low_note="小于 16 MB 时审计刚能追查一段就被滚动，事后翻不到当时的记录",
         high_note="超过 512 MB 时导出与归档都变慢，磁盘告警也来得更晚"),
    dict(key="log_keep_volumes", group="日志上限", label="日志归档保留卷数",
         unit="卷", recommend=6, low=3, high=24,
         low_note="少于 3 卷时，同一问题跨两天就可能已经没有原始日志了",
         high_note="超过 24 卷时归档目录会悄悄涨到几 GB，清理时才知道"),
    dict(key="log_retention_days", group="保留策略", label="日志保留天数",
         unit="天", recommend=90, low=30, high=365,
         low_note="少于 30 天时，季度复盘和「上个月谁动过」都追不到",
         high_note="超过 1 年时日志库会持续膨胀，备份体积与恢复时间一起变长"),
    dict(key="recycle_retention_days", group="保留策略", label="回收站保留天数",
         unit="天", recommend=30, low=7, high=180,
         low_note="少于 7 天时，误删当晚没发现就找不回来了",
         high_note="超过半年不清理，回收站会占掉与业务目录同量级的空间"),
    dict(key="pending_keep_days", group="保留策略", label="未完成上传记录保留天数",
         unit="天", recommend=7, low=1, high=30,
         low_note="1 天就清，断了的大文件第二天没法续传，只能从头再来",
         high_note="超过 30 天还在，残留分片会一直占着配额，用户还以为空间够"),
    dict(key="version_keep", group="保留策略", label="单文件版本快照个数",
         unit="个", recommend=10, low=3, high=50,
         low_note="少于 3 个时，改错两次就把原始版本顶掉了",
         high_note="超过 50 个时版本目录的膨胀速度会超过备份能扛的节奏"),
]


def _as_int(value):
    """能解析成整数就返回整数，否则返回 None。2.1.54：不再用 -1 当哨兵，
    免得「负数」和「不是数字」被混成一句话（负数也是数字，只是不能用）。"""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _current_values(values: dict | None) -> dict:
    """取当前设置；没传就自己读库，库里读不到退回默认值。"""
    if values is not None:
        merged = dict(DEFAULT_SETTINGS)
        merged.update({str(k): str(v) for k, v in values.items()})
        return merged
    try:
        from . import database as db
        return dict(db.get_settings())
    except Exception:  # noqa: BLE001 - 库没起来时按默认值核对，仍然能给出结论
        return dict(DEFAULT_SETTINGS)


def check_item(item: dict, values: dict) -> dict:
    """核对单项，返回可直接给模板用的一条结论。"""
    raw = values.get(item["key"], DEFAULT_SETTINGS.get(item["key"], ""))
    cur = _as_int(raw)
    rec = int(item["recommend"])
    level = "ok"
    note = ""
    if cur is None:
        level = "warn"
        note = "当前值无法识别（%s），保存后会被当成 0 处理，先改回数字" % (str(raw) or "空")
    elif cur < 0:
        level = "warn"
        note = "当前值是负数（%s），保存后会被当成 0 处理，先改回非负数" % cur
    elif item.get("zero_ok") and cur == 0:
        # 2.1.54（Muse 复审）：0 只在 config 里真表示「不限制」的项才算 ok；
        # 参考值本身为 0（如全站上限）时不再拼「想约束就设成 0 路」这种读不通的话
        note = "0 表示不限制（按默认取舍）"
        if rec > 0:
            note += "；想约束就设成 %s %s" % (rec, item["unit"])
    elif cur < int(item["low"]):
        level = "warn"
        note = item["low_note"]
    elif cur > int(item["high"]):
        level = "warn"
        note = item["high_note"]
    else:
        note = "在建议区间内（%s ~ %s %s）" % (item["low"], item["high"], item["unit"])
    return {
        "key": item["key"], "group": item["group"], "label": item["label"],
        "unit": item["unit"], "current": cur if cur is not None and cur >= 0 else str(raw),
        "current_text": ("%s %s" % (cur, item["unit"]) if cur is not None and cur >= 0
                         else "（无法识别）%s" % str(raw)),
        "recommend": rec, "recommend_text": "%s %s" % (rec, item["unit"]),
        "low": int(item["low"]), "high": int(item["high"]),
        "level": level, "note": note, "changed": raw != DEFAULT_SETTINGS.get(item["key"]),
    }


def check(values: dict | None = None) -> list[dict]:
    merged = _current_values(values)
    return [check_item(item, merged) for item in ITEMS]


def snapshot(values: dict | None = None, now=None) -> dict:
    """整页数据：分组 + 汇总。模板与自检脚本共用这一份。"""
    rows = check(values)
    groups = []
    for name in GROUP_ORDER:
        rows_in_group = [row for row in rows if row["group"] == name]
        groups.append({"name": name, "rows": rows_in_group,
                       "warn": sum(1 for row in rows_in_group if row["level"] != "ok")})
    total = len(rows)
    warn = sum(1 for row in rows if row["level"] != "ok")
    ts = now or datetime.now()
    return {
        "groups": groups,
        "items": rows,
        "total": total,
        "ok": total - warn,
        "warn": warn,
        "checked_at": ts.strftime("%Y-%m-%d %H:%M:%S"),
        "conclusion": ("全部 %d 项都在建议区间内" % total) if not warn else
                      ("%d 项需要看一眼（共 %d 项）" % (warn, total)),
    }


def summary_line(values: dict | None = None) -> str:
    """一行字，给日报 / 体检页引用。"""
    data = snapshot(values)
    if not data["warn"]:
        return "设置项自检：%s" % data["conclusion"]
    keys = [row["key"] for row in data["items"] if row["level"] != "ok"]
    return "设置项自检：%s（%s）" % (data["conclusion"], "、".join(keys))
