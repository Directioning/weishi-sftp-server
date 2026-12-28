  /* 1.9.17（#51）：窄屏把侧栏收成抽屉，点汉堡开、点遮罩或 Esc 关。 */
  (function () {
    var toggle = document.getElementById("navToggle");
    var backdrop = document.getElementById("navBackdrop");
    if (!toggle) return;
    function open() {
      document.body.classList.add("nav-open");
      toggle.setAttribute("aria-expanded", "true");
      if (backdrop) backdrop.hidden = false;
    }
    function close() {
      document.body.classList.remove("nav-open");
      toggle.setAttribute("aria-expanded", "false");
      if (backdrop) backdrop.hidden = true;
    }
    toggle.addEventListener("click", function () {
      if (document.body.classList.contains("nav-open")) close(); else open();
    });
    if (backdrop) backdrop.addEventListener("click", close);
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") close();
    });
    document.querySelectorAll(".sidebar .nav a").forEach(function (link) {
      link.addEventListener("click", close);
    });
    window.addEventListener("resize", function () {
      if (window.innerWidth > 860) close();
    });
  })();
