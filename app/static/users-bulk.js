(function () {
  var all = document.getElementById('batch-all');
  var boxes = Array.prototype.slice.call(document.querySelectorAll('.batch-user'));
  var count = document.getElementById('batch-count');
  function refresh() {
    var n = boxes.filter(function (b) { return b.checked; }).length;
    if (count) { count.textContent = n; }
    if (all) { all.checked = n > 0 && n === boxes.length; all.indeterminate = n > 0 && n < boxes.length; }
  }
  if (all) { all.addEventListener('change', function () { boxes.forEach(function (b) { b.checked = all.checked; }); refresh(); }); }
  boxes.forEach(function (b) { b.addEventListener('change', refresh); });
  refresh();
})();
