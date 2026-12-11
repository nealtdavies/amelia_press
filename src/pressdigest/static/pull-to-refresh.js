// Pull down at the top of the page (or press Refresh) to see the newest stories.
// iOS home-screen apps have no built-in refresh.
(function () {
  var LIMIT = 80, startY = null, pulled = 0;
  var bar = document.createElement("div");
  bar.className = "ptr";
  bar.textContent = "Pull to refresh";
  document.body.appendChild(bar);
  function show(px) {
    bar.style.transform = "translateY(" + (px - 44) + "px)";
    bar.style.opacity = Math.min(1, px / LIMIT);
    bar.textContent = px >= LIMIT ? "Release to refresh" : "Pull to refresh";
  }
  window.addEventListener("touchstart", function (e) {
    startY = (window.scrollY <= 0 && e.touches.length === 1) ? e.touches[0].clientY : null;
    pulled = 0;
  }, { passive: true });
  window.addEventListener("touchmove", function (e) {
    if (startY === null) return;
    pulled = Math.max(0, (e.touches[0].clientY - startY) * 0.5);
    if (window.scrollY > 0) { startY = null; show(0); return; }
    show(Math.min(pulled, LIMIT + 20));
  }, { passive: true });
  window.addEventListener("touchend", function () {
    if (startY !== null && pulled >= LIMIT) {
      bar.textContent = "Refreshing...";
      refresh();
    } else {
      show(0);
    }
    startY = null;
  }, { passive: true });
  var btn = document.querySelector(".refresh");
  if (btn) btn.addEventListener("click", function () { btn.textContent = "Refreshing..."; refresh(); });
  // Asked for by the reader: open the newest day on the same tab (see latest.js).
  function refresh() {
    if (window.pressDigestGoToLatest) window.pressDigestGoToLatest();
    else location.reload();
  }
})();
