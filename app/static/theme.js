/* 1.9.10 主题切换：跟随系统 / 浅色 / 深色三态循环，选择写入 localStorage。
   首屏前已在 base.html 的 head 内联脚本里定好主题，这里只负责按钮与系统变化联动。 */
(function () {
  var ORDER = ["auto", "light", "dark"];
  var LABEL = { auto: "跟随系统", light: "浅色", dark: "深色" };
  var ICON = { auto: "◐", light: "☀", dark: "☾" };
  var mql = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function mode() {
    try {
      return localStorage.getItem("weishi-theme") || "auto";
    } catch (e) {
      return "auto";
    }
  }

  function apply(next) {
    var dark = next === "dark" || (next === "auto" && mql && mql.matches);
    if (dark) {
      document.documentElement.setAttribute("data-theme", "dark");
    } else {
      document.documentElement.removeAttribute("data-theme");
    }
    document.documentElement.setAttribute("data-theme-mode", next);
    try {
      localStorage.setItem("weishi-theme", next);
    } catch (e) {}
    paint();
  }

  function paint() {
    var current = mode();
    var icon = document.getElementById("themeIcon");
    var label = document.getElementById("themeLabel");
    if (icon) icon.textContent = ICON[current] || "◐";
    if (label) label.textContent = LABEL[current] || "主题";
    var btn = document.getElementById("themeToggle");
    if (btn) btn.setAttribute("data-theme-mode", current);
  }

  document.addEventListener("DOMContentLoaded", function () {
    paint();
    var btn = document.getElementById("themeToggle");
    if (btn) {
      btn.addEventListener("click", function () {
        var next = ORDER[(ORDER.indexOf(mode()) + 1) % ORDER.length];
        apply(next);
      });
    }
    if (mql) {
      var onChange = function () {
        if (mode() === "auto") apply("auto");
      };
      if (mql.addEventListener) mql.addEventListener("change", onChange);
      else if (mql.addListener) mql.addListener(onChange);
    }
  });
})();
