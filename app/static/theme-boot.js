    /* 1.9.10 深色模式：首屏前定主题，避免闪白。默认跟随系统，可在右上角手动切换。 */
    (function () {
      try {
        var saved = localStorage.getItem("weishi-theme") || "auto";
        var dark = saved === "dark" || (saved === "auto" &&
          window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
        if (dark) document.documentElement.setAttribute("data-theme", "dark");
        document.documentElement.setAttribute("data-theme-mode", saved);
      } catch (e) {}
    })();
