"""管理台防火墙来源地址规范化测试（不实际调用 netsh）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.firewall import normalize_remote_ips  # noqa: E402

RESULTS = []


def check(name, expected, actual):
    ok = expected == actual
    RESULTS.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name} :: 期望={expected!r} 实际={actual!r}")


check("默认设置不再带 ::1/128",
      "127.0.0.1/32,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12",
      normalize_remote_ips("127.0.0.1/32,::1/128,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12"))
check("IPv6 一律不写入 netsh", "", normalize_remote_ips("::1/128,fe80::/64"))
check("非法条目被忽略", "10.0.0.1", normalize_remote_ips("10.0.0.1,abc,999.1.1.1"))
check("纯 IPv4 地址保留", "192.168.0.10",
      normalize_remote_ips("192.168.0.10"))
check("空格分号分隔可识别", "10.0.0.1,10.0.0.2",
      normalize_remote_ips("10.0.0.1; 10.0.0.2"))
check("空值返回空串", "", normalize_remote_ips(""))
check("去重", "10.0.0.1", normalize_remote_ips("10.0.0.1,10.0.0.1"))

# 防火墙状态解析：中文/英文 netsh 输出都要能认出“启用”
from app.firewall import _STATE_RE, _STATE_ON  # noqa: E402


def state_on(text):
    return any(v.strip().lower() in _STATE_ON for v in _STATE_RE.findall(text))


check("中文 netsh 输出识别为开启", True,
      state_on("域配置文件 设置:\n-----\n状态                                  启用\n"))
check("英文 netsh 输出识别为开启", True,
      state_on("Domain Profile Settings:\n-----\nState                                 ON\n"))
check("中文关闭识别为关闭", False,
      state_on("状态                                  禁用\n"))
check("英文关闭识别为关闭", False,
      state_on("State                                 OFF\n"))

# 封禁端口串：FTP 启用时要把被动段一起封
from app.firewall import block_ip  # noqa: E402
import inspect  # noqa: E402

src = inspect.getsource(block_ip)
check("封禁规则支持端口串 localport", True, 'f"localport={spec}"' in src)
check("端口串原样使用", True,
      'spec = str(port).strip() or "21"' in src)


passed = sum(RESULTS)
print("=" * 60)
print(f"防火墙参数测试完成：{passed} 通过 / {len(RESULTS) - passed} 失败 / 共 {len(RESULTS)} 项")
sys.exit(0 if passed == len(RESULTS) else 1)
