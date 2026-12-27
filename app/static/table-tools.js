/* 唯识科技SFTP 管理台：表格自定义列 / 排序 / 列宽（1.9.17 审查意见 #52）。
 *
 * 用法：给 <table> 加 data-table-tools="唯一名字"，脚本自动在表格上方生成工具栏：
 *   - 「列」：勾选要显示的列，隐藏的选择与宽度一起记在浏览器本地；
 *   - 点表头：升序 / 降序 / 取消三态排序，数字列按数值比、日期列按时间比；
 *   - 表头右缘拖动：调整列宽，双击恢复自动宽度。
 *
 * 所有偏好存在 localStorage 的 weishi:table:<名字> 里，只影响当前浏览器，
 * 不写服务端、不影响他人；换浏览器或点「重置」即回到默认。
 */
(function () {
  "use strict";

  var STORE_PREFIX = "weishi:table:";
  var MIN_WIDTH = 56;

  function readState(key) {
    try {
      var raw = window.localStorage.getItem(STORE_PREFIX + key);
      if (!raw) return { hidden: [], widths: {}, sort: null };
      var data = JSON.parse(raw);
      return {
        hidden: Array.isArray(data.hidden) ? data.hidden : [],
        widths: data.widths && typeof data.widths === "object" ? data.widths : {},
        sort: data.sort && typeof data.sort === "object" ? data.sort : null,
      };
    } catch (error) {
      return { hidden: [], widths: {}, sort: null };
    }
  }

  function writeState(key, state) {
    try {
      window.localStorage.setItem(STORE_PREFIX + key, JSON.stringify(state));
    } catch (error) {
      /* 隐私模式或配额满时静默降级：功能可用，只是下次要重新设置。 */
    }
  }

  function headerCells(table) {
    var row = table.tHead ? table.tHead.rows[0] : null;
    if (!row) return [];
    return Array.prototype.slice.call(row.cells);
  }

  function headerText(cell) {
    return (cell.dataset.col || cell.textContent || "").replace(/\s+/g, " ").trim();
  }

  function cellNumber(text) {
    var cleaned = String(text).replace(/[,\s]/g, "").replace(/[^\d.\-]/g, "");
    if (!cleaned || cleaned === "-" || cleaned === ".") return null;
    var value = Number(cleaned);
    return isNaN(value) ? null : value;
  }

  function cellDate(text) {
    var match = String(text).match(/(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?/);
    if (!match) return null;
    return Date.UTC(
      Number(match[1]), Number(match[2]) - 1, Number(match[3]),
      Number(match[4] || 0), Number(match[5] || 0), Number(match[6] || 0)
    );
  }

  function compareCells(a, b) {
    var textA = String(a).trim();
    var textB = String(b).trim();
    var dateA = cellDate(textA);
    var dateB = cellDate(textB);
    if (dateA !== null && dateB !== null && dateA !== dateB) return dateA - dateB;
    var numA = cellNumber(textA);
    var numB = cellNumber(textB);
    if (numA !== null && numB !== null && numA !== numB) return numA - numB;
    return textA.localeCompare(textB, "zh-Hans-CN", { numeric: true, sensitivity: "base" });
  }

  function bodyRows(table) {
    if (!table.tBodies.length) return [];
    return Array.prototype.slice.call(table.tBodies[0].rows);
  }

  function applySort(table, index, dir) {
    var rows = bodyRows(table);
    var cellIndex = index;
    /* 表体与表头列数一致时按列号取；有合并单元格的情况退化成按可见顺序。 */
    rows.sort(function (rowA, rowB) {
      var a = rowA.cells[cellIndex] ? rowA.cells[cellIndex].textContent : "";
      var b = rowB.cells[cellIndex] ? rowB.cells[cellIndex].textContent : "";
      return dir === "desc" ? compareCells(b, a) : compareCells(a, b);
    });
    var body = table.tBodies[0];
    rows.forEach(function (row) { body.appendChild(row); });
  }

  function markSort(table, index, dir) {
    headerCells(table).forEach(function (cell, i) {
      cell.classList.remove("sorted-asc", "sorted-desc");
      cell.removeAttribute("aria-sort");
      if (i === index && dir) {
        cell.classList.add(dir === "desc" ? "sorted-desc" : "sorted-asc");
        cell.setAttribute("aria-sort", dir === "desc" ? "descending" : "ascending");
      }
    });
  }

  function setup(root) {
    var table = root.matches && root.matches("table[data-table-tools]") ? root
      : (root.querySelector ? root.querySelector("table[data-table-tools]") : null);
    if (!table || table.dataset.toolsReady === "1") return;
    var key = table.dataset.tableTools || table.id || "table";
    table.dataset.toolsReady = "1";
    var state = readState(key);
    var headers = headerCells(table);
    if (!headers.length) return;

    /* ---------- 列显隐 ---------- */
    function applyHidden() {
      headers.forEach(function (cell, index) {
        var name = headerText(cell) || ("col-" + index);
        var hidden = state.hidden.indexOf(name) >= 0;
        cell.classList.toggle("col-hidden", hidden);
        bodyRows(table).forEach(function (row) {
          if (row.cells[index]) row.cells[index].classList.toggle("col-hidden", hidden);
        });
      });
    }

    /* ---------- 列宽 ---------- */
    function applyWidths() {
      var any = false;
      headers.forEach(function (cell, index) {
        var name = headerText(cell) || ("col-" + index);
        var width = state.widths[name];
        if (width) {
          any = true;
          cell.style.width = width + "px";
          cell.style.minWidth = width + "px";
        }
      });
      if (any) {
        table.style.tableLayout = "fixed";
        table.classList.add("has-manual-width");
      }
    }

    /* ---------- 工具栏 ---------- */
    var bar = document.createElement("div");
    bar.className = "table-tools";

    var colsButton = document.createElement("button");
    colsButton.type = "button";
    colsButton.className = "btn btn-ghost btn-sm table-tools-btn";
    colsButton.textContent = "列设置";
    colsButton.setAttribute("aria-expanded", "false");

    var panel = document.createElement("div");
    panel.className = "table-tools-panel";
    panel.hidden = true;

    headers.forEach(function (cell, index) {
      var name = headerText(cell) || ("col-" + index);
      if (cell.classList.contains("batch-col") || name === "选" || name === "操作") return;
      var label = document.createElement("label");
      label.className = "check";
      var box = document.createElement("input");
      box.type = "checkbox";
      box.checked = state.hidden.indexOf(name) < 0;
      box.addEventListener("change", function () {
        var at = state.hidden.indexOf(name);
        if (box.checked && at >= 0) state.hidden.splice(at, 1);
        if (!box.checked && at < 0) state.hidden.push(name);
        applyHidden();
        writeState(key, state);
      });
      label.appendChild(box);
      label.appendChild(document.createTextNode(name || ("第 " + (index + 1) + " 列")));
      panel.appendChild(label);
    });

    var reset = document.createElement("button");
    reset.type = "button";
    reset.className = "btn btn-ghost btn-sm table-tools-btn";
    reset.textContent = "重置";
    reset.title = "恢复默认列、列宽与排序";
    reset.addEventListener("click", function () {
      state = { hidden: [], widths: {}, sort: null };
      writeState(key, state);
      headers.forEach(function (cell) {
        cell.style.width = "";
        cell.style.minWidth = "";
      });
      table.style.tableLayout = "";
      table.classList.remove("has-manual-width");
      applyHidden();
      markSort(table, -1, null);
      bar.querySelectorAll(".table-tools-panel input").forEach(function (box) {
        box.checked = true;
      });
    });

    colsButton.addEventListener("click", function () {
      panel.hidden = !panel.hidden;
      colsButton.setAttribute("aria-expanded", panel.hidden ? "false" : "true");
    });
    document.addEventListener("click", function (event) {
      if (panel.hidden) return;
      if (bar.contains(event.target)) return;
      panel.hidden = true;
      colsButton.setAttribute("aria-expanded", "false");
    });

    bar.appendChild(colsButton);
    bar.appendChild(reset);
    bar.appendChild(panel);

    var host = table.closest(".table-scroll") || table.closest(".card-body") || table.parentNode;
    /* 三列以内的小表（检查项、任务列表）只保留排序与拖动列宽，不显示「列设置」，避免工具栏比表还重。 */
    if (headers.length <= 3) {
      bar.removeChild(colsButton);
      bar.removeChild(panel);
    }
    if (host && host.parentNode) {
      host.parentNode.insertBefore(bar, host);
    } else {
      table.parentNode.insertBefore(bar, table);
    }

    /* ---------- 排序 ---------- */
    headers.forEach(function (cell, index) {
      if (cell.classList.contains("batch-col") || cell.hasAttribute("data-nosort")) return;
      var name = headerText(cell);
      if (name === "操作" || name === "选") return;
      cell.classList.add("sortable");
      cell.setAttribute("tabindex", "0");
      cell.setAttribute("role", "columnheader");

      function toggle() {
        var current = state.sort && state.sort.name === name ? state.sort.dir : null;
        var next = current === "asc" ? "desc" : current === "desc" ? null : "asc";
        if (!next) {
          state.sort = null;
          markSort(table, -1, null);
          /* 取消排序时按原始顺序恢复 */
          bodyRows(table).sort(function (a, b) {
            return Number(a.dataset.order || 0) - Number(b.dataset.order || 0);
          }).forEach(function (row) { table.tBodies[0].appendChild(row); });
        } else {
          state.sort = { name: name, dir: next, index: index };
          markSort(table, index, next);
          applySort(table, index, next);
        }
        writeState(key, state);
      }

      cell.addEventListener("click", function (event) {
        if (event.target.classList && event.target.classList.contains("col-resizer")) return;
        toggle();
      });
      cell.addEventListener("keydown", function (event) {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          toggle();
        }
      });
    });

    /* ---------- 拖动列宽 ---------- */
    headers.forEach(function (cell, index) {
      var name = headerText(cell) || ("col-" + index);
      var grip = document.createElement("span");
      grip.className = "col-resizer";
      grip.title = "拖动调整列宽，双击恢复";
      grip.addEventListener("mousedown", function (event) {
        event.preventDefault();
        event.stopPropagation();
        var startX = event.clientX;
        var startWidth = cell.getBoundingClientRect().width;
        table.style.tableLayout = "fixed";
        table.classList.add("has-manual-width", "is-resizing");
        function move(moveEvent) {
          var width = Math.max(MIN_WIDTH, Math.round(startWidth + (moveEvent.clientX - startX)));
          cell.style.width = width + "px";
          cell.style.minWidth = width + "px";
        }
        function up() {
          document.removeEventListener("mousemove", move);
          document.removeEventListener("mouseup", up);
          table.classList.remove("is-resizing");
          state.widths[name] = Math.round(cell.getBoundingClientRect().width);
          writeState(key, state);
        }
        document.addEventListener("mousemove", move);
        document.addEventListener("mouseup", up);
      });
      grip.addEventListener("dblclick", function (event) {
        event.preventDefault();
        event.stopPropagation();
        delete state.widths[name];
        cell.style.width = "";
        cell.style.minWidth = "";
        if (!Object.keys(state.widths).length) {
          table.style.tableLayout = "";
          table.classList.remove("has-manual-width");
        }
        writeState(key, state);
      });
      cell.appendChild(grip);
    });

    applyHidden();
    applyWidths();
    bodyRows(table).forEach(function (row, index) { row.dataset.order = String(index); });
    if (state.sort) {
      markSort(table, state.sort.index, state.sort.dir);
      if (typeof state.sort.index === "number") {
        applySort(table, state.sort.index, state.sort.dir);
      }
    }
  }

  function init() {
    document.querySelectorAll("table[data-table-tools]").forEach(setup);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
