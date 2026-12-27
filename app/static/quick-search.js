/* 唯识科技SFTP 管理台：全局账号快速搜索（1.9.17 审查意见 #54）。
 *
 * 顶部搜索框（data-quick-search）输入即查，Ctrl+K / ⌘K 或「/」聚焦，
 * 数据来自 /api/quick-search：账号、账号组、常用页面。
 * ↑↓ 选择、Enter 打开、Esc 关闭；命中账号直接进编辑页，省掉「账号管理 → 搜索 → 点开」三步。
 */
(function () {
  "use strict";

  var input = document.querySelector("[data-quick-search]");
  if (!input) return;

  var box = null;
  var items = [];
  var active = -1;
  var seq = 0;
  var timer = null;

  function close() {
    if (box) {
      box.hidden = true;
      box.innerHTML = "";
    }
    items = [];
    active = -1;
  }

  function ensureBox() {
    if (box) return box;
    box = document.createElement("div");
    box.className = "quick-search-panel";
    box.setAttribute("role", "listbox");
    box.hidden = true;
    input.parentNode.appendChild(box);
    return box;
  }

  function markActive() {
    if (!box) return;
    Array.prototype.forEach.call(box.querySelectorAll(".qs-item"), function (node, index) {
      node.classList.toggle("active", index === active);
      if (index === active) {
        node.scrollIntoView({ block: "nearest" });
      }
    });
  }

  function pick(index) {
    var item = items[index];
    if (!item) return;
    close();
    input.value = "";
    window.location.assign(item.url);
  }

  function render(data) {
    var panel = ensureBox();
    panel.innerHTML = "";
    items = [];
    var groups = data.groups || [];
    groups.forEach(function (group) {
      var label = document.createElement("div");
      label.className = "qs-group";
      label.textContent = group.name;
      panel.appendChild(label);
      (group.items || []).forEach(function (item) {
        items.push(item);
        var node = document.createElement("a");
        node.className = "qs-item";
        node.href = item.url;
        node.setAttribute("role", "option");
        node.dataset.index = String(items.length - 1);
        var main = document.createElement("span");
        main.className = "qs-main";
        main.textContent = item.label;
        var sub = document.createElement("span");
        sub.className = "qs-sub";
        sub.textContent = item.sub || "";
        node.appendChild(main);
        node.appendChild(sub);
        node.addEventListener("mouseenter", function () {
          active = Number(node.dataset.index);
          markActive();
        });
        node.addEventListener("click", function (event) {
          event.preventDefault();
          pick(Number(node.dataset.index));
        });
        panel.appendChild(node);
      });
    });
    if (!items.length) {
      var empty = document.createElement("div");
      empty.className = "qs-empty";
      empty.textContent = (data.query || "") ? "没有匹配的账号或页面" : "输入账号名、账号组或页面名";
      panel.appendChild(empty);
    }
    panel.hidden = false;
    active = items.length ? 0 : -1;
    markActive();
  }

  function search(query) {
    var mine = ++seq;
    fetch("/api/quick-search?q=" + encodeURIComponent(query), {
      headers: { "Accept": "application/json" },
      cache: "no-store",
    }).then(function (response) {
      if (response.status === 401) {
        window.location.assign("/login");
        return null;
      }
      return response.ok ? response.json() : null;
    }).then(function (data) {
      if (!data || mine !== seq) return;
      render(data);
    }).catch(function () {
      /* 断网或接口异常时不弹提示，避免打断输入。 */
    });
  }

  input.addEventListener("input", function () {
    var query = input.value.trim();
    window.clearTimeout(timer);
    if (!query) {
      close();
      return;
    }
    timer = window.setTimeout(function () { search(query); }, 180);
  });

  input.addEventListener("keydown", function (event) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!items.length) return;
      active = (active + 1) % items.length;
      markActive();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (!items.length) return;
      active = (active - 1 + items.length) % items.length;
      markActive();
    } else if (event.key === "Enter") {
      if (items.length) {
        event.preventDefault();
        pick(active < 0 ? 0 : active);
      }
    } else if (event.key === "Escape") {
      close();
      input.blur();
    }
  });

  document.addEventListener("click", function (event) {
    if (box && !box.hidden && !box.contains(event.target) && event.target !== input) {
      close();
    }
  });

  document.addEventListener("keydown", function (event) {
    var tag = (event.target && event.target.tagName) || "";
    var typing = /^(INPUT|TEXTAREA|SELECT)$/.test(tag) || (event.target && event.target.isContentEditable);
    if ((event.ctrlKey || event.metaKey) && String(event.key).toLowerCase() === "k") {
      event.preventDefault();
      input.focus();
      input.select();
      return;
    }
    if (event.key === "/" && !typing && !event.ctrlKey && !event.metaKey && !event.altKey) {
      event.preventDefault();
      input.focus();
    }
  });
})();
