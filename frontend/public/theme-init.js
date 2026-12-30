// Apply the saved theme before first paint to avoid a flash.
(function () {
  try {
    var pref = localStorage.getItem('council-theme') || 'system';
    var dark = pref === 'dark' || (pref === 'system' && window.matchMedia('(prefers-color-scheme: dark)').matches);
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  } catch {
    // storage unavailable: the default theme applies
  }
})();
