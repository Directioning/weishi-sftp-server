(function () {
  var box = document.getElementById('archive-progress');
  if (!box) { return; }
  var reloaded = false;
  function paint(job) {
    if (!job || job.state === 'idle') { box.style.display = 'none'; return; }
    box.style.display = 'flex';
    if (job.state === 'running') {
      box.textContent = '正在归档：' + job.done + ' / ' + job.total + ' 条（' + job.percent +
        '%），已写文件 ' + (job.files || []).length + ' 个，目录 ' + job.dir;
    } else if (job.state === 'done') {
      box.textContent = '归档完成：' + job.done + ' / ' + job.total + ' 条，文件 ' +
        (job.files || []).join('、') + '（sha256 已写入同名 .sha256）';
    } else {
      box.className = 'alert alert-error';
      box.textContent = '归档失败：' + (job.error || '未知原因');
    }
  }
  function tick() {
    fetch(box.dataset.statusUrl, {headers: {'X-Requested-With': 'fetch'}})
      .then(function (r) { return r.json(); })
      .then(function (job) {
        paint(job);
        if (job.state === 'running') { setTimeout(tick, 1500); }
        else if (job.state === 'done' && !reloaded) { reloaded = true; setTimeout(function () { location.reload(); }, 1200); }
      })
      .catch(function () { setTimeout(tick, 4000); });
  }
  tick();
})();
