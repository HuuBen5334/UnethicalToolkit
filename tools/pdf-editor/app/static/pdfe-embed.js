// Runs inside each pdf.js viewer iframe, before viewer.mjs (classic script, so it runs first).
// It only wires the iframe to the parent app (window.parent.__pdfeHost); everything else
// (options, commit, overlays) is driven from the parent, which is same-origin.
(function () {
  "use strict";
  var link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = "../../pdfe-embed.css";
  document.head.appendChild(link);

  function host() {
    try { return window.parent !== window && window.parent.__pdfeHost || null; } catch (e) { return null; }
  }

  // Capture phase on window, registered before pdf.js's own handlers (e.g. its ⌘P print hook),
  // so app shortcuts (⌘O ⌘S ⇧⌘S ⌘P ⌘Z ⇧⌘Z ⌘W, ⌃Tab, Esc in a mode) reach the parent first.
  window.addEventListener("keydown", function (e) {
    var h = host();
    if (h && h.viewerKey(window, e)) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);

  // pdf.js would open a dropped PDF itself (replacing this document); hand file drops to the parent.
  // An image dragged from this page also says "Files": that one stays here. No pointer moves during a drag.
  var own = false;
  window.addEventListener("dragstart", function () { own = true; }, true);
  ["dragend", "pointermove"].forEach(function (type) { window.addEventListener(type, function () { own = false; }, true); });
  function isFiles(e) {
    var t = e.dataTransfer && e.dataTransfer.types;
    return !own && !!t && Array.prototype.indexOf.call(t, "Files") >= 0;
  }
  ["dragenter", "dragover", "dragleave", "drop"].forEach(function (type) {
    window.addEventListener(type, function (e) {
      if (!isFiles(e)) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      var h = host();
      if (h) h.viewerDrag(window, type, e);
    }, true);
  });
})();
