/*
 * Tells the reader when newer stories exist, without ever moving the page.
 *
 * Checks /latest.json every five minutes, and straight away whenever the tab
 * comes back into view (for example when the browser is reopened days later).
 * When newer content exists it only reveals the "Newer stories are available"
 * bar; nothing reloads or scrolls until the reader taps it.
 */
(function () {
  "use strict";

  var CHECK_EVERY_MS = 5 * 60 * 1000;
  var panel = document.getElementById("freshness");
  var notice = document.getElementById("newer-notice");
  if (!panel || !notice) {
    return;
  }

  var shownLatest = panel.dataset.latest;
  var shownVersion = panel.dataset.version;
  var checking = false;

  function check() {
    if (checking || !notice.hidden || document.visibilityState === "hidden") {
      return;
    }
    checking = true;
    fetch("/latest.json", { cache: "no-store", credentials: "same-origin" })
      .then(function (response) {
        return response.ok ? response.json() : null;
      })
      .then(function (data) {
        if (data && (data.latest !== shownLatest || data.version !== shownVersion)) {
          notice.hidden = false;
        }
      })
      .catch(function () {
        /* Offline or server restarting: try again at the next check. */
      })
      .then(function () {
        checking = false;
      });
  }

  window.setInterval(check, CHECK_EVERY_MS);
  document.addEventListener("visibilitychange", check);
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) {
      check();
    }
  });
})();
