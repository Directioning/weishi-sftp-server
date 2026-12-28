"""Windows 服务封装（pywin32）。"""
from __future__ import annotations

import threading

import servicemanager
import win32event
import win32service
import win32serviceutil


class WeishiFTPService(win32serviceutil.ServiceFramework):
    _svc_name_ = "WeishiFTP"
    _svc_display_name_ = "唯识科技SFTP"
    _svc_description_ = ("提供 SFTP 文件传输服务与本地 Web 管理台，支持账号组目录隔离、"
                         "读写删细粒度权限、批量账号导入导出与审计日志。")

    def __init__(self, args):
        super().__init__(args)
        self.stop_event = win32event.CreateEvent(None, 0, 0, None)
        self.runtime = None

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        try:
            if self.runtime:
                self.runtime.shutdown()
        except Exception:
            servicemanager.LogErrorMsg("停止服务时出错")
        win32event.SetEvent(self.stop_event)

    def SvcDoRun(self):
        servicemanager.LogMsg(servicemanager.EVENTLOG_INFORMATION_TYPE,
                              servicemanager.PYS_SERVICE_STARTED,
                              (self._svc_name_, ""))
        try:
            import os
            # 2.1.1：启动原因写进 boot.json，总览页直接说明「这次是谁把我拉起来的」
            os.environ.setdefault("SFTP_START_REASON", "Windows 服务启动")
            from .runtime import Runtime
            self.runtime = Runtime()
            for name, ok, msg in self.runtime.start_services():
                servicemanager.LogInfoMsg(f"{name}: {msg}")
            ok_web, msg_web = self.runtime.start_web()
            servicemanager.LogInfoMsg(f"Web: {msg_web}")
            if self.runtime.initial_password:
                servicemanager.LogInfoMsg(
                    "首次初始化管理员账号 admin，初始密码见数据目录中的“管理员初始密码.txt”")
        except Exception:
            servicemanager.LogErrorMsg("唯识科技SFTP 服务启动失败，请查看数据目录 app.log")
        win32event.WaitForSingleObject(self.stop_event, win32event.INFINITE)


def run_dispatcher() -> None:
    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(WeishiFTPService)
    servicemanager.StartServiceCtrlDispatcher()
