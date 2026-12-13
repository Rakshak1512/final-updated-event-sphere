(function () {
  try {
    var saved = localStorage.getItem('sems-theme');
    var theme = saved || 'dark';
    document.documentElement.setAttribute('data-theme', theme);
  } catch (e) {
    document.documentElement.setAttribute('data-theme', 'dark');
  }
})();
