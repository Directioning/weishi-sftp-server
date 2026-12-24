/* 总览实时资源与存储增量。ES5 + XMLHttpRequest，兼容 Chromium 86 / IE11。 */
(function () {
  "use strict";

  var state = { range: "day", drive: "", data: null, seq: 0 };
  var systemSeq = 0;

  function byId(id) {
    return document.getElementById(id);
  }

  function setText(el, value) {
    if (el) el.textContent = String(value == null ? "" : value);
  }

  function fmtInt(value) {
    var number = Math.round(Number(value || 0));
    return String(number).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  function fmtMb(value) {
    if (value === null || value === undefined || !isFinite(Number(value))) return "—";
    var number = Number(value);
    var sign = number > 0 ? "+" : "";
    return sign + fmtInt(number) + " MB";
  }

  function fmtAxis(value) {
    var number = Number(value || 0);
    var abs = Math.abs(number);
    if (abs >= 1000) return fmtInt(number);
    if (abs >= 10) return String(Math.round(number));
    if (number === 0) return "0";
    return number.toFixed(1);
  }

  function request(url, callback) {
    var xhr = new XMLHttpRequest();
    xhr.open("GET", url, true);
    xhr.setRequestHeader("Accept", "application/json");
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) return;
      if (xhr.status === 401) {
        window.location.assign("/login");
        return;
      }
      var data = null;
      try { data = JSON.parse(xhr.responseText || "{}"); } catch (ignore) { data = null; }
      if (xhr.status !== 200 || !data) {
        callback("读取失败", null);
        return;
      }
      callback("", data);
    };
    xhr.onerror = function () { callback("网络连接中断", null); };
    xhr.send(null);
  }

  /* -------------------------------------------------- 系统资源 */
  function barWidth(value) {
    var number = Number(value || 0);
    if (!isFinite(number)) number = 0;
    return Math.max(0, Math.min(100, number)) + "%";
  }

  function updateSystem() {
    var seq = ++systemSeq;
    request("/api/system/stats", function (error, data) {
      if (seq !== systemSeq || error || !data) return;
      var cpu = Number(data.cpu_percent || 0);
      var mem = data.memory || {};
      var memPercent = Number(mem.percent || 0);

      setText(byId("cpuPercent"), cpu.toFixed(1) + "%");
      var cpuBar = byId("cpuBar");
      if (cpuBar) {
        cpuBar.style.width = barWidth(cpu);
        cpuBar.className = cpu >= 85 ? "high" : "";
      }
      setText(byId("memPercent"), memPercent.toFixed(1) + "%");
      var memBar = byId("memBar");
      if (memBar) {
        memBar.style.width = barWidth(memPercent);
        memBar.className = memPercent >= 85 ? "high" : "";
      }
      setText(byId("memText"), "已用 " + (mem.used_text || "—") + " / 共 " + (mem.total_text || "—"));
      setText(byId("memFree"), "可用 " + (mem.free_text || "—"));
      setText(byId("systemUpdated"), data.sampled_text || "—");
    });
  }

  function syncSystem() {
    if (!byId("cpuPercent")) return;
    if (document.hidden) return;
    updateSystem();
  }

  /* -------------------------------------------------- 存储增量 */
  var RANGE_LABELS = {
    day: { range: "近 14 天", unit: "天" },
    week: { range: "近 12 周", unit: "周" },
    month: { range: "近 12 个月", unit: "个月" },
    year: { range: "近 5 年", unit: "年" }
  };

  function chartEmpty(text, detail) {
    var empty = byId("storageChartEmpty");
    var chart = byId("storageChart");
    if (!empty || !chart) return;
    empty.hidden = false;
    empty.innerHTML = "<strong>" + (text || "暂无数据") + "</strong>" +
      (detail ? "<span>" + detail + "</span>" : "");
    chart.hidden = true;
  }

  function renderDriveTabs(drives) {
    var box = byId("storageDriveTabs");
    if (!box) return;
    var html = "";
    var i;
    for (i = 0; i < drives.length; i++) {
      html += '<button type="button" class="drive-tab' +
        (drives[i].drive === state.drive ? " active" : "") +
        '" data-drive="' + drives[i].drive + '">' + drives[i].drive + "</button>";
    }
    box.innerHTML = html;
  }

  function chooseDrive(drives) {
    if (!drives.length) {
      state.drive = "";
      return null;
    }
    var i;
    for (i = 0; i < drives.length; i++) {
      if (drives[i].drive === state.drive) return drives[i];
    }
    state.drive = drives[0].drive;
    return drives[0];
  }

  function renderChart(drive) {
    var chart = byId("storageChart");
    var empty = byId("storageChartEmpty");
    if (!chart || !empty) return;
    var points = drive.points || [];
    if (!points.length) {
      chartEmpty("暂无采样数据", "本版本每 15 分钟采样一次，历史会逐步积累。");
      return;
    }

    var hasAny = false;
    var maxPos = 0;
    var maxNeg = 0;
    var i;
    for (i = 0; i < points.length; i++) {
      if (points[i].delta_mb !== null && points[i].delta_mb !== undefined) {
        hasAny = true;
        if (points[i].delta_mb > maxPos) maxPos = points[i].delta_mb;
        if (points[i].delta_mb < maxNeg) maxNeg = points[i].delta_mb;
      }
    }
    if (!hasAny) {
      chartEmpty("暂无历史采样", "升级后首次运行只记录当前时点，下一时段起才会产生增量。");
      return;
    }

    var span = maxPos + Math.abs(maxNeg);
    if (span <= 0) span = 1;
    var zero = Math.abs(maxNeg) / span * 100;

    var yValues = [];
    var percents = [0, 25, 50, 75, 100];
    for (i = 0; i < percents.length; i++) {
      yValues.push((percents[i] - zero) / 100 * span);
    }

    var html = '<div class="chart-yaxis">';
    for (i = 0; i < percents.length; i++) {
      html += '<span style="bottom:' + percents[i] + '%">' + fmtAxis(yValues[i]) + "</span>";
    }
    html += "</div><div class=\"chart-bars\">";

    for (i = 0; i < points.length; i++) {
      var p = points[i];
      var delta = p.delta_mb;
      var bar;
      if (delta === null || delta === undefined) {
        bar = '<span class="chart-bar nodata" style="bottom:' + zero + '%;height:0"></span>';
      } else if (Number(delta) === 0) {
        bar = '<span class="chart-bar zero" style="bottom:' + zero + '%;height:2px"></span>';
      } else if (delta > 0) {
        var h = Math.max(1, delta / span * 100);
        bar = '<span class="chart-bar" style="bottom:' + zero + '%;height:' + h + '%"></span>';
      } else {
        var nh = Math.max(1, Math.abs(delta) / span * 100);
        bar = '<span class="chart-bar neg" style="top:' + (100 - zero) + '%;height:' + nh + '%"></span>';
      }
      var tip = p.title + "：";
      if (delta === null || delta === undefined) {
        tip += "无采样";
      } else {
        tip += fmtMb(delta) + "（" + (p.samples || 0) + " 个采样点）";
      }
      html += '<div class="chart-col" title="' + tip + '"><div class="chart-track">' +
        '<span class="chart-zero" style="bottom:' + zero + '%"></span>' + bar + "</div>" +
        '<div class="chart-xlabel' + (i === points.length - 1 ? " strong" : "") + '">' +
        p.label + "</div></div>";
    }
    html += "</div>";

    chart.innerHTML = html;
    chart.hidden = false;
    empty.hidden = true;
  }

  function updateStorageTotal(drive) {
    var totalEl = byId("storageTotal");
    if (!totalEl) return;
    if (!drive) {
      totalEl.innerHTML = "—";
      return;
    }
    var total = drive.period_total_mb;
    var label = RANGE_LABELS[state.range] || RANGE_LABELS.day;
    var cls = total > 0 ? "pos" : total < 0 ? "neg" : "";
    totalEl.innerHTML = label.range + "净增<b class=\"" + cls + "\">" + fmtMb(total) + "</b>";
    setText(byId("storageUpdated"), "数据时间 " + ((state.data && state.data.generated_at) || "—"));
  }

  function renderStorage(data) {
    state.data = data;
    var drives = data.drives || [];
    var drive = chooseDrive(drives);
    renderDriveTabs(drives);
    var note = byId("storageNote");
    if (!drive) {
      chartEmpty("未检测到本地磁盘", "网络盘、光驱与未接入的可移动盘不会计入存储统计。");
      updateStorageTotal(null);
      if (note) note.textContent = "";
      return;
    }
    renderChart(drive);
    updateStorageTotal(drive);
    if (note) {
      if (!drive.has_history) {
        note.className = "chart-note";
        note.innerHTML = "当前盘可用 " + drive.free_text + " / 共 " + drive.total_text +
          "。本版本刚开始采样，增量曲线会随运行时间自动生成。";
      } else {
        note.className = "chart-note";
        note.innerHTML = "当前盘已用 " + drive.used_text + " / 共 " + drive.total_text +
          " · 可用 " + drive.free_percent + "%。柱子表示该时段内已用空间的净变化，" +
          "下降会显示为红色负值；单位为 MB。";
      }
    }
  }

  function loadStorage() {
    var seq = ++state.seq;
    request("/api/storage/history?range=" + encodeURIComponent(state.range), function (error, data) {
      if (seq !== state.seq) return;
      if (error) {
        chartEmpty("历史数据读取失败", error + "，稍后会自动重试。");
        return;
      }
      renderStorage(data);
    });
  }

  function wireRange() {
    var box = byId("storageRange");
    if (!box) return;
    var buttons = box.getElementsByTagName("button");
    var i;
    for (i = 0; i < buttons.length; i++) {
      buttons[i].onclick = function () {
        state.range = this.getAttribute("data-range") || "day";
        var j;
        for (j = 0; j < buttons.length; j++) {
          buttons[j].className = "range-tab" + (buttons[j] === this ? " active" : "");
        }
        loadStorage();
      };
    }
  }

  function wireDriveTabs() {
    var box = byId("storageDriveTabs");
    if (!box) return;
    box.onclick = function (event) {
      event = event || window.event;
      var target = event.target || event.srcElement;
      while (target && target !== box && (!target.getAttribute || !target.getAttribute("data-drive"))) {
        target = target.parentNode;
      }
      if (!target || target === box) return;
      var drive = target.getAttribute("data-drive");
      if (!drive || drive === state.drive) return;
      state.drive = drive;
      renderDriveTabs((state.data && state.data.drives) || []);
      if (state.data) renderStorage(state.data);
    };
  }

  function start() {
    if (byId("cpuPercent")) {
      updateSystem();
      window.setInterval(syncSystem, 2000);
      window.addEventListener("pageshow", syncSystem);
      document.addEventListener("visibilitychange", function () {
        if (!document.hidden) syncSystem();
      });
    }
    if (byId("storageChart")) {
      wireRange();
      wireDriveTabs();
      loadStorage();
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start, false);
  } else {
    start();
  }
})();
