"""Windows 防火墙管理：管理台放行，以及按 IP 封禁 SFTP 来源。"""
from __future__ import annotations

import ipaddress
import logging
import os
import re
import subprocess

log = logging.getLogger("firewall")
MANAGEMENT_RULE = "唯识科技SFTP 管理台"
BLOCK_RULE_PREFIX = "唯识科技SFTP 封禁 "


def _netsh(args: list[str]) -> tuple[bool, str]:
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    exe = os.path.join(system_root, "System32", "netsh.exe")
    if not os.path.exists(exe):
        exe = "netsh"
    try:
        proc = subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            encoding="oem",
            errors="replace",
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:  # pragma: no cover - 依赖 Windows 环境
        log.error("netsh 执行失败：%s", exc)
        return False, str(exc)
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        log.warning("netsh 返回 %s：%s", proc.returncode, output)
        # netsh 失败时会带上几百行用法说明，界面只展示第一行原因
        first = next((line.strip() for line in output.splitlines() if line.strip()), "")
        brief = first[:200] or f"netsh 返回码 {proc.returncode}"
        return False, brief
    return True, output


def remove_management_rule() -> tuple[bool, str]:
    return _netsh(["advfirewall", "firewall", "delete", "rule",
                   f"name={MANAGEMENT_RULE}"])


def normalize_remote_ips(raw: str) -> str:
    """把设置里的“IP/CIDR 列表”转成 netsh remoteip 能接受的形式。

    netsh 对 IPv4 的 CIDR 可以接受（如 192.168.0.0/16），但不接受带前缀的
    IPv6（::1/128 会报“指定的 IP 地址或地址关键字无效”）。为避免服务端在
    非英文/旧版本 Windows 上再踩同类坑，这里只保留 IPv4 条目，IPv6 交给
    Windows 默认的环回规则处理。
    全部被跳过时返回空字符串，调用方按 any 处理。
    """
    tokens = [t.strip() for t in re.split(r"[,;\s]+", raw or "") if t.strip()]
    kept: list[str] = []
    for token in tokens:
        try:
            net = ipaddress.ip_network(token, strict=False)
        except ValueError:
            log.warning("忽略无法解析的防火墙来源地址：%s", token)
            continue
        if net.version != 4:
            log.info("netsh 规则不写入 IPv6 来源 %s（环回默认放行）", token)
            continue
        kept.append(token if "/" in token else str(net.network_address))
    return ",".join(dict.fromkeys(kept))


def enable_management_rule(port: int, remote_ips: str = "") -> tuple[bool, str]:
    """重建管理台入站规则；remote_ips 为空时沿用原来的任意来源。"""
    remove_management_rule()
    args = [
        "advfirewall", "firewall", "add", "rule",
        f"name={MANAGEMENT_RULE}",
        "dir=in", "action=allow", "protocol=TCP", f"localport={int(port)}",
        "profile=any",
        "description=唯识科技SFTP 管理台（局域网访问）",
    ]
    remote_ips = normalize_remote_ips(remote_ips)
    if remote_ips:
        args.append(f"remoteip={remote_ips}")
    ok, msg = _netsh(args)
    if ok:
        log.info("已添加管理台防火墙规则：TCP %s remote=%s", port, remote_ips or "any")
    return ok, msg


_STATE_RE = re.compile(r"(?:state|status|状态)\s*[:：]?\s*(on|off|启用|禁用|打开|关闭)", re.IGNORECASE)
_STATE_ON = {"on", "启用", "打开"}

_REG_KEYS = ("DomainProfile", "StandardProfile", "PublicProfile")


def _registry_state() -> list[bool] | None:
    """直接读注册表判断三档配置文件是否开启，绕开 netsh 的多语言输出差异。"""
    try:
        import winreg
    except ImportError:  # pragma: no cover - 非 Windows
        return None
    path = r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy"
    states: list[bool] = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as root:
            for name in _REG_KEYS:
                try:
                    with winreg.OpenKey(root, name) as sub:
                        value, _ = winreg.QueryValueEx(sub, "EnableFirewall")
                        states.append(int(value) == 1)
                except OSError:
                    states.append(False)
    except OSError:
        return None
    return states


def firewall_enabled() -> tuple[bool, str]:
    states = _registry_state()
    if states is not None:
        return any(states), "注册表：" + ",".join("开" if s else "关" for s in states)
    ok, msg = _netsh(["advfirewall", "show", "allprofiles", "state"])
    if not ok:
        return False, msg
    values = [v.strip().lower() for v in _STATE_RE.findall(msg)]
    if values:
        return any(v in _STATE_ON for v in values), msg
    # 最后的兜底：老版本 netsh 可能只有 "On"/"ON" 单独成段
    lines = [line.strip().lower() for line in msg.splitlines()]
    return any(line in {"on", "启用", "打开"} for line in lines), msg


def rule_exists(name: str) -> tuple[bool, str]:
    ok, msg = _netsh(["advfirewall", "firewall", "show", "rule", f"name={name}"])
    return ok, msg


def verify_block(ip: str, port: int) -> tuple[bool, str]:
    """验证封禁是否真的落到防火墙；非公网地址按“跳过”处理。"""
    if not _is_public_ip(ip):
        return True, "非公网地址，跳过防火墙校验"
    enabled, state_msg = firewall_enabled()
    if not enabled:
        return False, "Windows 防火墙未开启，自动封禁规则不会生效"
    exists, _ = rule_exists(_rule_name(ip))
    if not exists:
        return False, "封禁规则未找到"
    return True, "防火墙封禁已生效"


def _rule_name(ip: str) -> str:
    return BLOCK_RULE_PREFIX + ip.replace(":", "_")


def _is_public_ip(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def block_ip(ip: str, port) -> tuple[bool, str]:
    """为公网来源 IP 添加入站 Block 规则；port 支持 int 或 netsh 端口串（如 21,30000-30001）。"""
    if not _is_public_ip(ip):
        return True, "非公网地址，跳过防火墙封禁"
    name = _rule_name(ip)
    spec = str(port).strip() or "21"
    # 先删旧规则，避免重复名称导致 add 失败
    _netsh(["advfirewall", "firewall", "delete", "rule", f"name={name}"])
    ok, msg = _netsh([
        "advfirewall", "firewall", "add", "rule",
        f"name={name}", "dir=in", "action=block", "protocol=TCP",
        f"localport={spec}", f"remoteip={ip}", "profile=any",
        f"description=唯识科技SFTP 自动封禁 {ip}",
    ])
    return ok, msg


def unblock_ip(ip: str) -> tuple[bool, str]:
    if not _is_public_ip(ip):
        return True, "非公网地址，跳过"
    return _netsh(["advfirewall", "firewall", "delete", "rule",
                   f"name={_rule_name(ip)}"])


def clear_block_rules() -> tuple[bool, str]:
    """删除本程序创建的自动封禁规则；不触碰用户自己的防火墙规则。"""
    return _netsh(["advfirewall", "firewall", "delete", "rule",
                   f"name={BLOCK_RULE_PREFIX}*"])
