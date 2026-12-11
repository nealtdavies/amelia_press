// Lets the reader know when newer stories have been published, and takes them to the
// newest day when they ask (the Refresh button, pull to refresh, or the notice's link).
// It never reloads, scrolls or moves the page by itself, so reading is never interrupted.
(function () {
  var body = document.body;
  var version = body.getAttribute("data-version");
  var tab = body.getAttribute("data-tab") || "top";
  if (!version) return; // only the published site has latest.json

  var notice = document.getElementById("newer-notice");
  var dismissed = null; // the version the reader said "Not now" to
  if (notice) {
    notice.querySelector(".dismiss").addEventListener("click", function () {
      dismissed = notice.getAttribute("data-shown");
      notice.hidden = true;
    });
  }
  var CHECK_EVERY_MS = 5 * 60 * 1000;
  var DAY = /^\d{4}-\d{2}-\d{2}$/;

  function latestUrl(info) {
    return "/day/" + info.latest + "/" + encodeURIComponent(tab) + "/";
  }

  function fetchLatest() {
    // no-store: always ask the site, never a stored copy. Errors (offline, signed out)
    // resolve to null and are ignored.
    return fetch("/latest.json", { cache: "no-store", credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (info) { return info && DAY.test(info.latest) ? info : null; })
      .catch(function () { return null; });
  }

  function check() {
    if (document.visibilityState !== "visible" || !notice) return;
    fetchLatest().then(function (info) {
      if (!info || info.version === version || info.version === dismissed) return;
      notice.querySelector("a").setAttribute("href", latestUrl(info));
      notice.setAttribute("data-shown", info.version);
      notice.hidden = false; // floats over the page; nothing on the page moves
    });
  }

  window.pressDigestGoToLatest = function () {
    fetchLatest().then(function (info) {
      if (info) location.assign(latestUrl(info));
      else location.reload();
    });
  };

  check();
  setInterval(check, CHECK_EVERY_MS);
  document.addEventListener("visibilitychange", check);
  window.addEventListener("pageshow", function (e) { if (e.persisted) check(); });
})();
