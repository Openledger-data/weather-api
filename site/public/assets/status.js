/* Live API status badge. No tracking, no cookies: one GET to the public /health endpoint. */
(function () {
  "use strict";
  var badge = document.getElementById("api-status");
  var text = document.getElementById("api-status-text");
  if (!badge || !text || typeof fetch !== "function") return;

  function set(state, message) {
    badge.setAttribute("data-state", state);
    text.textContent = message;
  }

  var controller = typeof AbortController === "function" ? new AbortController() : null;
  var timer = controller ? setTimeout(function () { controller.abort(); }, 6000) : null;

  fetch("https://api.claritysources.com/health", {
    headers: { accept: "application/json" },
    cache: "no-store",
    signal: controller ? controller.signal : undefined
  })
    .then(function (res) {
      if (!res.ok) throw new Error("http " + res.status);
      return res.json();
    })
    .then(function (data) {
      if (!data || data.ok !== true) throw new Error("not ok");
      var phase = data.dataset === "pre-launch" ? "dataset pre-launch" : "dataset " + String(data.dataset);
      set("up", "API operational · v" + String(data.version) + " · " + phase);
    })
    .catch(function () {
      set("down", "API unreachable right now. Reload to retry.");
    })
    .then(function () {
      if (timer) clearTimeout(timer);
    });
})();
