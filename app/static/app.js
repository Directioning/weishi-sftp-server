/* 唯识科技SFTP 管理台前端：动态运行时长、状态同步、确认与提示。 */
(() => {
  "use strict";

  const uptimeEl = document.querySelector("[data-uptime-seconds]");
  const statusPills = document.querySelectorAll("[data-server-status]");
  const onlineEls = document.querySelectorAll("[data-online-sessions]");

  let uptimeBase = uptimeEl ? Number(uptimeEl.dataset.uptimeSeconds || 0) : 0;
  let uptimeStartedAt = Date.now();
  let serverRunning = uptimeEl ? uptimeEl.dataset.running === "1" : false;

  function pad(n) {
    return String(n).padStart(2, "0");
  }

  function formatUptime(totalSeconds) {
    const seconds = Math.max(0, Math.floor(totalSeconds));
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor((seconds % 86400) / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    const secs = seconds % 60;
    return `${days}天 ${pad(hours)}:${pad(minutes)}:${pad(secs)}`;
  }

  function renderUptime() {
    if (!uptimeEl) return;
    if (!serverRunning) {
      uptimeEl.textContent = "—";
      return;
    }
    const elapsed = Math.floor((Date.now() - uptimeStartedAt) / 1000);
    uptimeEl.textContent = formatUptime(uptimeBase + elapsed);
  }

  function setRunning(running) {
    serverRunning = Boolean(running);
    statusPills.forEach((pill) => {
      pill.classList.toggle("on", serverRunning);
      pill.classList.toggle("off", !serverRunning);
      const label = pill.querySelector("[data-status-label]");
      if (label) label.textContent = serverRunning ? "运行中" : "已停止";
    });
    renderUptime();
  }

  async function syncStatus() {
    try {
      const response = await fetch("/api/status", {
        headers: { "Accept": "application/json" },
        cache: "no-store",
      });
      if (response.status === 401) {
        window.location.assign("/login");
        return;
      }
      if (!response.ok) return;
      const data = await response.json();
      const running = Boolean(data.running);
      if (uptimeEl) {
        uptimeBase = Number(data.uptime_seconds || 0);
        uptimeStartedAt = Date.now();
        uptimeEl.dataset.uptimeSeconds = String(uptimeBase);
        uptimeEl.dataset.running = running ? "1" : "0";
      }
      onlineEls.forEach((el) => {
        el.textContent = String(data.sessions ?? 0);
      });
      setRunning(running);
    } catch (error) {
      /* 网络短暂中断时保留最后一次状态，页面恢复后自动对齐。 */
    }
  }

  if (uptimeEl) {
    renderUptime();
    window.setInterval(renderUptime, 1000);
    window.setInterval(syncStatus, 8000);
    window.addEventListener("pageshow", syncStatus);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) syncStatus();
    });
  }

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    /* 同一个表单里多个提交按钮可以各自带确认文案（如审计页“加本 IP / 加 /24”）。 */
    const submitter = event.submitter || null;
    const fromButton = submitter && submitter.dataset ? submitter.dataset.confirm : "";
    const message = fromButton || form.dataset.confirm;
    if (message && !window.confirm(message)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  });

  /* 独立浏览页兜底：脚本完全不可用时仍可打开 /browse；旧页选择后回填。 */
  function applySelectedFolder(path) {
    const input = document.querySelector('input[name="root_dir"]');
    if (!input || !path) return;
    input.value = path;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    input.focus();
  }

  document.querySelectorAll("[data-use-folder]").forEach((button) => {
    button.addEventListener("click", () => {
      const path = button.dataset.useFolder || "";
      if (window.opener && !window.opener.closed) {
        window.opener.postMessage(
          { type: "weishi:folder-selected", path },
          window.location.origin
        );
        window.close();
        return;
      }
      if (navigator.clipboard && path) {
        navigator.clipboard.writeText(path).then(
          () => { button.textContent = "路径已复制"; },
          () => { button.textContent = path; }
        );
      }
    });
  });

  window.addEventListener("message", (event) => {
    if (event.origin !== window.location.origin) return;
    const data = event.data || {};
    if (data.type === "weishi:folder-selected" && typeof data.path === "string") {
      applySelectedFolder(data.path);
    }
  });
})();
