/* 账号组「访问文件夹」目录树与磁盘剩余空间提示。
 * 使用 ES5 + XMLHttpRequest：Cent Browser/Chromium 86、IE11 均可执行。
 */
(function () {
  "use strict";

  var GIB = 1073741824;
  var picker = null;
  var tree = null;
  var treeHead = null;
  var pathInput = null;
  var upBtn = null;
  var newBtn = null;
  var newBar = null;
  var newName = null;
  var newError = null;
  var createBtn = null;
  var newCancelBtn = null;
  var selectBtn = null;
  var statusEl = null;
  var emptyEl = null;
  var spaceBar = null;
  var spaceText = null;
  var spaceMeter = null;
  var formInput = null;
  var formHint = null;
  var selectedPath = "";
  var selectedVolume = null;
  var activeXhr = null;
  var csrfValue = "";

  function byId(id) {
    return document.getElementById(id);
  }

  function trim(value) {
    return String(value == null ? "" : value).replace(/^\s+|\s+$/g, "");
  }

  function normalizePath(path) {
    var value = String(path || "").replace(/\//g, "\\");
    value = value.replace(/\\+$/g, "");
    if (/^[A-Za-z]:$/.test(value)) value += "\\";
    return value.toLowerCase();
  }

  function parentPath(path) {
    var value = String(path || "");
    if (!value) return "";
    if (/^[A-Za-z]:\\?$/.test(value)) return "";
    var index = value.lastIndexOf("\\");
    if (index <= 2) return value.substring(0, 2) + "\\";
    return value.substring(0, index);
  }

  function formatGib(bytes) {
    var value = Number(bytes || 0) / GIB;
    if (value >= 100) return value.toFixed(0) + " GB";
    if (value >= 10) return value.toFixed(1) + " GB";
    return value.toFixed(2) + " GB";
  }

  function volumeText(volume) {
    if (!volume) return "磁盘容量未知";
    return "剩余 " + formatGib(volume.free) + " / 共 " + formatGib(volume.total);
  }

  function makeVolumeBadge(volume) {
    var badge = document.createElement("span");
    badge.className = "vol-badge " + (volume && volume.low ? "low" : "ok");
    var dot = document.createElement("span");
    dot.className = "vol-dot";
    badge.appendChild(dot);
    var text = document.createElement("span");
    text.textContent = volume ? "剩余 " + formatGib(volume.free) : "容量未知";
    badge.appendChild(text);
    if (volume) badge.title = volumeText(volume);
    return badge;
  }

  function setSpaceBar(volume, label) {
    if (!spaceBar) return;
    if (!volume) {
      spaceBar.className = "folder-space-bar";
      spaceBar.hidden = true;
      return;
    }
    spaceBar.hidden = false;
    spaceBar.className = "folder-space-bar" + (volume.low ? " low" : "");
    var dot = byId("folderSpaceDot");
    if (dot) dot.className = "vol-dot";
    if (spaceText) {
      spaceText.textContent = (label ? label + " · " : "") + volumeText(volume) +
        "（可用 " + Number(volume.free_percent || 0).toFixed(1) + "%）";
    }
    if (spaceMeter) {
      spaceMeter.style.width = Math.max(0, Math.min(100, Number(volume.free_percent || 0))) + "%";
    }
  }

  function setStatus(text, low) {
    if (!statusEl) return;
    statusEl.textContent = text || "";
    statusEl.className = "folder-status" + (low ? " low" : "");
  }

  function updateFormHint(path, volume) {
    if (!formHint) return;
    if (!path || !volume) {
      formHint.textContent = "";
      formHint.className = "hint";
      return;
    }
    formHint.textContent = volumeText(volume);
    formHint.className = "hint" + (volume.low ? " low" : "");
    formHint.title = "小于 10 GB 标红，大于等于 10 GB 标绿";
  }

  function applySelection(path, volume, label) {
    if (newBar && !newBar.hidden) closeNewBar();
    selectedPath = path || "";
    selectedVolume = volume || null;
    if (pathInput) pathInput.value = selectedPath || "此电脑";
    if (selectBtn) selectBtn.disabled = !selectedPath;
    if (upBtn) upBtn.disabled = !selectedPath || !parentPath(selectedPath);
    if (newBtn) newBtn.disabled = !selectedPath;
    setSpaceBar(selectedVolume, label);
    if (selectedPath) {
      setStatus("已选择：" + selectedPath, selectedVolume && selectedVolume.low);
    } else {
      setStatus("请选择一个文件夹。", false);
    }
    var rows = tree ? tree.getElementsByTagName("div") : [];
    var i;
    var matched = null;
    for (i = 0; i < rows.length; i++) {
      if (rows[i].className.indexOf("tree-row") >= 0) {
        rows[i].className = rows[i].className.replace(/\s*selected/g, "");
        if (rows[i].getAttribute("data-path") &&
            normalizePath(rows[i].getAttribute("data-path")) === normalizePath(selectedPath)) {
          rows[i].className += " selected";
          matched = rows[i];
        }
      }
    }
    if (matched) {
      try { matched.scrollIntoView(false); } catch (ignore) {}
    }
  }

  function selectPath(path, volume, label) {
    applySelection(path, volume, label);
    updateFormHint(path, volume);
  }

  function csrfToken() {
    if (csrfValue) return csrfValue;
    var fields = document.getElementsByName("_csrf");
    if (fields && fields.length && fields[0].value) csrfValue = fields[0].value;
    return csrfValue;
  }

  function closeNewBar() {
    if (!newBar) return;
    newBar.hidden = true;
    if (newError) newError.textContent = "";
    if (createBtn) createBtn.disabled = false;
  }

  function openNewBar() {
    if (!newBar || !selectedPath) return;
    newBar.hidden = false;
    if (newError) newError.textContent = "";
    if (newName) {
      newName.value = "";
      try { newName.focus(); } catch (ignore) {}
    }
  }

  function postMkdir(path, name, callback) {
    var xhr = new XMLHttpRequest();
    activeXhr = xhr;
    xhr.open("POST", "/api/browse/mkdir", true);
    xhr.setRequestHeader("Content-Type", "application/x-www-form-urlencoded");
    xhr.setRequestHeader("Accept", "application/json");
    xhr.setRequestHeader("X-CSRF-Token", csrfToken());
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) return;
      activeXhr = null;
      if (xhr.status === 401) {
        window.location.assign("/login");
        return;
      }
      var data = null;
      try { data = JSON.parse(xhr.responseText || "{}"); } catch (ignore) { data = null; }
      if (xhr.status !== 200) {
        callback(data && data.error ? data.error : "创建失败（HTTP " + xhr.status + "），请刷新页面重试。", data);
        return;
      }
      callback("", data || {});
    };
    xhr.onerror = function () {
      activeXhr = null;
      callback("网络连接中断，请重试。", null);
    };
    xhr.send("path=" + encodeURIComponent(path) + "&name=" + encodeURIComponent(name));
  }

  function refreshChildren(path, callback) {
    var row = findRow(path);
    if (!row) {
      if (callback) callback();
      return;
    }
    var li = row.parentNode;
    var children = li ? li.getElementsByTagName("ul")[0] : null;
    if (!children) {
      if (callback) callback();
      return;
    }
    api(path, function (error, data) {
      if (!error && data) {
        fillChildren(li, data, path);
        row.setAttribute("data-loaded", "1");
        var toggle = row.getElementsByTagName("button")[0];
        if (toggle) {
          toggle.textContent = "▾";
          toggle.setAttribute("aria-label", "收起");
        }
      } else if (error) {
        setStatus(error, true);
      }
      if (callback) callback();
    });
  }

  function submitNewFolder() {
    if (!selectedPath || !newName) return;
    var name = trim(newName.value);
    if (!name) {
      if (newError) newError.textContent = "请输入文件夹名称。";
      newName.focus();
      return;
    }
    var parent = selectedPath;
    if (newError) newError.textContent = "";
    if (createBtn) createBtn.disabled = true;
    postMkdir(parent, name, function (error, data) {
      if (createBtn) createBtn.disabled = false;
      if (error) {
        if (newError) newError.textContent = error;
        if (newName) newName.focus();
        return;
      }
      closeNewBar();
      refreshChildren(parent, function () {
        locate(data.path, function () {
          setStatus("文件夹已创建并选中：" + data.path, false);
        });
      });
    });
  }

  function api(path, callback) {
    var xhr = new XMLHttpRequest();
    activeXhr = xhr;
    var url = "/api/browse";
    if (path) url += "?path=" + encodeURIComponent(path);
    xhr.open("GET", url, true);
    xhr.setRequestHeader("Accept", "application/json");
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) return;
      activeXhr = null;
      if (xhr.status === 401) {
        window.location.assign("/login");
        return;
      }
      var data = null;
      try { data = JSON.parse(xhr.responseText || "{}"); } catch (ignore) { data = null; }
      if (xhr.status !== 200 || !data) {
        callback(data && data.error ? data.error : "目录读取失败，请稍后重试。", null);
        return;
      }
      callback("", data);
    };
    xhr.onerror = function () {
      activeXhr = null;
      callback("网络连接中断，请重试。", null);
    };
    xhr.send(null);
  }

  function clearTree() {
    if (!tree) return;
    while (tree.firstChild) tree.removeChild(tree.firstChild);
    if (emptyEl) emptyEl.hidden = true;
  }

  function createToggle(hasChildren) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "tree-toggle" + (hasChildren ? "" : " leaf");
    button.textContent = hasChildren ? "▸" : "";
    button.tabIndex = hasChildren ? 0 : -1;
    button.setAttribute("aria-label", hasChildren ? "展开" : "无子文件夹");
    return button;
  }

  function makeRow(item, isDrive, hasChildren, nodeVolume) {
    var li = document.createElement("li");
    li.setAttribute("role", "treeitem");
    var row = document.createElement("div");
    row.className = "tree-row";
    row.setAttribute("data-path", item.path);
    row.setAttribute("data-kind", isDrive ? "drive" : "folder");
    row.tabIndex = 0;
    var rowVolume = isDrive ? (item.volume || nodeVolume || null) : (nodeVolume || null);

    var toggle = createToggle(hasChildren);
    row.appendChild(toggle);

    var icon = document.createElement("span");
    icon.className = "tree-ico" + (isDrive ? " drive" : "");
    row.appendChild(icon);

    var name = document.createElement("span");
    name.className = "tree-name" + (isDrive ? " drive-name" : "");
    name.textContent = item.name;
    row.appendChild(name);

    var spacer = document.createElement("span");
    spacer.className = "tree-spacer";
    row.appendChild(spacer);

    li.appendChild(row);

    if (hasChildren) {
      var children = document.createElement("ul");
      children.setAttribute("role", "group");
      children.hidden = true;
      var loading = document.createElement("li");
      loading.className = "folder-empty";
      loading.textContent = "展开后加载…";
      children.appendChild(loading);
      li.appendChild(children);
    }

    row.onclick = function (event) {
      if (event && event.stopPropagation) event.stopPropagation();
      selectPath(item.path, rowVolume, isDrive ? item.path : "");
      if (hasChildren && children.hidden) {
        toggleNode(row, true);
      }
    };
    row.onkeydown = function (event) {
      event = event || window.event;
      if (event.keyCode === 13 || event.keyCode === 32) {
        if (event.preventDefault) event.preventDefault();
        row.onclick(event);
      }
    };
    toggle.onclick = function (event) {
      if (event && event.stopPropagation) event.stopPropagation();
      if (event && event.preventDefault) event.preventDefault();
      toggleNode(row, children.hidden);
    };
    return li;
  }

  function fillChildren(li, data, parentLabel) {
    var children = li.getElementsByTagName("ul")[0];
    if (!children) return;
    while (children.firstChild) children.removeChild(children.firstChild);
    var entries = data.entries || [];
    var i;
    for (i = 0; i < entries.length; i++) {
      children.appendChild(makeRow({
        name: entries[i].name,
        path: entries[i].path,
        volume: null
      }, false, true, data.volume || null));
    }
    if (!entries.length) {
      var empty = document.createElement("li");
      empty.className = "folder-empty";
      empty.textContent = "没有子文件夹";
      children.appendChild(empty);
    }
    children.hidden = false;
    if (emptyEl) emptyEl.hidden = true;
  }

  function toggleNode(row, open) {
    var li = row.parentNode;
    var children = li.getElementsByTagName("ul")[0];
    if (!children) return;
    var toggle = row.getElementsByTagName("button")[0];
    if (open) {
      if (!row.getAttribute("data-loaded")) {
        row.setAttribute("data-loading", "1");
        api(row.getAttribute("data-path"), function (error, data) {
          row.removeAttribute("data-loading");
          if (error) {
            if (toggle) toggle.textContent = "▸";
            selectPath(row.getAttribute("data-path"), null, "");
            setStatus(error, true);
            return;
          }
          fillChildren(li, data, row.getAttribute("data-path"));
          row.setAttribute("data-loaded", "1");
          if (toggle) {
            toggle.textContent = "▾";
            toggle.setAttribute("aria-label", "收起");
          }
        });
      } else {
        children.hidden = false;
        if (toggle) toggle.textContent = "▾";
      }
    } else {
      children.hidden = true;
      if (toggle) toggle.textContent = "▸";
    }
  }

  function renderRoot(data) {
    clearTree();
    if (treeHead) {
      treeHead.textContent = "此电脑";
      treeHead.hidden = false;
    }
    var drives = data.drives || [];
    var i;
    for (i = 0; i < drives.length; i++) {
      tree.appendChild(makeRow({
        name: drives[i].name,
        path: drives[i].path,
        volume: drives[i].volume
      }, true, true));
    }
    if (!drives.length) {
      if (emptyEl) {
        emptyEl.hidden = false;
        emptyEl.textContent = "未检测到可浏览的磁盘，请手动输入路径。";
      }
    }
  }

  function findRow(path, root) {
    var scope = root || tree;
    if (!scope) return null;
    var rows = scope.getElementsByTagName("div");
    var i;
    for (i = 0; i < rows.length; i++) {
      if (rows[i].className.indexOf("tree-row") >= 0 &&
          rows[i].getAttribute("data-path") &&
          normalizePath(rows[i].getAttribute("data-path")) === normalizePath(path)) {
        return rows[i];
      }
    }
    return null;
  }

  function locate(path, done) {
    var value = trim(path);
    if (!value) {
      applySelection("", null, "");
      if (done) done();
      return;
    }
    var match = /^([A-Za-z]:)\\?(.*)$/.exec(value);
    if (!match) {
      setStatus("当前路径不是本地磁盘绝对路径，请手动输入或从磁盘选择。", true);
      applySelection("", null, "");
      if (done) done();
      return;
    }
    var drivePath = match[1] + "\\";
    var rest = trim(match[2]);
    var segments = rest ? rest.split(/\\+/) : [];
    var driveRow = findRow(drivePath);
    if (!driveRow) {
      setStatus("未找到磁盘 " + drivePath + "，请从列表选择。", true);
      if (done) done();
      return;
    }

    var volume = null;
    var index = 0;

    function prefixAt(count) {
      var prefix = drivePath;
      var n;
      for (n = 0; n < count; n++) {
        prefix += segments[n] + (n < count - 1 ? "\\" : "");
      }
      return prefix;
    }

    function ensureOpen(row, callback) {
      if (row.getAttribute("data-loaded")) {
        callback();
        return;
      }
      toggleNode(row, true);
      var tries = 0;
      var timer = window.setInterval(function () {
        tries += 1;
        if (row.getAttribute("data-loaded") || tries > 40) {
          window.clearInterval(timer);
          callback();
        }
      }, 120);
    }

    function finish() {
      if (segments.length) {
        applySelection(value, volume, drivePath);
        updateFormHint(value, volume);
      } else {
        applySelection(drivePath, volume, drivePath);
        updateFormHint(drivePath, volume);
      }
      if (done) done();
    }

    function walk() {
      if (index >= segments.length) {
        finish();
        return;
      }
      var prefix = prefixAt(index + 1);
      var row = findRow(prefix);
      if (!row) {
        setStatus("目标路径不存在或不可访问，已定位到上级目录。", true);
        if (index === 0) {
          applySelection(drivePath, volume, drivePath);
        }
        if (done) done();
        return;
      }
      index += 1;
      selectPath(row.getAttribute("data-path"), volume, drivePath);
      if (index >= segments.length) {
        finish();
        return;
      }
      ensureOpen(row, walk);
    }

    selectPath(drivePath, null, "此电脑");
    ensureOpen(driveRow, function () {
      api(drivePath, function (error, data) {
        if (!error && data && data.volume) {
          volume = data.volume;
          updateFormHint(value, volume);
          setSpaceBar(volume, drivePath);
        }
        walk();
      });
    });
  }

  function openPicker(startPath) {
    if (!picker) return;
    picker.hidden = false;
    closeNewBar();
    selectedPath = "";
    selectedVolume = null;
    if (selectBtn) selectBtn.disabled = true;
    if (upBtn) upBtn.disabled = true;
    if (newBtn) newBtn.disabled = true;
    if (pathInput) pathInput.value = "";
    setSpaceBar(null, "");
    setStatus("正在读取磁盘…", false);
    api("", function (error, data) {
      if (error) {
        setStatus(error, true);
        return;
      }
      renderRoot(data);
      setStatus("请选择文件夹。", false);
      if (startPath) {
        locate(startPath);
      }
    });
    window.setTimeout(function () {
      try { if (selectBtn) selectBtn.focus(); } catch (ignore) {}
    }, 30);
  }

  function closePicker() {
    if (!picker) return;
    picker.hidden = true;
    if (activeXhr) {
      try { activeXhr.abort(); } catch (ignore) {}
      activeXhr = null;
    }
  }

  function commitSelection() {
    if (!selectedPath || !formInput) return;
    formInput.value = selectedPath;
    try {
      formInput.dispatchEvent(new Event("input", { bubbles: true }));
      formInput.dispatchEvent(new Event("change", { bubbles: true }));
    } catch (ignore) {
      var legacy = document.createEvent("Event");
      legacy.initEvent("change", true, false);
      formInput.dispatchEvent(legacy);
    }
    updateFormHint(selectedPath, selectedVolume);
    formInput.focus();
    closePicker();
  }

  function wire() {
    picker = byId("folderPicker");
    tree = byId("folderTree");
    treeHead = byId("folderTreeHead");
    pathInput = byId("folderPathInput");
    upBtn = byId("folderUpBtn");
    newBtn = byId("folderNewBtn");
    newBar = byId("folderNewBar");
    newName = byId("folderNewName");
    newError = byId("folderNewError");
    createBtn = byId("folderCreateBtn");
    newCancelBtn = byId("folderNewCancelBtn");
    selectBtn = byId("folderSelectBtn");
    statusEl = byId("folderStatus");
    emptyEl = byId("folderEmpty");
    spaceBar = byId("folderSpaceBar");
    spaceText = byId("folderSpaceText");
    spaceMeter = byId("folderSpaceMeter");
    formInput = byId("root_dir");
    formHint = byId("rootDirSpaceHint");

    var trigger = byId("browseFolderBtn");
    if (trigger) {
      trigger.onclick = function (event) {
        if (event) {
          if (event.preventDefault) event.preventDefault();
          if (event.stopPropagation) event.stopPropagation();
        }
        openPicker(formInput ? trim(formInput.value) : "");
        return false;
      };
    }
    var cancel = byId("folderCancelBtn");
    if (cancel) cancel.onclick = closePicker;
    var close = byId("folderCloseBtn");
    if (close) close.onclick = closePicker;
    if (selectBtn) selectBtn.onclick = commitSelection;
    if (upBtn) {
      upBtn.onclick = function () {
        var parent = parentPath(selectedPath);
        if (!parent) return;
        locate(parent);
      };
    }
    if (newBtn) newBtn.onclick = openNewBar;
    if (newCancelBtn) newCancelBtn.onclick = closeNewBar;
    if (createBtn) createBtn.onclick = submitNewFolder;
    if (newName) {
      newName.onkeydown = function (event) {
        event = event || window.event;
        if (event.keyCode === 13) {
          if (event.preventDefault) event.preventDefault();
          submitNewFolder();
        } else if (event.keyCode === 27) {
          if (event.preventDefault) event.preventDefault();
          if (event.stopPropagation) event.stopPropagation();
          closeNewBar();
        }
      };
    }
    if (picker) {
      picker.onclick = function (event) {
        if (event && event.target === picker) closePicker();
      };
    }
    document.onkeydown = function (event) {
      event = event || window.event;
      if (event.keyCode === 27 && picker && !picker.hidden) closePicker();
    };

    if (formInput) {
      formInput.onblur = function () {
        var value = trim(formInput.value);
        if (!value) {
          updateFormHint("", null);
          if (formHint) formHint.textContent = "";
          return;
        }
        api(value, function (error, data) {
          if (!error && data && data.volume) updateFormHint(value, data.volume);
        });
      };
    }

    if (formInput && trim(formInput.value)) {
      api(trim(formInput.value), function (error, data) {
        if (!error && data && data.volume) updateFormHint(trim(formInput.value), data.volume);
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wire, false);
  } else {
    wire();
  }
})();
