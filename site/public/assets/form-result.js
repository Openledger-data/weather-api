/* Shows the outcome of a waitlist or removal form after the API redirects back with ?r=<result>.
   The message is picked from a fixed list and written with textContent: nothing from the URL is rendered.
   No tracking, no cookies, no network. Without JavaScript the form still works; the message is simply absent. */
(function () {
  "use strict";
  var box = document.getElementById("form-result");
  if (!box) return;
  var TEXT = {
    added: ["ok", "You are on the waitlist. We plan to email you when free API keys are available."],
    removed: ["ok", "Done. If that address was on the waitlist, it has been removed."],
    invalid_email: ["error", "That does not look like an email address. Please check it and try again."],
    region_not_open: ["notice", "Sign-ups are not open in your region yet."],
    rate_limited: ["error", "Too many sign-ups right now. Please try again later."],
    waitlist_full: ["notice", "The waitlist is full. Thank you for your interest."],
    forbidden_origin: ["error", "The form could not be submitted. Reload the page and try again."],
    too_large: ["error", "The form could not be submitted. Reload the page and try again."],
    unsupported_media_type: ["error", "The form could not be submitted. Reload the page and try again."],
    store_error: ["error", "The waitlist could not be written right now. Please try again later."]
  };
  var hit = TEXT[new URLSearchParams(window.location.search).get("r")];
  if (!hit) return;
  box.setAttribute("data-kind", hit[0]);
  box.setAttribute("data-shown", "true");
  box.textContent = hit[1];
  // Drop ?r= so a reload or a shared link does not show the message again.
  if (window.history && window.history.replaceState) window.history.replaceState(null, "", window.location.pathname);
})();
