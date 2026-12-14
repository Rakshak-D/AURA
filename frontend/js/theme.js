// Runs before first paint so the chosen theme never flashes.
(function () {
  var choice = "graphite";
  try { choice = localStorage.getItem("aura-theme") || choice; } catch (_) { /* storage may be blocked */ }
  var light = window.matchMedia("(prefers-color-scheme: light)");
  window.applyTheme = function (next) {
    choice = next || choice;
    try { localStorage.setItem("aura-theme", choice); } catch (_) { /* ignore */ }
    var theme = choice === "system" ? (light.matches ? "daybreak" : "graphite") : choice;
    document.documentElement.dataset.theme = theme;
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = theme === "daybreak" ? "#F5F2EB" : "#111210";
    window.dispatchEvent(new Event("aura-theme"));
  };
  light.addEventListener("change", function () { window.applyTheme(); });
  window.applyTheme();
})();
