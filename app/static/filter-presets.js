/* 唯识科技SFTP 管理台：保存常用筛选条件（1.9.17 审查意见 #53）。
 *
 * 用法：给筛选表单加 data-filter-preset="logs"（名字按页面区分）。
 * 脚本在表单下方生成一排「常用筛选」按钮：
 *   - 保存当前筛选：把表单里非空的字段记下来，起个名字存进浏览器本地；
 *   - 点已有条目：按保存时的条件重新查询（走同一个 GET 表单）；
 *   - 右键或点 × 删除。
 *
 * 存 localStorage 的 weishi:filters:<名字>，只影响当前浏览器，不动服务端数据。
 */
(function () {
  "use strict";

  var STORE_PREFIX = "weishi:filters:";
  var MAX_PRESETS = 12;

  function readAll(key) {
    try {
      var raw = window.localStorage.getItem(STORE_PREFIX + key);
      var data = raw ? JSON.parse(raw) : [];
      return Array.isArray(data) ? data : [];
    } catch (error) {
      return [];
    }
  }

  function writeAll(key, list) {
    try {
      window.localStorage.setItem(STORE_PREFIX + key, JSON.stringify(list.slice(0, MAX_PRESETS)));
    } catch (error) {
      /* 存不下就只在本次会话里用，不打断操作。 */
    }
  }

  function collect(form) {
    var params = [];
    Array.prototype.forEach.call(form.elements, function (element) {
      if (!element.name || element.disabled) return;
      if (element.type === "checkbox" || element.type === "radio") {
        if (element.checked) params.push([element.name, element.value || "1"]);
        return;
      }
      if (element.type === "submit" || element.type === "button") return;
      var value = String(element.value || "").trim();
      if (value) params.push([element.name, value]);
    });
    return params;
  }

  function toQuery(params) {
    return params.map(function (pair) {
      return encodeURIComponent(pair[0]) + "=" + encodeURIComponent(pair[1]);
    }).join("&");
  }

  function describe(params) {
    if (!params.length) return "（无筛选条件）";
    return params.map(function (pair) {
      var value = pair[1];
      var select = document.querySelector('select[name="' + pair[0] + '"]');
      if (select) {
        Array.prototype.forEach.call(select.options, function (option) {
          if (option.value === value) value = option.textContent.trim();
        });
      }
      return pair[0] + "=" + value;
    }).join(" · ");
  }

  function render(form, key, bar) {
    bar.innerHTML = "";
    var title = document.createElement("span");
    title.className = "preset-title";
    title.textContent = "常用筛选";
    bar.appendChild(title);

    var list = readAll(key);
    if (!list.length) {
      var empty = document.createElement("span");
      empty.className = "muted preset-empty";
      empty.textContent = "还没有保存，调好条件后点右侧「保存当前筛选」";
      bar.appendChild(empty);
    }
    list.forEach(function (preset, index) {
      var chip = document.createElement("span");
      chip.className = "preset-chip";
      chip.title = describe(preset.params || []) + "（点右侧 × 删除）";

      var apply = document.createElement("button");
      apply.type = "button";
      apply.className = "preset-apply";
      apply.textContent = preset.name;
      apply.addEventListener("click", function () {
        var query = toQuery(preset.params || []);
        window.location.assign(form.action + (query ? "?" + query : ""));
      });

      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "preset-remove";
      remove.setAttribute("aria-label", "删除这个筛选条件");
      remove.textContent = "×";
      remove.addEventListener("click", function (event) {
        event.stopPropagation();
        var current = readAll(key);
        current.splice(index, 1);
        writeAll(key, current);
        render(form, key, bar);
      });

      chip.appendChild(apply);
      chip.appendChild(remove);
      bar.appendChild(chip);
    });

    var save = document.createElement("button");
    save.type = "button";
    save.className = "btn btn-ghost btn-sm preset-save";
    save.textContent = "保存当前筛选";
    save.addEventListener("click", function () {
      var params = collect(form);
      var name = window.prompt("给这组筛选起个名字（例如：昨天的上传失败）", describe(params).slice(0, 30));
      if (name === null) return;
      name = String(name).trim().slice(0, 40);
      if (!name) return;
      var current = readAll(key).filter(function (item) { return item.name !== name; });
      current.unshift({ name: name, params: params });
      writeAll(key, current);
      render(form, key, bar);
    });
    bar.appendChild(save);
  }

  function init() {
    document.querySelectorAll("form[data-filter-preset]").forEach(function (form) {
      var key = form.dataset.filterPreset || form.getAttribute("action") || "page";
      var bar = document.createElement("div");
      bar.className = "preset-bar";
      bar.dataset.presetBar = key;
      form.parentNode.insertBefore(bar, form.nextSibling);
      render(form, key, bar);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
