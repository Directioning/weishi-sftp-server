# -*- coding: utf-8 -*-
"""1.9.17 系统设置元数据（审查意见 #55 / #56）。

把每个配置项的中文说明、推荐值与「改完怎么生效」集中在一处，供三处使用：

1. 设置页底部「配置项说明与推荐值」表格（#56：中文解释 + 推荐值）；
2. 保存设置后的一条变更摘要（#55：说清哪些立即生效、哪些要重启哪个服务）；
3. 测试：保证每个可保存字段都有说明，避免以后加字段忘了写文档。

生效方式（effect）：
- ``live``：写库即生效，下一次判定就用新值；
- ``sftp``：需重启 SFTP 服务（或在总览页重启）；
- ``ftp``：需重启 FTP 服务；
- ``web``：需重启管理台（端口 / 监听地址 / HTTPS）；
- ``conn``：新连接生效，已建立的会话保持原值。
"""

import math
from urllib.parse import urlsplit

from .config import DEFAULT_SETTINGS

EFFECT_LABELS = {
    "live": "保存即生效",
    "sftp": "需重启 SFTP 服务",
    "ftp": "需重启 FTP 服务",
    "web": "需重启管理台",
    "conn": "新连接生效",
}

# 2.1.35：这几组的项直接决定「门开没开」，设置页要额外把
# 「当前生效值 / 来源（默认 or 已改）/ 影响什么」摊开给运维看。
AUDIT_GROUPS = (
    "防暴力破解与连接限制",
    "来源地域与连接记录",
    "连接与容量",
    "配额与并发",
    "管理与密钥",
    "安全告警",
)

SECRET_WORDS = ("password", "secret", "token")

# 2.1.42（Muse 2.1.35 尾巴）：URL 类配置的审计卡脱敏。
# 机器人地址常把 token 写在 path 或 query 里（钉钉 / 企业微信的 key、Discord 的
# webhook token 都在 URL 上），而审计卡是「给人看、还会被截图外发」的表。
# 所以 URL 类只留 scheme + host 与末 4 位，path 与 query 一律隐去。
URL_WORDS = ("url", "_uri")


def _looks_url(key, text):
    """值或键名像 URL 就按 URL 处理（键名 *_url、值 http(s):// 开头）。"""
    name = str(key or "").lower()
    if any(word in name for word in URL_WORDS):
        return True
    return str(text).lower().startswith(("http://", "https://"))


def url_display(text):
    """URL 只留 host + 末尾 4 位：能认出「发到哪个域、是不是我以为的那个」，但抄不走 token。"""
    raw = str(text or "")
    if not raw:
        return "（空）"
    host = ""
    scheme = ""
    port = None
    try:
        parsed = urlsplit(raw if "://" in raw else "//" + raw)
        scheme = parsed.scheme or ""
        # 2.1.43（Muse 2.1.42 尾巴 #1）：netloc 会把 userinfo 一起带出来，
        # 形如 https://user:密码@host/hook 的地址曾把账号密码原样显示在审计卡上。
        # 改用 hostname（不含 userinfo）+ 端口拼。
        host = parsed.hostname or ""
        try:
            port = parsed.port
        except ValueError:
            port = None
    except ValueError:
        host = ""
    if host and ":" in host and not host.startswith("["):
        host = "[%s]" % host
    if host and port:
        host = "%s:%d" % (host, port)
    base = ("%s://%s" % (scheme, host)) if (scheme and host) else (host or "地址")
    if len(raw) >= 4:
        tail = "末尾 4 位：%s" % raw[-4:]
    else:
        tail = "地址过短，不显示末尾"
    hidden = "路径与参数已隐去"
    return "%s（%s，%s）" % (base, hidden, tail)

EFFECT_ORDER = ["live", "conn", "sftp", "ftp", "web"]

# group 名称与 settings.html 里的卡片保持一致，便于对照
ITEMS = [
    # ---------------- SFTP 服务 ----------------
    dict(key="sftp_host", group="SFTP 服务", label="监听地址",
         hint="SFTP 监听在哪张网卡上。0.0.0.0 表示所有网卡（局域网可访问），127.0.0.1 仅本机可连。",
         recommend="0.0.0.0", effect="sftp"),
    dict(key="sftp_port", group="SFTP 服务", label="监听端口",
         hint="SFTP 对外端口，避开系统自带 SSH 的 22 端口，避免与企业已有 SSH 服务抢端口。",
         recommend="2222", effect="sftp"),

    # ---------------- FTP / FTPS 服务 ----------------
    dict(key="ftp_host", group="FTP / FTPS 服务", label="监听地址",
         hint="FTP 监听网卡。仅内网使用时保持 0.0.0.0 即可，公网访问请在防火墙上做源 IP 白名单。",
         recommend="0.0.0.0", effect="ftp"),
    dict(key="ftp_port", group="FTP / FTPS 服务", label="控制端口",
         hint="FTP 命令通道端口；被运营商封 21 时改成 2121 等高位端口并在防火墙同步放行。",
         recommend="21", effect="ftp"),
    dict(key="ftp_passive_start", group="FTP / FTPS 服务", label="被动端口起始",
         hint="被动模式数据通道的起始端口，必须在防火墙放行同一段 TCP 端口，否则客户端能登录但列不出目录。",
         recommend="30000", effect="ftp"),
    dict(key="ftp_passive_end", group="FTP / FTPS 服务", label="被动端口结束",
         hint="被动端口区间不宜过大（建议不超过 200 个），避免防火墙规则膨胀与端口占用。",
         recommend="30009", effect="ftp"),
    dict(key="ftp_masquerade_address", group="FTP / FTPS 服务", label="外网映射地址",
         hint="经 NAT 映射到公网时填公网 IP 或域名解析地址；留空则用客户端连接地址。填错会导致被动模式连不上。",
         recommend="留空（内网）", effect="ftp"),
    dict(key="ftp_max_conn", group="FTP / FTPS 服务", label="连接总数上限",
         hint="同时存在的 FTP 连接数上限，防止单机被连接数打满。",
         recommend="200", effect="ftp"),
    dict(key="ftp_max_conn_per_ip", group="FTP / FTPS 服务", label="单 IP 连接上限",
         hint="多标签页 / 多线程客户端建议不低于 10；0 表示不限制（不推荐）。",
         recommend="10", effect="ftp"),
    dict(key="ftp_plain_enabled", group="FTP / FTPS 服务", label="允许明文 FTP",
         hint="不勾选时只接受显式 FTPS（AUTH TLS），账号密码与内容全程加密；勾选兼容老旧客户端但明文可被嗅探。",
         recommend="不勾选（仅 FTPS）", effect="ftp"),

    # ---------------- 防暴力破解 ----------------
    dict(key="max_auth_tries", group="防暴力破解与连接限制", label="单连接认证尝试次数",
         hint="同一条 TCP 连接内密码错误达到该次数立即断开，逼迫爆破工具反复重连、显著降速。",
         recommend="3", effect="live"),
    dict(key="ban_threshold", group="防暴力破解与连接限制", label="IP 封禁阈值",
         hint="统计窗口内同一 IP 失败达到该次数即封禁。设太小容易误封记错密码的同事。",
         recommend="5", effect="live"),
    dict(key="ban_minutes", group="防暴力破解与连接限制", label="IP 封禁时长",
         hint="首次封禁时长；开启递增后依次延长到 1 小时、24 小时、7 天、永久。",
         recommend="15", effect="live"),
    dict(key="ban_escalate", group="防暴力破解与连接限制", label="递增封禁",
         hint="同一 IP 反复触发封禁时逐级加长，能挡住长期慢速爆破。",
         recommend="勾选", effect="live"),
    dict(key="firewall_auto_block", group="防暴力破解与连接限制", label="同步写 Windows 防火墙",
         hint="仅对公网来源写 Block 规则，内网与回环地址跳过，避免把自己锁在门外。",
         recommend="勾选（能改防火墙时）", effect="live"),
    dict(key="max_preauth_per_ip", group="防暴力破解与连接限制", label="单 IP 未认证并发",
         hint="SSH 握手前就生效，超过直接断开 TCP，是挡住扫描器最有效的一道闸。",
         recommend="8", effect="conn"),
    dict(key="max_preauth_global", group="防暴力破解与连接限制", label="全局未认证并发",
         hint="整台服务器允许同时握手的连接数，按客户端规模与带宽调整；过小会让人排队。",
         recommend="64", effect="conn"),
    dict(key="max_new_conn_per_min", group="防暴力破解与连接限制", label="单 IP 每分钟新连接",
         hint="正常客户端每分钟新建连接通常个位数；该值主要压制脚本化爆破与连接风暴。",
         recommend="60", effect="conn"),
    dict(key="max_channels_per_conn", group="防暴力破解与连接限制", label="单连接通道上限",
         hint="SFTP 一个连接内可并发的通道数；多线程传输工具会同时开多个通道。",
         recommend="4", effect="conn"),
    dict(key="auth_timeout_sec", group="防暴力破解与连接限制", label="认证超时（秒）",
         hint="握手到认证完成的最长等待；过短会让慢速客户端超时，过长会给扫描器留时间。",
         recommend="10", effect="conn"),
    dict(key="max_server_threads", group="防暴力破解与连接限制", label="TCP 线程上限",
         hint="服务端并发处理线程上限，按 CPU 与连接量调整；过高会带来线程切换开销。",
         recommend="128", effect="sftp"),
    dict(key="account_lock_threshold", group="防暴力破解与连接限制", label="账号锁定阈值",
         hint="同一账号失败次数达到该值即锁定，防定向爆破；按「账号+IP」或「账号」统计可选。",
         recommend="8", effect="live"),
    dict(key="account_lock_minutes", group="防暴力破解与连接限制", label="账号锁定时长",
         hint="锁定时长内该账号任何来源都无法登录，需等自动解锁或在「安全封禁」页手动解除。",
         recommend="15", effect="live"),
    dict(key="account_lock_scope", group="防暴力破解与连接限制", label="账号锁定口径",
         hint="「账号 + IP」只锁定该来源，误伤小；「账号」全来源锁定，安全但更容易被恶意打锁。",
         recommend="账号 + IP", effect="live"),
    dict(key="bulk_op_threshold", group="防暴力破解与连接限制", label="批量操作告警阈值",
         hint="同一账号在统计窗口内删除、改名等操作超过该次数就记一条异常事件并推送告警，用来发现脚本化批量删除。",
         recommend="50", effect="live"),
    dict(key="bulk_op_window_sec", group="防暴力破解与连接限制", label="批量操作统计窗口（秒）",
         hint="统计批量操作的滑动窗口长度；窗口太短抓不到慢速批量，太长容易把正常整理目录误判成异常。",
         recommend="600", effect="live"),

    # ---------------- 连接与容量 ----------------
    dict(key="idle_timeout", group="连接与容量", label="空闲超时（秒）",
         hint="连接空闲超过该时长自动断开，回收会话资源；太短会让挂机传输的客户端频繁重连。",
         recommend="900", effect="live"),
    dict(key="max_sessions_per_user", group="连接与容量", label="单账号并发会话",
         hint="同一账号同时在线会话数上限，防止一个账号被多人共享。",
         recommend="3", effect="live"),
    dict(key="max_sessions_global", group="连接与容量", label="全站并发会话",
         hint="所有账号合计的会话上限，0 表示不限；按服务器内存与带宽设置。",
         recommend="0（不限）", effect="live"),
    dict(key="admission_wait_seconds", group="连接与容量", label="并发已满时的排队等待（秒）",
         hint="2.0.1：连接数已达账号/组/全站上限时，先排队等空位再拒绝，减少客户端直接报错。0 表示不排队、像以前一样立刻拒绝。"
             "2.1.49：这个值要比客户端自己的连接超时短——真机上常见客户端约 4.98 秒先断，"
             "服务端还在等的那些会话只会记一条「准入排队 取消」，看起来像登录失败却查不到原因；"
             "默认 5 秒正好卡在边上，建议设 4 秒以内，或先确认客户端超时再调大。",
         recommend="4", effect="live"),
    dict(key="upload_limit_mb", group="连接与容量", label="单文件上传上限（MB）",
         hint="超过该大小的文件直接拒绝，防止误传大镜像把磁盘塞满。",
         recommend="10240", effect="live"),
    dict(key="min_password_len", group="连接与容量", label="最小密码长度",
         hint="新建或改密时校验；建议不低于 8 位，并配合账号锁定阈值一起用。",
         recommend="8", effect="live"),
    dict(key="log_retention_days", group="连接与容量", label="审计日志保留天数",
         hint="超期日志由维护线程清理；等保场景建议不少于 180 天，需要更久请开启日志归档。",
         recommend="180", effect="live"),
    dict(key="log_max_mb", group="连接与容量", label="单个日志文件上限（MB）",
         hint="2.1.10：data 目录下的 .log 超过该大小就轮转进 archive 并写 .sha256；0 表示不轮转。",
         recommend="256", effect="live"),
    dict(key="audit_max_mb", group="连接与容量", label="审计日志上限（MB，估算）",
         hint="2.1.10：按文本列长度估算，超过就从最旧的行开始删，避免库把磁盘吃满；0 表示只按天数。",
         recommend="128", effect="live"),
    dict(key="log_keep_volumes", group="连接与容量", label="归档卷保留个数",
         hint="2.1.10：归档目录只留最近这么多卷；淘汰前先核对 .sha256，对不上只报告不删。",
         recommend="6", effect="live"),
    dict(key="log_connect", group="连接与容量", label="连接记录粒度",
         hint="「汇总」每个会话一条，「全部」记录通道级细节；排查期可临时全开，平时保持汇总避免日志膨胀。",
         recommend="汇总", effect="live"),
    dict(key="web_ban_threshold", group="连接与容量", label="管理台 IP 封禁阈值",
         hint="管理台登录失败达到该次数即封禁该 IP，与 SFTP 的封禁统计相互独立。",
         recommend="5", effect="live"),
    dict(key="web_ban_minutes", group="连接与容量", label="管理台 IP 封禁时长",
         hint="管理台封禁时长（分钟）；被误封时到「安全封禁」页解除。",
         recommend="10", effect="live"),
    dict(key="web_account_lock_threshold", group="连接与容量", label="管理台账号锁定阈值",
         hint="管理台账号失败次数达到该值锁定，防止针对管理员账号的离线猜测。",
         recommend="5", effect="live"),
    dict(key="web_account_lock_minutes", group="连接与容量", label="管理台账号锁定时长",
         hint="锁定时长（分钟）；管理员被锁时需要用另一管理员账号在「安全封禁」页解除。",
         recommend="10", effect="live"),

    # ---------------- 管理与密钥 ----------------
    dict(key="web_host", group="管理与密钥", label="管理台监听地址",
         hint="127.0.0.1 仅本机访问最安全；需局域网访问时改 0.0.0.0 并配合 IP 白名单与防火墙规则。",
         recommend="127.0.0.1", effect="web"),
    dict(key="web_port", group="管理与密钥", label="管理台端口",
         hint="管理台 HTTP/HTTPS 端口，改后地址栏要跟着改；不要与 SFTP / FTP 端口重复。",
         recommend="8080", effect="web"),
    dict(key="web_https", group="管理与密钥", label="启用 HTTPS",
         hint="管理台走 TLS，需要证书；局域网内也建议开启，避免管理员密码明文过网。",
         recommend="勾选", effect="web"),
    dict(key="web_allowed_ips", group="管理与密钥", label="管理台 IP 白名单",
         hint="逗号或换行分隔的 IP / 网段，只有命中白名单的来源能打开管理台。留空表示不限制。",
         recommend="公司出口网段，如 192.168.1.0/24", effect="web"),

    # ---------------- 安全告警 ----------------
    dict(key="alert_webhook_url", group="安全告警", label="Webhook 地址",
         hint="支持企业微信 / 钉钉 / 飞书机器人或自建 HTTP 接口，异常事件推送到该地址。",
         recommend="运维群机器人地址", effect="live"),
    dict(key="alert_webhook_secret", group="安全告警", label="Webhook 签名密钥",
         hint="填了会按密钥对请求体做 HMAC 签名，接收端可据此校验来源。",
         recommend="留空或随机长串", effect="live"),
    dict(key="alert_smtp_host", group="安全告警", label="SMTP 服务器",
         hint="邮件告警的发送服务器；企业邮箱一般要求授权码而非登录密码。",
         recommend="smtp.exmail.qq.com", effect="live"),
    dict(key="alert_smtp_port", group="安全告警", label="SMTP 端口",
         hint="587 走 STARTTLS，465 走 SSL，25 明文（很多服务器已封）。",
         recommend="587", effect="live"),
    dict(key="alert_smtp_tls", group="安全告警", label="SMTP 加密方式",
         hint="与端口配套选择：587 选 STARTTLS、465 选 SSL；两者不匹配会一直连接失败。",
         recommend="STARTTLS", effect="live"),
    dict(key="alert_smtp_user", group="安全告警", label="SMTP 账号",
         hint="发信账号，通常等于发件邮箱地址。",
         recommend="alert@your-domain.com", effect="live"),
    dict(key="alert_smtp_password", group="安全告警", label="SMTP 密码 / 授权码",
         hint="保存后页面不回显；企业邮箱请填客户端授权码。",
         recommend="邮箱客户端授权码", effect="live"),
    dict(key="alert_smtp_to", group="安全告警", label="告警收件人",
         hint="多个收件人用逗号分隔；建议填值班邮箱而不是个人邮箱。",
         recommend="ops@your-domain.com", effect="live"),
    dict(key="alert_min_interval", group="安全告警", label="告警抑制间隔（秒）",
         hint="同类告警在该间隔内只发一次，避免爆破时把邮箱打爆。",
         recommend="300", effect="live"),
    dict(key="alert_min_severity", group="安全告警", label="最低告警等级",
         hint="只发该等级及以上的告警：P1 紧急（账号锁定 / 批量破坏 / 防火墙失效 / 服务停止）、P2 重要（IP 封禁 / 磁盘不足 / 备份失败 / 审计积压）、P3 提示（永久封禁 / 高频拒绝汇总）。填 P3 表示全部都发。",
         recommend="P3", effect="live"),
    dict(key="metrics_token", group="监控与可观测性", label="/metrics 访问令牌",
         hint="/metrics 与 /healthz 供 Prometheus、负载均衡探针拉取。令牌留空表示不校验（内网可用）；填写后需带 ?token=xxx 或 Authorization: Bearer xxx。",
         recommend="留空", effect="live"),

    # ---------------- 告警阈值与值班（2.0.11） ----------------
    dict(key="threshold_disk_free_mb", group="安全告警", label="告警阈值：账号组磁盘剩余（MB）",
         hint="任意账号组所在盘剩余低于该值即发 P2 告警，填 0 表示不告警；建议按单盘容量取 5%~10%。",
         recommend="2048", effect="live"),
    dict(key="threshold_audit_pending", group="安全告警", label="告警阈值：审计未落账积压（条）",
         hint="待补写审计条数超过该值发 P2 告警；短时抖动正常，建议不低于 200，填 0 表示不告警。",
         recommend="500", effect="live"),
    dict(key="threshold_auth_fail_5m", group="安全告警", label="告警阈值：5 分钟认证失败（次）",
         hint="最近 5 分钟认证失败事件超过该值发 P3 提示，通常意味着有人在爆破；填 0 表示不告警。",
         recommend="50", effect="live"),
    dict(key="threshold_alert_queue", group="安全告警", label="告警阈值：告警队列深度（条）",
         hint="发送队列积压超过该值发 P3 提示，多半是 Webhook / SMTP 通道卡住；上限 200。",
         recommend="50", effect="live"),
    dict(key="alert_p1_bypass_silence", group="安全告警", label="静默期间仍发 P1",
         hint="勾选后维护窗口静默仍然放行 P1 紧急告警（账号锁定 / 批量破坏 / 防火墙失效 / 服务停止）；默认不勾选，与 2.0.6 行为一致。",
         recommend="按需勾选", effect="live"),
    dict(key="alert_rota_enabled", group="安全告警", label="启用值班轮值收件人",
         hint="勾选后邮件告警按轮值表按周轮换收件人；轮值表为空或未勾选时仍用上面的「告警收件人」。",
         recommend="未启用时用固定收件人", effect="live"),
    dict(key="alert_rota_members", group="安全告警", label="值班轮值表",
         hint="每行一个邮箱（也可用逗号分隔），按 ISO 周从第一行开始轮换；建议与「告警收件人」保持一致口径。",
         recommend="ops-a@your-domain.com", effect="live"),
    dict(key="alert_rota_offset", group="安全告警", label="轮值起始偏移（周）",
         hint="用来把轮值周期对齐到你们的实际排班，填 0 表示本周从轮值表第一人开始。",
         recommend="0", effect="live"),

    # ---------------- 配额与并发（2.0.8） ----------------
    dict(key="quota_mode", group="配额与并发", label="配额判定口径",
         hint="账号组空间配额怎么判：宽松（超了也放行并记告警，适合「先别断业务」）、"
              "标准（默认，统计还没扫完时保守放行）、严格（统计没扫完就直接拒绝写入，杜绝写超）。",
         recommend="standard", effect="live"),

    # ---------------- 审计与合规报表（2.0.3） ----------------
    dict(key="report_dir", group="审计与合规报表", label="报表存放目录",
         hint="生成好的 Excel / HTML / PDF 落在数据目录下的这个子目录，管理台「审计报表」页可直接下载。",
         recommend="reports", effect="live"),
    dict(key="report_schedule_enabled", group="审计与合规报表", label="定时生成报表",
         hint="开启后，每月（或每周 / 每季度）在指定日期自动生成一份并投递到已配置的邮件或 Webhook。",
         recommend="未启用时手工生成", effect="live"),
    dict(key="report_schedule_period", group="审计与合规报表", label="定时报表周期",
         hint="week=本周、month=本月、quarter=本季度；报表区间从周期起点到生成当天。",
         recommend="month", effect="live"),
    dict(key="report_schedule_day", group="审计与合规报表", label="定时生成日（1-28）",
         hint="每月几号自动生成；建议错开月初 1 号，避免和自动备份抢磁盘 IO。",
         recommend="1", effect="live"),

    # ---------------- 回收站 / 版本 / 扫描 ----------------
    dict(key="recycle_enabled", group="回收站、版本备份与上传扫描", label="启用回收站",
         hint="删除的文件先移入回收站，误删可恢复；关闭后删除即不可恢复。",
         recommend="勾选", effect="live"),
    dict(key="recycle_retention_days", group="回收站、版本备份与上传扫描", label="回收站保留天数",
         hint="超期由维护线程清理，同时释放磁盘；与「磁盘剩余不足」联动，空间紧张时可缩短。",
         recommend="30", effect="live"),
    dict(key="recycle_single_max_mb", group="回收站、版本备份与上传扫描", label="回收站单文件上限（MB）",
         hint="超过该大小的文件删除时直接删掉不进回收站，避免大文件把回收站撑满。",
         recommend="2048", effect="live"),
    dict(key="pending_keep_days", group="回收站、版本备份与上传扫描", label="未完成上传保留天数",
         hint="断线留下的半截文件与记录保留多久；过短会让慢速续传丢失进度。",
         recommend="7", effect="live"),
    dict(key="pending_auto_delete", group="回收站、版本备份与上传扫描", label="到期连残留文件一起删",
         hint="勾选后清理记录时同步删除磁盘上的半截文件；不勾选只删记录、文件留在原处。",
         recommend="勾选", effect="live"),
    dict(key="resume_ttl_hours", group="回收站、版本备份与上传扫描", label="续传会话保留小时数",
         hint="断点续传的会话与残片按小时对账，超过该时长即视为过期（1~720 小时）；"
              "短于网络中断后的常见重试间隔会让续传失效。",
         recommend="72", effect="live"),
    dict(key="expire_warn_days", group="账号生命周期", label="到期前提醒天数",
         hint="账号进入「还有 N 天到期」区间时发一次 P3 提醒（站内 + 已配置邮件 / Webhook），"
              "同一账号只提醒一次；到期当天由维护任务自动停用，数据保留、可恢复。",
         recommend="7", effect="live"),
    dict(key="idle_days", group="账号生命周期", label="空置判定天数",
         hint="按「最后登录 + 审计里最后一次活动」判断，超过该天数没动静的启用账号会进入空置清单；"
              "只在月底使用的账号建议把天数调大。",
         recommend="90", effect="live"),
    dict(key="lifecycle_auto_disable_idle", group="账号生命周期", label="自动停用空置账号",
         hint="默认关闭，只在页面上列出建议。开启后每轮维护会把空置账号停用并写审计「原因：空置」，"
              "请先把空置天数调到明显大于业务周期。",
         recommend="不勾选", effect="live"),
    dict(key="retention_default_days", group="存储与保留", label="全局文件保留天数",
         hint="账号组没单独设保留天数时用这个值。0 表示不启用保留策略（默认 0，升级后不会自动删任何文件）；"
              "启用后到期文件先进回收站，再按回收站保留期清理。",
         recommend="0", effect="live"),
    dict(key="version_backup", group="回收站、版本备份与上传扫描", label="启用版本备份",
         hint="覆盖上传前先留旧版本，误覆盖可回滚；与「版本历史」页配套使用。",
         recommend="勾选", effect="live"),
    dict(key="version_keep", group="回收站、版本备份与上传扫描", label="版本保留份数",
         hint="每个文件保留的历史版本数量，超出删最旧；大文件多时适当降低以省磁盘。",
         recommend="10", effect="live"),
    dict(key="version_strict", group="回收站、版本备份与上传扫描", label="版本备份失败即拒绝上传",
         hint="严格模式下备份失败就不允许覆盖，保证「一定能回滚」；磁盘紧张时可能挡住正常上传。",
         recommend="不勾选（磁盘充足时可勾选）", effect="live"),
    dict(key="snapshot_max_mb", group="回收站、版本备份与上传扫描", label="单文件版本快照上限（MB）",
         hint="超过该体积的文件覆盖时跳过版本快照（不复制整份），并留一条 version_skip_large 审计，"
              "避免 10 GB 级文件每次上传都整份复制。填 0 表示不限；勾了「备份失败即拒绝上传」时，"
              "超限会直接拒绝覆盖。",
         recommend="2048", effect="live"),
    dict(key="upload_scan", group="回收站、版本备份与上传扫描", label="启用上传扫描",
         hint="上传完成后检查文件头，识别可执行文件伪装成文档的情况。",
         recommend="勾选", effect="live"),
    dict(key="upload_scan_action", group="回收站、版本备份与上传扫描", label="扫描命中后的动作",
         hint="隔离会移入隔离目录并拒绝保留；仅告警则保留文件但记审计（扫描是异步的，"
              "文件先落盘，所以「仅告警」意味着威胁文件留在原处）。填错按隔离处理。",
         recommend="隔离", effect="live"),

    # ---------------- 品牌与外观 ----------------
    dict(key="brand_product", group="品牌与外观", label="产品名",
         hint="显示在登录页、侧栏与页面标题；改后不影响目录与账号数据。",
         recommend="公司内部文件交换平台", effect="live"),
    dict(key="brand_company", group="品牌与外观", label="公司名",
         hint="显示在登录页副标题与页脚。",
         recommend="公司全称", effect="live"),
    dict(key="brand_tagline", group="品牌与外观", label="标语",
         hint="一句话说明用途，显示在登录页主标题下方。",
         recommend="安全、可审计的内网文件交换", effect="live"),
    dict(key="brand_kicker", group="品牌与外观", label="眉标",
         hint="登录页顶部的小字标签，例如部门名或系统代号。",
         recommend="IT 运维中心", effect="live"),

    # ---------------- 来源地域 ----------------
    dict(key="geo_mode", group="来源地域与连接记录", label="来源地域限制",
         hint="「关闭」不做地域判断；「仅中国大陆」拒绝境外来源；「仅白名单 IP」只放行 geo_allow.txt 里的地址。",
         recommend="仅中国大陆（有境外同事时选关闭）", effect="live"),
    dict(key="geo_log_policy", group="来源地域与连接记录", label="连接记录粒度",
         hint="记录被拒来源的详细程度；扫描量大时用「汇总」避免日志被刷满。",
         recommend="汇总", effect="live"),

    # ---------------- 磁盘保护与自动备份 ----------------
    dict(key="min_free_mb", group="磁盘保护与自动备份", label="磁盘剩余告警阈值（MB）",
         hint="剩余空间低于该值时在总览与体检页告警，并阻止会让空间继续变小的操作。",
         recommend="2048", effect="live"),
    dict(key="auto_backup_enabled", group="磁盘保护与自动备份", label="每日自动备份",
         hint="按设定时间把数据库、配置与必要密钥打包到备份目录，落盘不下载。",
         recommend="勾选", effect="live"),
    dict(key="auto_backup_hour", group="磁盘保护与自动备份", label="执行时刻（0-23）",
         hint="建议放在业务空档（如凌晨 3 点）；当天只跑一次，服务重启不会重复备份。",
         recommend="3", effect="live"),
    dict(key="auto_backup_keep", group="磁盘保护与自动备份", label="保留份数",
         hint="超出份数自动删除最旧备份；按恢复窗口需要设置，一般 7 份够用。",
         recommend="7", effect="live"),
    dict(key="auto_backup_dir", group="磁盘保护与自动备份", label="备份目录",
         hint="相对数据目录的子目录名；建议放在与数据盘不同的物理盘上，避免整盘故障一起丢。",
         recommend="backups", effect="live"),
    # 2.1.0
    dict(key="backup_verify_enabled", group="磁盘保护与自动备份", label="备份后自动验真",
         hint="每次自动备份后用临时目录真恢复一遍（不动生产数据），结论写进备份台账。"
              "关掉后新备份只会显示「未验真」，不会自动告诉你它是不是坏的。",
         recommend="勾选", effect="live"),
    dict(key="backup_verify_stale_hours", group="磁盘保护与自动备份", label="备份过期阈值（小时）",
         hint="最新一份备份超过该小时数没有更新就发 P2 告警；建议至少大于两倍备份间隔（默认 36）。",
         recommend="36", effect="live"),
    # 2.1.26：按周还原演练（最新 + 最旧各测一份）
    dict(key="backup_drill_enabled", group="磁盘保护与自动备份", label="按周还原演练",
         hint="每隔若干天自动挑备份目录里「最新一份 + 最旧一份」各做一次真恢复演练"
              "（解包到临时目录、核对表结构与条数、加载主机密钥），生产数据不动。"
              "高频验真只测最新那份，最旧那份最容易悄悄坏掉，所以这里要单独测一次。"
              "失败发 P1，超过两倍周期没跑成功发 P2。",
         recommend="勾选", effect="live"),
    dict(key="backup_drill_days", group="磁盘保护与自动备份", label="还原演练周期（天）",
         hint="每隔多少天做一次周演练（1–90，默认 7）。改小只影响下一次该跑的时间点，"
              "不会立刻触发；手动在备份页验真不受这里限制。",
         recommend="7", effect="live"),
    # 2.1.21：异地留档提醒
    dict(key="backup_offsite_days", group="磁盘保护与自动备份", label="异地留档提醒周期（天）",
         hint="备份只在本机，机器坏 / 中勒索就一起没了。台账记「上次拷到别处是哪天」，"
              "超过该天数没登记就发 P2 提醒；填 0 关掉这条提醒（不改变备份本身）。"
              "登记入口在「数据备份」页的备份台账里。",
         recommend="7", effect="live"),

    # ---------------- 自愈与看门狗（2.1.1） ----------------
    dict(key="watchdog_enabled", group="自愈与看门狗", label="启用看门狗拉起",
         hint="计划任务每 5 分钟看一次心跳，超时就把服务拉起来。关掉后「卡死自动恢复」失效，"
              "只能人工重启。",
         recommend="勾选", effect="live"),
    dict(key="watchdog_stale_minutes", group="自愈与看门狗", label="心跳超时阈值（分钟）",
         hint="心跳每 30 秒一次，超过该时长没有任何心跳就判定卡死并拉起；"
              "建议 3 分钟，太小会在大文件传输把线程占满时误判。",
         recommend="3", effect="live"),

    # ---------------- 完整性对账（2.1.2） ----------------
    dict(key="integrity_enabled", group="完整性对账", label="启用完整性体检",
         hint="体检内容包括数据库 quick_check、审计链逐行复核、快照/回收站/未完成上传三方对账。"
              "关掉后「运行体检」页仍可手动跑一次，但不会自动跑、也不会发告警。",
         recommend="勾选", effect="live"),
    dict(key="integrity_daily", group="完整性对账", label="每天自动体检一次",
         hint="维护线程每小时醒一次，这里控制「每个自然日只跑一次」。"
              "体检是只读的，不会删任何文件；发现偏差默认只报告，清理要先看清单再决定。",
         recommend="勾选", effect="live"),

    # ---------------- 健康日报（2.1.3） ----------------
    dict(key="daily_report_enabled", group="健康日报", label="每天生成健康日报",
         hint="把可用性、传输、容量、异常、备份与完整性压成一份按天存档的 JSON，"
              "总览页一张卡片直接看。关掉后不再自动生成，已有历史仍可在页面查看。",
         recommend="勾选", effect="live"),
    dict(key="daily_report_hour", group="健康日报", label="生成时刻（0-23 点）",
         hint="维护线程每小时醒一次，到点且当天还没有日报时才生成，跨重启不会重复生成。"
              "建议放在早上上班前（默认 7 点），开局先看一眼昨天的账。",
         recommend="7", effect="live"),
]

ITEMS_BY_KEY = {item["key"]: item for item in ITEMS}
GROUPS = []
for _item in ITEMS:
    if _item["group"] not in GROUPS:
        GROUPS.append(_item["group"])


def effect_label(effect):
    """把生效方式翻成页面上的短句。"""
    return EFFECT_LABELS.get(effect, "保存即生效")


def get(key):
    """取单个字段的元数据；未登记的字段返回 None。"""
    return ITEMS_BY_KEY.get(key)


def explain(key):
    """单字段的一行说明（设置页提示与文档共用）。"""
    item = ITEMS_BY_KEY.get(key)
    if not item:
        return ""
    return "%s：%s 推荐值 %s；%s。" % (
        item["label"], item["hint"], item["recommend"], effect_label(item["effect"]))


def grouped():
    """按卡片分组返回 [(组名, [条目...]), ...]，供模板直接遍历。"""
    return [(name, [item for item in ITEMS if item["group"] == name]) for name in GROUPS]


def changed_keys(old, new):
    """对比保存前后的值，返回真正发生变化的已登记字段（按 ITEMS 顺序）。"""
    result = []
    for item in ITEMS:
        key = item["key"]
        if key not in new:
            continue
        before = "" if old.get(key) is None else str(old.get(key))
        after = "" if new.get(key) is None else str(new.get(key))
        if before != after:
            result.append(key)
    return result


def summarize(old, new):
    """把变更整理成 [{effect, label, keys, labels}]，供保存提示使用（#55）。"""
    changed = changed_keys(old, new)
    buckets = {}
    for key in changed:
        item = ITEMS_BY_KEY[key]
        buckets.setdefault(item["effect"], []).append(item)
    out = []
    for effect in EFFECT_ORDER:
        if effect in buckets:
            items = buckets[effect]
            out.append({
                "effect": effect,
                "label": effect_label(effect),
                "keys": [i["key"] for i in items],
                "labels": [i["label"] for i in items],
            })
    return out


def describe_changes(old, new):
    """生成一句人能读懂的变更摘要；没有变化返回空串。"""
    summary = summarize(old, new)
    if not summary:
        return ""
    total = sum(len(item["keys"]) for item in summary)
    parts = []
    for bucket in summary:
        names = "、".join(bucket["labels"][:4])
        if len(bucket["labels"]) > 4:
            names += " 等 %d 项" % len(bucket["labels"])
        parts.append("%s：%s" % (bucket["label"], names))
    head = "本次共修改 %d 项配置。" % total
    if any(bucket["effect"] != "live" for bucket in summary):
        tail = "标注「需重启」的项目在对应服务重启后才生效，重启期间该协议的在线连接会断开。"
    else:
        tail = "全部为保存即生效，无需重启任何服务。"
    return head + "；".join(parts) + "。" + tail


def restart_targets(old, new):
    """本次变更涉及的、需要重启的服务集合（去重保序）。"""
    order = []
    for bucket in summarize(old, new):
        if bucket["effect"] in {"sftp", "ftp", "web"} and bucket["effect"] not in order:
            order.append(bucket["effect"])
    return order


# ---------------------------------------------------------------- 监听变更留痕（2.1.51）
LISTEN_KEYS = (
    ("sftp_host", "SFTP 监听地址"),
    ("sftp_port", "SFTP 端口"),
    ("ftp_host", "FTP 监听地址"),
    ("ftp_port", "FTP 端口"),
    ("web_host", "管理台监听地址"),
    ("web_port", "管理台端口"),
)


def _plain(value) -> str:
    """把设置值压成可比较的短字符串：None 当空串，去首尾空白；不做类型改写。"""
    return "" if value is None else str(value).strip()


def listen_diff(old, new):
    """2.1.51：保存设置时把「监听地址 / 端口」这几项的变化单独列出来。

    为什么单列：某次升级后端口被写成了 62871 / 62872，根因至今没定位到，症结是
    审计只写「修改系统设置」，不记是哪一项、从什么改成了什么。这里只做比对，
    不改任何值；没有变化返回空列表。
    """
    out = []
    for key, label in LISTEN_KEYS:
        if key not in new:
            continue
        before, after = _plain(old.get(key)), _plain(new.get(key))
        if before != after:
            out.append("%s %s → %s" % (label, before or "（空）", after or "（空）"))
    return out


# ---------------------------------------------------------------- 生效值可核验（2.1.35）
def _display(key, value):
    """把值翻成页面上能看的短句；密钥类只说「配没配、几个字符」，URL 类只留 host + 末 4 位。"""
    text = "" if value is None else str(value)
    if text == "":
        return "（空）"
    if any(word in key for word in SECRET_WORDS):
        return "已配置（不显示明文，共 %d 字符）" % len(text)
    if _looks_url(key, text):
        return url_display(text)
    return text


def audit_rows(values, stored=None):
    """安全相关项的「当前生效值 / 来源 / 影响什么」。

    :param values: ``db.get_settings()`` 的返回值（默认值已合并，等于运行时真用的值）
    :param stored: ``db.get_setting_rows()`` 的返回值（库里真正存过的键值），
                   用来判断这项是「出厂默认」还是「被人改过」。拿不到就传 None，
                   此时一律标「默认」，不猜。
    """
    stored = stored or {}
    rows = []
    for item in ITEMS:
        if item["group"] not in AUDIT_GROUPS:
            continue
        key = item["key"]
        default = "" if key not in DEFAULT_SETTINGS else str(DEFAULT_SETTINGS[key])
        current = values.get(key, default)
        changed = key in stored and str(stored.get(key)) != default
        rows.append({
            "key": key,
            "label": item["label"],
            "group": item["group"],
            "current_text": _display(key, current),
            "default_text": _display(key, default),
            "changed": changed,
            "source": "changed" if changed else "default",
            "source_text": "已改（非默认）" if changed else "默认",
            "effect": item["effect"],
            "effect_text": effect_label(item["effect"]),
            "hint": item["hint"],
        })
    return rows


def audit_groups(rows):
    """按 AUDIT_GROUPS 的顺序把行分好组，供模板直接遍历。"""
    out = []
    for name in AUDIT_GROUPS:
        bucket = [row for row in rows if row["group"] == name]
        if bucket:
            out.append((name, bucket))
    return out


def audit_summary(rows):
    """一句话汇总：一共几项、其中几项被改过、几项还是默认。"""
    total = len(rows)
    changed = sum(1 for row in rows if row["changed"])
    return {"total": total, "changed": changed, "default": total - changed,
            "text": "共 %d 项安全相关配置：%d 项被改过、%d 项仍为默认。" % (
                total, changed, total - changed)}


# ---------------------------------------------------------------- 排队时长 vs 客户端超时（2.1.49）
# 2.1.49（ROADMAP）：真机里服务端排队等待 5 秒、客户端常在 4.98 秒左右先自己断开，
# 服务端只落一条「准入排队 取消」，现场看像「登录失败但查不到原因」。
# 这一版不改任何排队行为（是否缩短等待、还是放宽客户端，等作者拍板），
# 只把两者关系摊在设置页上，并给一句能直接照做的建议。
CLIENT_TIMEOUT_DEFAULT_SEC = 4.98
# 留一点余量：客户端掐断通常在超时那一刻，贴着边界设值等于随机输赢
ADMISSION_SAFE_MARGIN_SEC = 0.5


def _num(value):
    """把秒数写成「5」或「4.5」这种不带多余零的形式。

    2.1.50（Muse 2.1.49 复审尾巴）：非有限值（``inf`` / ``-inf`` / ``NaN``）
    一律写成 ``0``——``int(inf)`` 会抛 ``OverflowError``，而这里是给页面渲染用的，
    宁可显示一个不漂亮的值也不能让设置页 500。
    """
    number = float(value)
    if not math.isfinite(number):
        return "0"
    if abs(number - int(number)) < 1e-9:
        return "%d" % int(number)
    return ("%.2f" % number).rstrip("0").rstrip(".")


def admission_wait_advice(wait_seconds, client_timeout_sec=CLIENT_TIMEOUT_DEFAULT_SEC):
    """排队等待时长与客户端连接超时的关系，一句话 + 一句可执行建议。

    返回 dict：
    - ``level``：``ok``（排队在客户端超时之内，或本来就不排队）/ ``warn``（等于或超过客户端超时）；
    - ``wait`` / ``client_timeout`` / ``safe_max``：实际参与判断的三个秒数；
    - ``would_cancel``：当前设置是否落在「客户端先断、服务端只记取消」的那一侧；
    - ``text``：设置页直接显示的整句中文；
    - ``advice``：短句建议（表格 / 日报复用）。

    取值非法（None、非数字、负数、`NaN`、`inf`）时按 0 处理，并按「不排队」给文案，
    不猜用户想填多少。`client_timeout_sec` 非法（同上，或 ≤0）时回落到默认 4.98 秒。
    """
    try:
        wait = float(str(wait_seconds))
    except (TypeError, ValueError):
        wait = 0.0
    if not math.isfinite(wait) or wait < 0:  # NaN / inf / -inf / 负数
        wait = 0.0
    try:
        limit = float(str(client_timeout_sec))
    except (TypeError, ValueError):
        limit = CLIENT_TIMEOUT_DEFAULT_SEC
    if not math.isfinite(limit) or limit <= 0:  # 2.1.50：NaN/inf/负数一律回落默认
        limit = CLIENT_TIMEOUT_DEFAULT_SEC
    safe_max = limit - ADMISSION_SAFE_MARGIN_SEC
    if safe_max < 0:
        safe_max = 0.0
    base = {"wait": wait, "client_timeout": limit, "safe_max": safe_max}
    if wait <= 0:
        base.update({
            "level": "ok",
            "would_cancel": False,
            "text": "当前为 0 秒：并发满时立刻拒绝，客户端马上拿到「并发已满」的明确结果，"
                    "不会出现「等一会儿连接就没了」的静默取消。",
            "advice": "并发满时立刻拒绝（原因最直白）",
        })
        return base
    if wait > safe_max:
        base.update({
            "level": "warn",
            "would_cancel": True,
            "text": "当前排队 %s 秒，不小于客户端默认连接超时 %.2f 秒（留 %.1f 秒余量后建议不超过 %s 秒）："
                    "并发满时客户端往往在 %s 秒前就自己断开，服务端只留一条「准入排队 取消」，"
                    "现场看起来像登录失败却查不到原因。建议改成 %s 秒以内（例如 4 秒），"
                    "或先把客户端的连接超时调到大于 %s 秒再调大这里；不想等就直接设 0 秒，"
                    "拒绝原因更直白。" % (_num(wait), limit, ADMISSION_SAFE_MARGIN_SEC,
                                          _num(safe_max), _num(limit), _num(safe_max),
                                          _num(limit)),
            "advice": "排队时长要短于客户端超时，建议不超过 %s 秒" % _num(safe_max),
        })
        return base
    base.update({
        "level": "ok",
        "would_cancel": False,
        "text": "当前排队 %s 秒，客户端默认连接超时约 %.2f 秒，还有 %s 秒余量：并发满时客户端"
                "要么等到空位、要么收到明确的「并发已满」，不会先自己断开而只剩一条「取消」。" % (
                    _num(wait), limit, _num(limit - wait)),
        "advice": "排队 %s 秒 < 客户端超时 %.2f 秒，留有余量" % (_num(wait), limit),
    })
    return base


