/**
 * copy.js — on the pages that show a review before it is posted, or say that it couldn't be: a button with
 * data-copy="<id>" copies the text of the element with that id (what the preview sent), to keep or to paste elsewhere;
 * with data-copy-item="<n>" as well, only the n-th of its items.
 */
(function () {
  "use strict";
  document.addEventListener("click", function (ev) {
    var button = ev.target.closest && ev.target.closest("[data-copy]");
    if (!button) return;
    var box = document.getElementById(button.getAttribute("data-copy"));
    var label = button.querySelector("span") || button, was = label.textContent;
    if (!box) return;
    // data-copy-item="2": only that one of the review's items, as a review of its own
    var text = box.textContent, only = button.getAttribute("data-copy-item");
    if (only !== null) {
      try {
        var all = JSON.parse(text);
        text = JSON.stringify({ items: [all.items[+only]], summary: "" }, null, 1);
      } catch (e) { return; }
    }
    function said(text) { label.textContent = text; setTimeout(function () { label.textContent = was; }, 2500); }
    function theOldWay() {
      // (through a text box of its own: the text may be in an element that isn't shown)
      var area = document.createElement("textarea"), copied = false;
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.cssText = "position: fixed; top: 0; left: 0; opacity: 0;";
      document.body.appendChild(area);
      area.select();
      try { copied = document.execCommand("copy"); } catch (e) { /* not allowed */ }
      area.remove();
      said(copied ? "Copied" : "Couldn't copy");
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { said("Copied"); }, theOldWay);
    } else { theOldWay(); }
  });
})();
