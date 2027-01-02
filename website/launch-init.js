(function () {
  window.__nbLaunchStart = (window.performance && window.performance.now) ? window.performance.now() : Date.now();
  var rm = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var sy = window.scrollY || window.pageYOffset || 0;
  if (rm || sy > 2 || (window.location && window.location.hash && window.location.hash.length > 1)) {
    document.documentElement.setAttribute('data-launch-state', 'complete');
  }
})();
