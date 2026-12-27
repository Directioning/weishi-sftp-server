/* 2.0.18 管理台可及性：键盘与读屏的最低可用集。
 * 只做「不改变视觉」的增强：
 *  1. 横向滚动的表格容器可聚焦（tabindex=0 + role=region + 名称），键盘能滚；
 *  2. 表头补 scope=col，读屏才知道这一格是列标题；
 *  3. 只有 placeholder 没有标签的控件，退化成 aria-label，读屏不至于念「编辑框」；
 *  4. 表格行内操作按钮的 aria-label 补上账号名，避免一排「删除」分不清。
 * 全部幂等：重复执行不会重复加属性。
 */
(function () {
  "use strict";

  function attr(tag, name) {
    var m = new RegExp("\\b" + name + "=\\\"([^\\\"]*)\\\"").exec(tag);
    return m ? m[1] : "";
  }

  function labelFor(element) {
    if (element.getAttribute("aria-label")) return element.getAttribute("aria-label");
    var holder = element.closest("label");
    if (holder) {
      var text = (holder.textContent || "").replace(/\s+/g, " ").trim();
      if (text) return text.slice(0, 60);
    }
    if (element.id) {
      var lab = document.querySelector('label[for="' + element.id + '"]');
      if (lab) {
        var t2 = (lab.textContent || "").replace(/\s+/g, " ").trim();
        if (t2) return t2.slice(0, 60);
      }
    }
    return "";
  }

  function enhanceTables() {
    document.querySelectorAll("table").forEach(function (table) {
      /* 表头 scope */
      table.querySelectorAll("thead th").forEach(function (th) {
        if (!th.getAttribute("scope")) th.setAttribute("scope", "col");
      });

      /* 可横向滚动的容器要能被 Tab 聚焦 */
      var box = table.closest(".table-scroll") || table.parentElement;
      if (!box || box === document.body) return;
      var scrollable = box.scrollWidth > box.clientWidth + 2;
      if (scrollable && !box.hasAttribute("tabindex")) {
        box.setAttribute("tabindex", "0");
        box.setAttribute("role", "region");
      }
      if (box.hasAttribute("tabindex") && !box.getAttribute("aria-label")) {
        var card = box.closest(".card");
        var head = card ? card.querySelector("h2, h3, .card-title") : null;
        var name = head ? (head.textContent || "").replace(/\s+/g, " ").trim() : "";
        box.setAttribute("aria-label", (name ? name + " " : "") + "数据表格（可横向滚动）");
      }

      /* 行内操作按钮名称带上账号，避免一串同名「删除」 */
      table.querySelectorAll("tbody tr").forEach(function (row) {
        var first = row.querySelector("td");
        if (!first) return;
        var who = (first.textContent || "").replace(/\s+/g, " ").trim().slice(0, 24);
        if (!who) return;
        row.querySelectorAll("button, a.btn").forEach(function (el) {
          if (el.getAttribute("aria-label") || el.hasAttribute("aria-hidden")) return;
          var text = (el.textContent || "").replace(/\s+/g, " ").trim();
          if (!text) return;
          el.setAttribute("aria-label", text + "：" + who);
        });
      });
    });
  }

  function enhanceControls() {
    document.querySelectorAll("input:not([type=hidden]), select, textarea").forEach(function (el) {
      if (el.getAttribute("aria-label") || el.getAttribute("aria-labelledby")) return;
      var name = labelFor(el);
      if (name) {
        el.setAttribute("aria-label", name);
        return;
      }
      var ph = el.getAttribute("placeholder");
      if (ph) el.setAttribute("aria-label", ph);
    });
  }

  function enhanceToasts() {
    /* 提示区本身已有 aria-live；这里只保证关闭按钮读得清 */
    document.querySelectorAll(".toast-close").forEach(function (btn) {
      if (!btn.getAttribute("aria-label")) btn.setAttribute("aria-label", "关闭提示");
    });
  }

  function run() {
    enhanceTables();
    enhanceControls();
    enhanceToasts();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", run);
  } else {
    run();
  }
  /* 局部刷新（筛选、排序）后再补一次 */
  document.addEventListener("weishi:dom-updated", run);
})();
