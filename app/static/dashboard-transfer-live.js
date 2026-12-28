// 1.9.7：实时传输每 2 秒刷新一次，只重画表体，不整页刷新
(function () {
  var body = document.querySelector('#transfer-table tbody');
  var summary = document.getElementById('transfer-summary');
  if (!body || !summary) { return; }
  function esc(text) {
    return String(text == null ? '' : text).replace(/[&<>"]/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c];
    });
  }
  function row(t) {
    var pct = t.percent || 3;
    var size = esc(t.done_text) + (t.total ? ' / ' + esc(t.total_text) + '（' + t.percent + '%）' : '');
    return '<tr>' +
      '<td class="mono">' + esc(t.username) + '<div class="muted">' + esc(t.ip) + '</div></td>' +
      '<td><span class="badge badge-read">' + esc(t.protocol) + '</span><div class="muted">' +
        (t.direction === 'upload' ? '上传' : '下载') + '</div></td>' +
      '<td class="mono path" title="' + esc(t.path) + '">' + esc(t.path) + '</td>' +
      '<td>' + size + '<div class="progress"><span style="width:' + pct + '%"></span></div></td>' +
      '<td class="mono">' + esc(t.speed_text) +
        (t.limit_kbps ? '<div class="muted">限速 ' + t.limit_kbps + ' KB/s</div>' : '') + '</td>' +
      '<td class="mono">' + esc(t.eta_text) + '<div class="muted">已用 ' + esc(t.elapsed_text) + '</div></td>' +
      '</tr>';
  }
  function empty() {
    return '<tr><td colspan="6" class="muted" style="text-align:center;padding:18px">' +
      '当前没有进行中的传输。客户端上传或下载时会在这里显示文件名、进度、速度与预计剩余时间。</td></tr>';
  }
  function refresh() {
    fetch('/api/transfers', {headers: {'X-Requested-With': 'fetch'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data) { return; }
        summary.textContent = '上传 ' + data.summary.upload_text + ' · 下载 ' +
          data.summary.download_text + ' · ' + data.summary.count + ' 个进行中';
        body.innerHTML = data.items.length ? data.items.map(row).join('') : empty();
      })
      .catch(function () {});
  }
  setInterval(refresh, 2000);
})();
