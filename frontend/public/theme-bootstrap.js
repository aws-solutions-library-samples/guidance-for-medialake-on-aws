/**
 * No-flash theme bootstrap: apply the persisted color mode synchronously,
 * before any stylesheet/React work, so the first paint matches the user's
 * theme. Mirrors the zustand persist key in stores/themeStore.ts
 * ('mlake-theme-store', partialized { colorMode, ... }). Defaults to dark
 * (the store default) when nothing is persisted.
 *
 * Served as an external file (not inline) so it complies with the
 * CloudFront CSP `script-src 'self' blob:` — inline scripts are blocked.
 */
(function () {
  var mode = 'dark';
  try {
    var raw = localStorage.getItem('mlake-theme-store');
    if (raw) {
      var persisted = JSON.parse(raw);
      if (persisted && persisted.state && persisted.state.colorMode === 'light') {
        mode = 'light';
      }
    }
  } catch (e) {
    /* corrupted storage — fall through to dark */
  }
  var root = document.documentElement;
  root.classList.add(mode);
  root.style.colorScheme = mode;
})();
