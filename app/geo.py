"""来源地域 / 来源 IP 白名单过滤：离线 CIDR 列表判定，不依赖在线服务。

三种模式（设置项 geo_mode）：
- `off` ：不限制；
- `cn`  ：仅允许中国大陆来源（内置列表）+ 数据目录 `geo_allow.txt` 的追加网段；
- `ip`  ：仅允许 `geo_allow.txt` 里显式列出的网段，相当于服务级来源白名单。

私网、回环、链路本地永远放行，避免内网客户端与健康检查被误杀。
判定用「排序区间 + 二分」，单次查询微秒级。

注意：这是降低扫描噪声的手段，不是安全边界；真正的边界应该做在路由器/防火墙上。
"""
from __future__ import annotations

import logging
import bisect
import ipaddress
import threading
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR, RESOURCE_DIR

log = logging.getLogger("geo")

# 内置列表可能出现在两个位置：源码运行时 app/data，打包后 data（见 build.spec）
_CN_CANDIDATES = (
    RESOURCE_DIR / "data" / "cn_ip_list.txt",
    Path(__file__).resolve().parent / "data" / "cn_ip_list.txt",
)
EXTRA_PATH = DATA_DIR / "geo_allow.txt"

_cache: dict[tuple[str, str], tuple[bool, str]] = {}

# 「永远放行」的来源：回环、链路本地、RFC1918 内网与运营商级 NAT（100.64.0.0/10）。
# 这里不用 IPv4Address.is_private：它会把 192.0.2.0/24、198.51.100.0/24、203.0.113.0/24
# 这类文档保留段也算成私有，导致真实公网来源被误判成内网、提示「不需要加入白名单」。
_LOCAL_V4 = tuple(ipaddress.ip_network(n) for n in
                  ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"))


def is_local(addr) -> bool:
    """判断来源是否属于不受地域限制影响的内网 / 本机地址。"""
    if addr.is_loopback or addr.is_link_local:
        return True
    if addr.version == 4:
        return any(addr in net for net in _LOCAL_V4)
    return False


def _read_cidr_file(path: Path) -> list:
    nets = []
    try:
        with path.open("r", encoding="utf-8-sig", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                try:
                    if "/" not in line and "-" in line:
                        a, b = [p.strip() for p in line.split("-", 1)]
                        nets.extend(ipaddress.summarize_address_range(
                            ipaddress.IPv4Address(a), ipaddress.IPv4Address(b)))
                    else:
                        nets.append(ipaddress.ip_network(line, strict=False))
                except ValueError:
                    log.debug("geo.py:63 except ValueError:", exc_info=True)
                    continue
    except OSError:
        log.debug("geo.py:65 except OSError:", exc_info=True)
    return nets


def _to_intervals(nets) -> tuple[list[int], list[int]]:
    if not nets:
        return [], []
    pairs = sorted((int(n.network_address), int(n.broadcast_address))
                   for n in ipaddress.collapse_addresses(nets))
    return [p[0] for p in pairs], [p[1] for p in pairs]


class GeoFilter:
    """按 CIDR 列表判断来源是否允许。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cn = ([], [])
        self._extra = ([], [])
        self._signature: tuple = ()
        self.error = ""

    # -------------------------------------------------- 加载
    def reload(self, force: bool = False) -> None:
        cn_path = next((p for p in _CN_CANDIDATES if p.exists()), None)
        signature = (
            str(cn_path) if cn_path else "",
            cn_path.stat().st_mtime if cn_path else 0,
            EXTRA_PATH.stat().st_mtime if EXTRA_PATH.exists() else 0,
        )
        with self._lock:
            if not force and signature == self._signature:
                return
            cn_nets = _read_cidr_file(cn_path) if cn_path else []
            extra_nets = _read_cidr_file(EXTRA_PATH) if EXTRA_PATH.exists() else []
            self._cn = _to_intervals(cn_nets)
            self._extra = _to_intervals(extra_nets)
            self._signature = signature
            self.error = "" if self._cn[0] else "未找到内置 IP 段列表，地域限制将跳过"
            _cache.clear()

    @staticmethod
    def _contains(pair: tuple[list[int], list[int]], value: int) -> bool:
        starts, ends = pair
        idx = bisect.bisect_right(starts, value) - 1
        return idx >= 0 and value <= ends[idx]

    # -------------------------------------------------- 判定
    def allowed(self, ip: str, mode: str = "cn") -> tuple[bool, str]:
        """返回 (是否允许, 说明)。模式未知或内置列表缺失时放行，避免误锁死现场。"""
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return True, ""
        if is_local(addr):
            return True, ""
        if addr.version != 4:
            return True, "IPv6 来源未启用地域过滤"
        mode = (mode or "off").strip().lower()
        if mode == "off":
            return True, ""
        self.reload()
        key = (mode, ip)
        cached = _cache.get(key)
        if cached is not None:
            return cached
        value = int(addr)
        if mode == "ip":
            ok = self._contains(self._extra, value)
            result = (True, "") if ok else (False, "来源不在白名单 geo_allow.txt 内（管理台：系统设置 → 来源白名单）")
        else:
            if not self._cn[0]:
                return True, ""
            ok = self._contains(self._cn, value) or self._contains(self._extra, value)
            result = (True, "") if ok else (False, "来源不在允许地域（非中国大陆）")
        if len(_cache) > 8192:
            _cache.clear()
        _cache[key] = result
        return result

    def describe(self) -> dict:
        self.reload()
        mtime = ""
        if EXTRA_PATH.exists():
            try:
                mtime = datetime.fromtimestamp(EXTRA_PATH.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            except OSError:
                mtime = ""
        return {
            "cn_ranges": len(self._cn[0]),
            "extra_ranges": len(self._extra[0]),
            "extra_lines": len([ln for ln in read_extra_text().splitlines()
                                if ln.strip() and not ln.strip().startswith("#")]),
            "extra_mtime": mtime,
            "error": self.error,
            "extra_file": str(EXTRA_PATH),
            "extra_exists": EXTRA_PATH.exists(),
        }


# ---------------------------------------------------------------- 白名单文件读写（1.9.1）
def read_extra_text() -> str:
    """读取服务级白名单原文；文件不存在返回空串。"""
    try:
        return EXTRA_PATH.read_text(encoding="utf-8-sig")
    except OSError:
        return ""


def parse_extra(text: str) -> tuple[list[str], list[str]]:
    """按行校验白名单内容，返回 (可用行, 错误说明)。"""
    valid: list[str] = []
    errors: list[str] = []
    for no, raw in enumerate((text or "").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            if "/" not in line and "-" in line:
                a, b = [p.strip() for p in line.split("-", 1)]
                list(ipaddress.summarize_address_range(
                    ipaddress.IPv4Address(a), ipaddress.IPv4Address(b)))
            else:
                net = ipaddress.ip_network(line, strict=False)
                if net.version != 4:
                    raise ValueError("仅支持 IPv4")
        except ValueError as exc:
            errors.append(f"第 {no} 行「{line}」无法识别：{exc}")
            continue
        valid.append(line)
    return valid, errors


def write_extra(text: str) -> dict:
    """整体替换白名单文件；写入前先校验，写后立即重载。注释与空行原样保留。"""
    valid, errors = parse_extra(text)
    if errors:
        return {"ok": False, "errors": errors, "count": len(valid)}
    kept: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            kept.append(raw.rstrip())
            continue
        kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    body = "\n".join(kept)
    if body:
        body += "\n"
    EXTRA_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = EXTRA_PATH.with_name(EXTRA_PATH.name + ".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(EXTRA_PATH)
    _geo.reload(force=True)
    _cache.clear()
    return {"ok": True, "errors": [], "count": len(valid)}


def add_entry(entry: str, note: str = "") -> dict:
    """追加一条白名单（1.9.3：审计日志页一键加入）。

    返回 {"ok":是否成功, "added":是否真的新增, "existing":被哪条现有条目覆盖,
          "count":写入后条数, "error":错误说明}。
    已被现有条目完整覆盖时不重复写入，避免白名单越堆越长。
    """
    out = {"ok": False, "added": False, "existing": "", "count": 0, "error": ""}
    line = (entry or "").strip()
    if not line:
        out["error"] = "条目为空"
        return out
    valid, errors = parse_extra(line)
    if errors or not valid:
        out["error"] = errors[0] if errors else "条目无法识别"
        return out
    try:
        net = ipaddress.ip_network(valid[0], strict=False)
    except ValueError as exc:
        out["error"] = str(exc)
        return out
    existing_nets = _read_cidr_file(EXTRA_PATH)
    for have in existing_nets:
        try:
            if net.subnet_of(have):
                out.update(ok=True, added=False, existing=str(have),
                           count=len(existing_nets))
                return out
        except (TypeError, ValueError):
            log.debug("geo.py:253 except (TypeError, ValueError):", exc_info=True)
            continue
    text = read_extra_text()
    if text and not text.endswith("\n"):
        text += "\n"
    if note:
        text += f"# {note}\n"
    text += valid[0] + "\n"
    res = write_extra(text)
    out.update(ok=res["ok"], added=res["ok"], count=res["count"],
               error="；".join(res["errors"]) if res["errors"] else "")
    return out


_geo = GeoFilter()


# ---------------------------------------------------------------- 试算（1.9.2）
def _cn_networks() -> list:
    path = next((p for p in _CN_CANDIDATES if p.exists()), None)
    return _read_cidr_file(path) if path else []


def _match_line(nets, addr) -> str:
    for net in nets:
        try:
            if addr in net:
                return str(net)
        except TypeError:
            log.debug("geo.py:281 except TypeError:", exc_info=True)
            continue
    return ""


def explain(ip: str, mode: str = "cn") -> dict:
    """给出某个 IP 在指定模式下的判定明细，供管理台「白名单试算」使用。"""
    info = {
        "ip": (ip or "").strip(), "mode": (mode or "off").lower(), "ok": False,
        "allowed": False, "reason": "", "matched": "", "matched_line": "",
        "in_cn": False, "in_extra": False, "in_cn_zone": False,
    }
    try:
        addr = ipaddress.ip_address(info["ip"])
    except ValueError:
        info["reason"] = "无法解析为 IPv4 地址，请检查是否写错（例如 300.1.1.1）"
        return info
    info["ok"] = True
    if is_local(addr):
        info.update(allowed=True, matched="private",
                    reason="内网 / 回环 / 链路本地来源始终放行（不受地域限制影响）")
        return info
    if addr.version != 4:
        info.update(allowed=True, matched="ipv6",
                    reason="IPv6 来源目前不参与地域过滤，直接放行")
        return info

    cn_line = _match_line(_cn_networks(), addr)
    extra_line = _match_line(_read_cidr_file(EXTRA_PATH), addr)
    info["in_cn"] = bool(cn_line)
    info["in_extra"] = bool(extra_line)
    info["in_cn_zone"] = info["in_cn"]
    mode = info["mode"]
    if mode == "off":
        info.update(allowed=True, matched="off", reason="地域限制已关闭，所有来源放行")
    elif mode == "ip":
        if extra_line:
            info.update(allowed=True, matched="extra", matched_line=extra_line,
                        reason="命中服务级白名单条目")
        else:
            info.update(allowed=False, matched="none",
                        reason="未命中服务级白名单；该模式不参考内置中国大陆段，国内 IP 也必须列进来")
    else:
        if extra_line:
            info.update(allowed=True, matched="extra", matched_line=extra_line,
                        reason="命中服务级白名单条目（额外放行）")
        elif cn_line:
            info.update(allowed=True, matched="cn", matched_line=cn_line,
                        reason="命中内置中国大陆 IP 段")
        else:
            info.update(allowed=False, matched="none",
                        reason="不属于中国大陆 IP 段，且未写入服务级白名单")
    return info


def get_filter() -> GeoFilter:
    return _geo
