/* 唯识科技SFTP 管理台：统一操作提示（1.9.17 审查意见 #57）。
 *
 * 目标：成功 / 失败 / 警告 / 提示四类消息用同一套外观与同一条消失规则，
 * 不再一个页面用 alert-success、另一个页面用 alert-error、第三处只有一行文字。
 *
 * 依据：服务端 flash 的分类统一映射为 success / error / warning / info，
 * 由 base.html 渲染成 <div class="toast" data-kind="..."> 放进 #toasts 里；
 * 本脚本负责弹出、堆叠、倒计时与手动关闭。脚本不可用时消息仍然直接可见（无 JS 兜底）。
 */
(function () {
  "use strict";

  var KIND_LABEL = { success: "成功", error: "失败", warning: "注意", info: "提示" };
  var ICON = { success: "✓", error: "✕", warning: "!", info: "i" };
  /* 失败类不自动消失：需要人看到并处理；其余按重要程度给不同停留时间。 */
  var AUTO_HIDE = { success: 4000, info: 5000, warning: 7000, error: 0 };

  function normalize(kind) {
    var value = String(kind || "").toLowerCase();
    if (value === "ok" || value === "success" || value === "done") return "success";
    if (value === "error" || value === "danger" || value === "fail") return "error";
    if (value === "warning" || value === "warn") return "warning";
    return "info";
  }

  function ensureStack() {
    var stack = document.getElementById("toasts");
    if (stack) return stack;
    stack = document.createElement("div");
    stack.id = "toasts";
    stack.className = "toast-stack";
    stack.setAttribute("aria-live", "polite");
    document.body.appendChild(stack);
    return stack;
  }

  function dismiss(node) {
    if (!node || node.dataset.closing === "1") return;
    node.dataset.closing = "1";
    node.classList.add("toast-out");
    window.setTimeout(function () {
      if (node.parentNode) node.parentNode.removeChild(node);
    }, 220);
  }

  function show(message, kind) {
    var text = String(message == null ? "" : message).trim();
    if (!text) return null;
    var type = normalize(kind);
    var stack = ensureStack();
    var node = document.createElement("div");
    node.className = "toast toast-" + type;
    node.dataset.kind = type;
    node.setAttribute("role", type === "error" ? "alert" : "status");

    var icon = document.createElement("span");
    icon.className = "toast-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = ICON[type];

    var body = document.createElement("div");
    body.className = "toast-body";
    var title = document.createElement("b");
    title.className = "toast-title";
    title.textContent = KIND_LABEL[type];
    var msg = document.createElement("span");
    msg.className = "toast-msg";
    msg.textContent = text;
    body.appendChild(title);
    body.appendChild(msg);

    var close = document.createElement("button");
    close.type = "button";
    close.className = "toast-close";
    close.setAttribute("aria-label", "关闭提示");
    close.textContent = "×";
    close.addEventListener("click", function () { dismiss(node); });

    node.appendChild(icon);
    node.appendChild(body);
    node.appendChild(close);
    stack.appendChild(node);

    var ttl = AUTO_HIDE[type];
    if (ttl > 0) {
      var timer = window.setTimeout(function () { dismiss(node); }, ttl);
      node.addEventListener("mouseenter", function () { window.clearTimeout(timer); });
      node.addEventListener("mouseleave", function () {
        timer = window.setTimeout(function () { dismiss(node); }, 1500);
      });
    }
    return node;
  }

  /* 页面加载时把服务端渲染好的提示接过来：先标记出来，再交给同一个动画与倒计时。 */
  function adopt() {
    var nodes = document.querySelectorAll("#toasts .toast[data-server]");
    Array.prototype.forEach.call(nodes, function (node) {
      var type = normalize(node.dataset.kind);
      node.dataset.kind = type;
      node.classList.add("toast-" + type, "toast-in");
      if (!node.querySelector(".toast-close")) {
        var close = document.createElement("button");
        close.type = "button";
        close.className = "toast-close";
        close.setAttribute("aria-label", "关闭提示");
        close.textContent = "×";
        close.addEventListener("click", function () { dismiss(node); });
        node.appendChild(close);
      }
      var ttl = AUTO_HIDE[type];
      if (ttl > 0) {
        window.setTimeout(function () { dismiss(node); }, ttl);
      }
    });
  }

  window.WeishiToast = { show: show, dismiss: dismiss, normalize: normalize };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", adopt);
  } else {
    adopt();
  }
})();
