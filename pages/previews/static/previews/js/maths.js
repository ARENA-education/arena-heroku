/**
 * maths.js — on the pages that show what is about to be posted or committed: the $...$ in a changed line drawn as
 * maths, as it will look on the page, with a tick box to see it as typed.
 *
 * Each such line is kept as typed too, and the tick box swaps the two. If the renderer isn't there, or a line has
 * nothing it can draw, the line stays as typed.
 */
(function () {
  "use strict";
  // The site's other pages draw every $...$ on them as soon as the renderer is there (base.html looks for this
  // name). Here only the copies made below are drawn, so the name is taken away: the rest of the page, and each
  // line as typed, stay text.
  var draw = window.renderMathInElement;
  try { delete window.renderMathInElement; } catch (e) { /* not deletable: emptied below */ }
  if (window.renderMathInElement) window.renderMathInElement = undefined;
  var page = document.querySelector(".review-page");
  var toggle = document.getElementById("review-maths-toggle"), box = document.getElementById("review-maths-typed");
  if (!page || !toggle || !box || typeof draw !== "function") return;
  // (trust is off: no links, images or HTML from a formula; and a formula can't be made huge, or expand for ever)
  var options = {
    delimiters: [{ left: "$$", right: "$$", display: true }, { left: "$", right: "$", display: false }],
    throwOnError: false, strict: "ignore", trust: false, maxExpand: 200, maxSize: 10,
  };
  var drawn = 0;
  function draws(element) {
    try { draw(element, options); } catch (e) { return false; }
    return !!element.querySelector(".katex");
  }
  // A formula that takes several lines ($$ on lines of their own): the page has it whole, as it was and as it will
  // be, beside the lines of text it stands for. If it can't be drawn, those lines stay.
  page.querySelectorAll(".review-diff-prose .review-diff-formula").forEach(function (row) {
    var lines = row.parentNode.querySelectorAll('.review-diff-inblock[data-maths="' + row.getAttribute("data-maths") + '"]');
    if (!draws(row.querySelector(".review-diff-text"))) {
      row.remove();
      lines.forEach(function (line) { line.classList.remove("review-diff-inblock"); });
      return;
    }
    drawn++;
  });
  // A line with its own $...$: drawn in a copy beside it
  page.querySelectorAll(".review-diff-prose .review-diff-line:not(.review-diff-formula):not(.review-diff-inblock) .review-diff-text").forEach(function (typed) {
    if (typed.textContent.indexOf("$") < 0) return;
    var copy = document.createElement("span");
    copy.className = "review-diff-drawn";
    copy.textContent = typed.textContent;
    if (!draws(copy)) return;
    typed.classList.add("review-diff-typed");
    typed.parentNode.appendChild(copy);
    drawn++;
  });
  if (!drawn) return;
  toggle.hidden = false;
  page.classList.add("review-maths-drawn");
  box.addEventListener("change", function () { page.classList.toggle("review-maths-as-typed", box.checked); });
  page.classList.toggle("review-maths-as-typed", box.checked);
})();
