(function () {
  var pubkeyOnly = document.getElementById('pubkey_only');
  var allowFtp = document.getElementById('allow_ftp');
  if (!pubkeyOnly || !allowFtp) { return; }
  function sync() {
    var label = allowFtp.closest('.check');
    if (pubkeyOnly.checked) {
      allowFtp.checked = false;
      allowFtp.disabled = true;
      if (label) { label.style.opacity = '.45'; }
    } else {
      allowFtp.disabled = false;
      if (label) { label.style.opacity = ''; }
    }
  }
  pubkeyOnly.addEventListener('change', sync);
  sync();
})();
