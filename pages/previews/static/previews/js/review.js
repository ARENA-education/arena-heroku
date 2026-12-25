/**
 * review.js — comment on, or suggest edits to, a PR preview page; the comments go to the pull request on GitHub.
 *
 * Loaded on PR-preview pages whose content repo publishes source maps (review_config.enabled). The page's markdown
 * carries a marker before each block (a paragraph, a list, a code block, a dropdown), `<!-- arena-src: <master>#L<a>-L<b>
 * h=<hash> -->`, giving the master-file lines that block came from; a block the converter made (page links, learning
 * objectives, a solution dropdown) has `<!-- arena-src: generated -->`. The markers survive rendering as HTML
 * comments. This script:
 *
 *   1. groups the article's top-level elements by the marker before them (no text matching: the lines are exact);
 *   2. on hover, outlines a group and offers "Comment" / "Suggest edit"; selecting text offers "Comment" on it;
 *   3. keeps what you write as a draft in this browser (localStorage, per PR) and shows it inline as "Pending";
 *   4. shows the PR's review comments from GitHub under the blocks they're about;
 *   5. on "Submit review", sends the draft to the main site (a form POST to review_config.startUrl), which shows
 *      exactly what will be posted, signs you in with GitHub, and posts it (review.py in this folder).
 *
 * A suggestion edits the master file's text (markdown or Python), not the rendered page.
 */
(function () {
  "use strict";

  var configEl = document.getElementById("review-config");
  if (!configEl) return;
  var config;
  try { config = JSON.parse(configEl.textContent); } catch (e) { return; }
  if (!config.enabled) return;

  var basePath = window.ARENA_BASE_PATH || "";
  var MARKER = /^\s*arena-src: (?:(generated)|(infrastructure\/chapters\/[A-Za-z0-9_.\/-]+\.py)#L(\d+)-L(\d+)(?: h=([0-9a-f]+))?)\s*$/;
  var MASTER_PATH = /^infrastructure\/chapters\/([A-Za-z0-9_-][A-Za-z0-9_.-]*\/)*master_[A-Za-z0-9_.-]+\.py$/;  // as review.py's
  var DRAFT_KEY = "arena-review-draft:pr-" + config.pr;
  // An audit on your own machine (audit.py): the preview's edits are the master files of a checkout, as they
  // differ from the pull request's commit. The site reads them from the files and writes them there; only
  // comments are a draft in this browser.
  var audit = config.audit || null;
  var fileItems = [];  // the checkout's edits, as last read
  if (audit) config.patchUrl = "";  // (an audit's patch is the checkout's own diff, from audit.patchUrl)
  var root = document.documentElement;

  // ------------------------------------------------------------------ small helpers
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function fileName(path) { return path.slice(path.lastIndexOf("/") + 1); }
  function linesLabel(a, b) { return a === b ? "line " + a : "lines " + a + "–" + b; }
  function timeAgo(iso) {
    var s = (Date.now() - Date.parse(iso)) / 1000;
    if (!(s >= 0)) return "";
    if (s < 60) return "just now";
    var units = [[60, "minute"], [3600, "hour"], [86400, "day"], [2592000, "month"]];
    for (var i = units.length - 1; i >= 0; i--) {
      if (s >= units[i][0]) {
        var n = Math.floor(s / units[i][0]);
        return n + " " + units[i][1] + (n === 1 ? "" : "s") + " ago";
      }
    }
    return "";
  }
  var ICON = {
    comment: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M1 2.75C1 1.78 1.78 1 2.75 1h10.5c.97 0 1.75.78 1.75 1.75v7.5A1.75 1.75 0 0 1 13.25 12H9.06l-2.57 2.57A1.46 1.46 0 0 1 4 13.54V12H2.75A1.75 1.75 0 0 1 1 10.25Zm1.75-.25a.25.25 0 0 0-.25.25v7.5c0 .14.11.25.25.25h2a.75.75 0 0 1 .75.75v2.19l2.72-2.72a.75.75 0 0 1 .53-.22h4.5a.25.25 0 0 0 .25-.25v-7.5a.25.25 0 0 0-.25-.25Z"/></svg>',
    edit: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M11.01 1.94a1.75 1.75 0 0 1 2.47 0l.58.58c.68.68.68 1.79 0 2.47l-8.09 8.09a1.75 1.75 0 0 1-.8.46l-3.2.8a.75.75 0 0 1-.91-.91l.8-3.2c.08-.3.24-.58.46-.8Zm1.41 1.06a.25.25 0 0 0-.35 0L10.81 4.25l.94.94 1.25-1.25a.25.25 0 0 0 0-.35ZM10.69 6.25l-.94-.94-5.78 5.78a.25.25 0 0 0-.07.12l-.5 1.99 1.99-.5a.25.25 0 0 0 .12-.07Z"/></svg>',
  };

  // ------------------------------------------------------------------ the draft (this browser only)
  // The draft is whatever is in this browser's storage, which any page of the preview origin can write (and
  // "Restore" takes pasted text): only items that look like ours are kept, so that a broken one can't stop the page.
  function cleanDraft(d) {
    var out = { items: [], summary: "", submittedAt: null };
    if (!d || typeof d !== "object" || !Array.isArray(d.items)) return out;
    if (typeof d.summary === "string") out.summary = d.summary;
    if (typeof d.submittedAt === "string" || typeof d.submittedAt === "number") out.submittedAt = d.submittedAt;
    if (typeof d.sent === "string") out.sent = d.sent;  // (the overall comment, as it was last submitted)
    var seen = {};
    d.items.forEach(function (i) {
      if (!i || typeof i !== "object" || (i.kind !== "comment" && i.kind !== "suggestion")) return;
      if (typeof i.path !== "string" || !MASTER_PATH.test(i.path)) return;
      if (!(Number.isInteger(i.start) && Number.isInteger(i.end) && 1 <= i.start && i.start <= i.end)) return;
      var ok = ["body", "quote", "line", "under", "replacement", "original", "hash", "cellType"].every(function (k) {
        return i[k] == null || typeof i[k] === "string";
      });
      if (!ok) return;
      if (typeof i.id !== "string" || !/^[a-z0-9]{1,24}$/.test(i.id) || seen[i.id]) i.id = newId();
      // (what marks an edit as read from a checkout's files, in an audit, is never part of a kept or pasted draft)
      delete i.file; delete i.raw; delete i.op;
      seen[i.id] = 1;
      out.items.push(i);
    });
    return out;
  }
  function newId() { return Math.random().toString(36).slice(2, 10) + Date.now().toString(36); }
  function loadDraft() {
    var d = cleanDraft(null);
    try {
      d = cleanDraft(JSON.parse(localStorage.getItem(DRAFT_KEY) || "null"));
    } catch (e) { /* corrupt: start again */ }
    // In an audit: the comments kept in the browser, with the edits last read from the checkout's files
    if (audit) d.items = d.items.filter(function (i) { return i.kind === "comment"; }).concat(fileItems);
    return d;
  }
  // What goes in this browser's storage: the draft, without the edits that are a checkout's files
  function stored() {
    if (!audit) return JSON.stringify(draft, kept);
    return JSON.stringify({
      items: draft.items.filter(function (i) { return !i.file; }), summary: draft.summary, submittedAt: draft.submittedAt,
    }, kept);
  }
  // (what showing an edit works out about it, against the page as it is now, is this tab's: see placeItem)
  function kept(key, value) { return key === "merge" || key === "applied" ? undefined : value; }
  var lastSaved = null;  // the draft as this tab last wrote (or read) it
  var draft = loadDraft();
  try { lastSaved = localStorage.getItem(DRAFT_KEY); } catch (e) { /* storage off */ }
  var cantKeep = false;  // storage is full or off, and that has been said
  function persist() {
    var text = stored();
    if (text === lastSaved) return;
    lastSaved = text;
    try {
      localStorage.setItem(DRAFT_KEY, text);
      if (localStorage.getItem(DRAFT_KEY) !== text) throw new Error("not kept");  // (base.html's stand-in keeps nothing, silently)
    } catch (e) {
      if (!cantKeep) toast("This browser can't keep your review (its storage is full or off): it is gone when you leave this page. " +
        "Use \u201cCopy my edits\u201d, in the Review panel, to keep it.");
      cantKeep = true;
    }
  }
  function saveDraft() {
    persist();
    renderBar();
  }

  // ------------------------------------------------------------------ an audit: the checkout's edits
  var auditState = { items: [], problems: [], others: [], version: null };
  var auditDown = false;   // the site on this machine isn't answering
  var auditAsked = 0, auditTaken = 0;  // answers are taken in the order they were asked for
  function takeAudit(state, asked) {
    if (!state || state.same || !state.version) return;
    if (asked) {
      if (asked < auditTaken) return;
      auditTaken = asked;
    }
    var flipped = {};
    draft.items.forEach(function (i) { if (i.file && i.showOriginal) flipped[i.id] = true; });
    auditState = state;
    fileItems = (state.items || []).map(function (i) {
      i.file = true;
      if (flipped[i.id]) i.showOriginal = true;
      return i;
    });
    draft.items = draft.items.filter(function (i) { return !i.file; }).concat(fileItems);
    renderCards();
  }
  // Ask the site to change a file of the checkout. Its answer is the checkout's edits as they are afterwards;
  // a refusal (the file isn't as this page took it to be) comes with them too, and says why.
  function auditPost(body) {
    var asked = ++auditAsked, text = JSON.stringify(body);
    return fetch(audit.url, {
      method: "POST", cache: "no-store",
      keepalive: text.length < 2e4,  // (it is sent even if the page is being left; browsers refuse this for long ones)
      headers: { "Content-Type": "application/json", "X-Audit-Token": audit.token },
      body: text,
    }).then(function (r) {
      return r.text().then(function (text) {
        var said = null;
        try { said = JSON.parse(text); } catch (e) { /* a refusal in plain words */ }
        if (said) takeAudit(said, asked);
        if (!r.ok) throw new Error((said && said.error) || text || "HTTP " + r.status);
        return null;  // (taken already)
      });
    }, function () { throw new Error("The site on this machine isn't answering: is the audit still running?"); });
  }
  var auditPolling = false;
  function pollAudit() {
    if (auditPolling || document.hidden) return;
    auditPolling = true;
    var asked = ++auditAsked;
    fetch(audit.url + "?v=" + encodeURIComponent(auditState.version || ""), { cache: "no-store" })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (state) {
        if (auditDown) { auditDown = false; renderBar(); }
        takeAudit(state, asked);
      })
      .catch(function () { if (!auditDown) { auditDown = true; renderBar(); } })
      .then(function () { auditPolling = false; });
  }

  // ------------------------------------------------------------------ cells: the article's blocks, by master cell
  var cells = [];        // [{path, start, end, els: [Element]}]
  var threads = null;    // the PR's comments, once fetched: {threads, outdated}
  var article = null;

  function currentArticle() {
    var area = document.getElementById("content-area");
    if (!area) return null;
    // In the diff view the PR's column holds the article; main's column is not ours to annotate.
    var all = area.querySelectorAll("article.markdown-content");
    for (var i = 0; i < all.length; i++) if (!all[i].closest(".diff-col-base")) return all[i];
    return null;
  }

  function markerOf(node) {
    var m = node.nodeType === 8 && MARKER.exec(node.nodeValue);
    if (!m) return null;
    return m[1] ? { generated: true } : { path: m[2], start: +m[3], end: +m[4], hash: m[5] || null };
  }
  function innerMarkers(elem) {
    var found = [];
    var walker = document.createTreeWalker(elem, NodeFilter.SHOW_COMMENT);
    for (var n = walker.nextNode(); n; n = walker.nextNode()) {
      var m = markerOf(n);
      if (m) found.push(m);
    }
    return found;
  }

  // The master files' text, by path, once fetched: to tell which lines each block of the page came from.
  var masters = {};
  var masterFetches = {};
  function fetchMaster(path) {
    if (!masterFetches[path]) {
      masterFetches[path] = fetch(basePath + "/api/review/master/?" + new URLSearchParams({ path: path }), { credentials: "same-origin" })
        .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
        .then(function (d) { masters[path] = d.lines; });
      masterFetches[path].catch(function () { delete masterFetches[path]; });
    }
    return masterFetches[path];
  }

  function scan(art) {
    var found = [];
    var current = null;
    var byKey = {};
    function cellFor(m) {
      var key = m.path + "#" + m.start;
      if (!byKey[key]) {
        byKey[key] = { path: m.path, start: m.start, end: m.end, hash: m.hash, els: [] };
        found.push(byKey[key]);
      }
      return byKey[key];
    }
    // Each marker starts a unit, which holds the elements up to the next marker; a generated block's elements
    // belong to no unit (nothing in the master to edit)
    Array.prototype.forEach.call(art.childNodes, function (node) {
      var m = markerOf(node);
      if (m) { current = m.generated ? null : cellFor(m); return; }
      // (diff-from-main: a block of main's that this PR removes, shown at its place by the one-column diff)
      if (node.nodeType !== 1 || node.classList.contains("rv-card") || node.classList.contains("rv-toolbar") ||
          node.classList.contains("diff-spacer") || node.classList.contains("diff-from-main")) return;
      // Markers go between a page's top-level elements. One inside an element means the page's HTML isn't nested
      // as its markers assume (an element left open took in what follows): that element has parts of several
      // blocks in it, so it belongs to none; what follows it belongs to the last marker inside it.
      var inner = innerMarkers(node);
      if (inner.length) {
        var last = inner[inner.length - 1];
        current = last.generated ? null : cellFor(last);
        return;
      }
      if (current) current.els.push(node);
    });
    cells = found.filter(function (c) { return c.els.length; });
    art.querySelectorAll("[data-rv-cell]").forEach(function (e) { e.removeAttribute("data-rv-cell"); });
    cells.forEach(function (c, i) { c.els.forEach(function (e) { e.setAttribute("data-rv-cell", i); }); });
    // Fetch the master files this page needs, to find drafted edits' lines again after the PR moves
    var missing = found.map(function (c) { return c.path; }).filter(function (p, i, a) { return !masters[p] && a.indexOf(p) === i; });
    if (missing.length) {
      Promise.all(missing.map(fetchMaster)).then(function () {
        if (article === art) { scan(art); renderCards(); }
      }).catch(function () { /* edits stay where they were saved */ });
    }
  }

  function lastEl(cell) {
    // Cards go after the cell's last block, and after any cards already there.
    var anchor = cell.els[cell.els.length - 1];
    while (anchor.nextElementSibling && anchor.nextElementSibling.classList.contains("rv-card")) {
      anchor = anchor.nextElementSibling;
    }
    return anchor;
  }
  function insertAfterCell(cell, card) {
    var anchor = lastEl(cell);
    anchor.parentNode.insertBefore(card, anchor.nextSibling);
  }
  function cellAt(path, line) {
    for (var i = 0; i < cells.length; i++) {
      var c = cells[i];
      if (c.path === path && c.start <= line && line <= c.end) return c;
    }
    return null;
  }

  // Two exercises' difficulty boxes are the same text. An item on a block with a copy is known by the heading above
  // the block too (item.under): it never goes to a copy under another one.
  function headingAbove(lines, start) {
    for (var i = start - 2; i >= 0; i--) if (lines[i].slice(0, 2) === "##") return lines[i];
    return "";
  }
  function hasCopies(cell) {
    var lines = masters[cell.path] || [], text = "\n" + lines.slice(cell.start - 1, cell.end).join("\n") + "\n";
    return ("\n" + lines.join("\n") + "\n").split(text).length > 2;
  }
  function isUnder(item, start) {
    var lines = masters[item.path];
    return !item.under || (lines ? headingAbove(lines, start) === item.under : start === item.start);
  }

  // ------------------------------------------------------------------ hover toolbar
  var toolbar = el("div", "rv-toolbar");
  toolbar.setAttribute("role", "toolbar");
  var btnComment = el("button", "rv-tool");
  btnComment.type = "button";
  btnComment.innerHTML = ICON.comment + "<span>Comment</span>";
  btnComment.title = "Comment on this part (it goes to the pull request)";
  var btnEdit = el("button", "rv-tool");
  btnEdit.type = "button";
  btnEdit.innerHTML = ICON.edit + "<span>Edit</span>";
  btnEdit.title = "Edit the master file's text for this part; you can commit it to the pull request, or submit it as a suggestion";
  toolbar.appendChild(btnComment);
  toolbar.appendChild(btnEdit);
  var hovered = null;

  function setHover(cell) {
    stay();
    if (hovered === cell) return;
    if (hovered) hovered.els.forEach(function (e) { e.classList.remove("rv-hover"); });
    hovered = cell;
    if (!cell) { toolbar.classList.remove("rv-visible"); return; }
    cell.els.forEach(function (e) { e.classList.add("rv-hover"); });
    placeToolbar(cell);
  }
  function placeToolbar(cell) {
    if (!article) return;
    if (toolbar.parentNode !== article) article.appendChild(toolbar);
    // Sits on the top edge of the block, at its right, in the gap above it rather than over its text. The edge is
    // that of the first element with any height: a display equation's block starts with an empty paragraph, some
    // pixels above the equation, and a toolbar hung from that can't be reached from the equation.
    var first = cell.els[0];
    for (var i = 0; i < cell.els.length; i++) {
      if (cell.els[i].offsetHeight) { first = cell.els[i]; break; }
    }
    toolbar.style.top = Math.max(0, first.offsetTop) + "px";
    toolbar.classList.add("rv-visible");
  }
  // The pointer over nothing of a block (a margin, the strip between a block and its toolbar): the toolbar stays a
  // moment, so that it can be reached across it
  var leaving = null;
  function stay() {
    if (leaving) { clearTimeout(leaving); leaving = null; }
  }
  function leaveSoon() {
    if (leaving || !hovered) return;
    leaving = setTimeout(function () { leaving = null; setHover(null); }, 350);
  }

  document.addEventListener("mouseover", function (ev) {
    if (!article) return;
    if (toolbar.contains(ev.target)) { stay(); return; }
    if (selBubble.classList.contains("rv-visible")) return;
    var block = ev.target.closest && ev.target.closest("[data-rv-cell]");
    // (a block that one of your edits removes is changed from that edit's card, not edited again)
    if (block && article.contains(block) && !ev.target.closest(".rv-card") && !block.classList.contains("rv-removed")) {
      setHover(cells[+block.getAttribute("data-rv-cell")] || null);
    } else if (!ev.target.closest || (!ev.target.closest(".rv-toolbar") && !ev.target.closest(".rv-card"))) {
      leaveSoon();
    }
  });
  btnComment.addEventListener("click", function () { if (hovered) openComposer(hovered, "comment", ""); });
  btnEdit.addEventListener("click", function () {
    var cell = hovered;
    if (!cell) return;
    // (a block shown as it was, with an edit of yours: that edit opens, not a second one of the same lines)
    openComposer(cell, "suggestion", "", draft.items.find(function (i) {
      return i.kind === "suggestion" && !i.raw && (i.file ? fileCell(i) : placeItem(i)) === cell && !i.applied && !i.partial &&
        (!i.conflict || i.merge);
    }));
  });

  // ------------------------------------------------------------------ comment on a selection
  var selBubble = el("button", "rv-selection-bubble");
  selBubble.type = "button";
  selBubble.innerHTML = ICON.comment + "<span>Comment</span>";
  selBubble.title = "Comment on the selected text";
  var selection = null;
  document.body.appendChild(selBubble);

  // The selection as text. A formula's own text is its symbols one by one, twice over: its TeX is quoted instead.
  function selectedText(sel) {
    var range = sel.getRangeAt(0).cloneRange();
    var formulaAt = function (n) { return (n.nodeType === 1 ? n : n.parentElement).closest(".katex"); };
    var first = formulaAt(range.startContainer), last = formulaAt(range.endContainer);
    if (first) range.setStartBefore(first);  // (a formula is quoted whole)
    if (last) range.setEndAfter(last);
    var part = range.cloneContents();
    if (!part.querySelector(".katex")) return sel.toString().trim();
    // (what the browser leaves out of a selection's text by itself: main's side of the diff, hidden blocks, buttons)
    part.querySelectorAll(".diff-gone, .diff-from-main, .diff-hidden, .rv-replaced, .rv-card, .rv-toolbar, button, svg")
      .forEach(function (e) { e.remove(); });
    part.querySelectorAll(".katex annotation").forEach(function (tex) { tex.closest(".katex").replaceWith("$" + tex.textContent.trim() + "$"); });
    return part.textContent.replace(/[^\S\n]+/g, " ").trim();
  }
  document.addEventListener("mouseup", function (ev) {
    if (selBubble.contains(ev.target)) return;
    setTimeout(function () {
      var sel = window.getSelection();
      var text = sel && !sel.isCollapsed ? selectedText(sel) : "";
      var block = text && sel.anchorNode && (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement);
      block = block && block.closest("[data-rv-cell]");
      if (!text || !block || !article || !article.contains(block) || (ev.target.closest && ev.target.closest(".rv-card"))) {
        selBubble.classList.remove("rv-visible");
        selection = null;
        return;
      }
      selection = { cell: cells[+block.getAttribute("data-rv-cell")], text: text.slice(0, 2000) };
      // ...and the whole line it begins on: a name can be on many lines of a code block
      var range = sel.getRangeAt(0), before = document.createRange(), all = block.textContent;
      before.selectNodeContents(block);
      before.setEnd(range.startContainer, range.startOffset);
      var at = before.toString().length + range.toString().search(/\S/);
      selection.line = all.slice(all.lastIndexOf("\n", at) + 1).split("\n")[0].slice(0, 2000);
      var rect = sel.getRangeAt(0).getBoundingClientRect();
      selBubble.style.top = (window.scrollY + Math.max(rect.top - 40, 8)) + "px";  // (in sight, wherever the selection starts)
      selBubble.style.left = (window.scrollX + rect.left + rect.width / 2) + "px";
      selBubble.classList.add("rv-visible");
      setHover(null);
    }, 0);
  });
  selBubble.addEventListener("click", function () {
    if (!selection || !selection.cell) return;
    selBubble.classList.remove("rv-visible");
    window.getSelection().removeAllRanges();  // (first: in Safari it takes the caret out of the box)
    openComposer(selection.cell, "comment", selection.text, null, selection.line);
  });

  // ------------------------------------------------------------------ the composer
  var sourceCache = {};
  function fetchSource(cell) {
    var key = cell.path + "#" + cell.start + "-" + cell.end;
    if (!sourceCache[key]) {
      var url = basePath + "/api/review/source/?" + new URLSearchParams({ path: cell.path, start: cell.start, end: cell.end, hash: cell.hash || "" });
      sourceCache[key] = fetch(url, { credentials: "same-origin" }).then(function (r) {
        return r.text().then(function (text) {
          var j = null;
          try { j = JSON.parse(text); } catch (e) { /* an error page, not an answer */ }
          if (!r.ok || !j) {
            var err = new Error((j && j.error) || "the site answered with an error page, HTTP " + r.status);
            err.stale = !!(j && j.stale);
            throw err;
          }
          return j;
        });
      });
      sourceCache[key].catch(function () { delete sourceCache[key]; });
    }
    return sourceCache[key];
  }

  // A block's lines, from the master file the page has already fetched: what the site's /api/review/source/ gives
  // as "lines" (review.py's cell_content_range and cell_type_at), without asking it. {stale: true} if the lines
  // the page's marker names aren't the block any more: the page is older than the preview's master file.
  var STALE = "This page is older than the pull request's preview, which has been rebuilt since it was loaded: " +
    "these aren't this part's lines any more.";
  var WRAPPER_LINES = {};  // a markdown cell's wrapper lines, which aren't its text
  ["r'''", "'''", 'r"""', '"""'].forEach(function (w) { WRAPPER_LINES[w] = 1; });
  function localSource(cell) {
    var lines = masters[cell.path];
    if (!lines) return null;
    if (cell.hash && sha1(lines.slice(cell.start - 1, cell.end).join("\n")).slice(0, cell.hash.length) !== cell.hash) return { stale: true };
    var a = Math.max(cell.start, 1), b = Math.min(cell.end, lines.length);
    function edge(line) { var t = line.trim(); return !t || WRAPPER_LINES[t] === 1; }
    while (a <= b && edge(lines[a - 1])) a++;
    while (b >= a && edge(lines[b - 1])) b--;
    if (a > b) return null;
    var type = "markdown";
    for (var i = Math.min(a, lines.length) - 1; i >= 0; i--) {
      if (lines[i].indexOf("# ! CELL TYPE: ") === 0) { type = lines[i].slice(15).trim(); break; }
    }
    return { local: true, lines: lines.slice(a - 1, b), merged_start: a, merged_end: b, cell_type: type, anchored: false, in_diff: false, hunks: [] };
  }
  // SHA-1 of a string's UTF-8 bytes, in hex (the hash a page's marker gives for its block: review.py's block_hash)
  function sha1(text) {
    var bytes = new TextEncoder().encode(text), n = bytes.length;
    var words = new Uint32Array(((n + 8 >> 6) + 1) * 16);
    for (var i = 0; i < n; i++) words[i >> 2] |= bytes[i] << (24 - (i % 4) * 8);
    words[n >> 2] |= 0x80 << (24 - (n % 4) * 8);
    words[words.length - 2] = Math.floor(n / 0x20000000);
    words[words.length - 1] = (n << 3) >>> 0;
    var h = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0], w = new Uint32Array(80);
    for (var at = 0; at < words.length; at += 16) {
      var a = h[0], b = h[1], c = h[2], d = h[3], e = h[4];
      for (var t = 0; t < 80; t++) {
        if (t < 16) w[t] = words[at + t];
        else { var x = w[t - 3] ^ w[t - 8] ^ w[t - 14] ^ w[t - 16]; w[t] = (x << 1) | (x >>> 31); }
        var f = t < 20 ? ((b & c) | (~b & d)) + 0x5A827999 : t < 40 ? (b ^ c ^ d) + 0x6ED9EBA1
          : t < 60 ? ((b & c) | (b & d) | (c & d)) + 0x8F1BBCDC : (b ^ c ^ d) + 0xCA62C1D6;
        var sum = (((a << 5) | (a >>> 27)) + f + e + w[t]) | 0;
        e = d; d = c; c = (b << 30) | (b >>> 2); b = a; a = sum;
      }
      h[0] = (h[0] + a) | 0; h[1] = (h[1] + b) | 0; h[2] = (h[2] + c) | 0; h[3] = (h[3] + d) | 0; h[4] = (h[4] + e) | 0;
    }
    return h.map(function (v) { return ("00000000" + (v >>> 0).toString(16)).slice(-8); }).join("");
  }
  window.arenaReviewSha1 = sha1;

  // The lines an edit puts in place of its block's: none, if its text is empty (as review.py's new_lines)
  function newLines(text) { return text === "" ? [] : text.split("\n"); }
  // The same span as review.py's changed_span: old[a:b] -> new[c:d], common ends left out.
  function changedSpan(oldL, newL) {
    var p = 0;
    while (p < oldL.length && p < newL.length && oldL[p] === newL[p]) p++;
    var q = 0;
    while (q < oldL.length - p && q < newL.length - p && oldL[oldL.length - 1 - q] === newL[newL.length - 1 - q]) q++;
    var a = p, b = oldL.length - q;
    if (a === b) { if (a > 0) a--; else if (b < oldL.length) b++; }
    return [a, b];
  }
  function inOneHunk(hunks, first, last) {
    return (hunks || []).some(function (h) { return h[0] <= first && last <= h[1]; });
  }

  // state: "loading" | "unchanged" | "good" | "warn"
  function whereChip(kind, state) {
    var chip = el("span", "rv-chip");
    var text = {
      loading: "Checking the PR's diff…",
      unknown: "Couldn't check the PR's diff: it is placed when you submit",
      unchanged: "Edit the text below",
      good: kind === "suggestion" ? "✓ One-click suggestion" : "✓ Line comment on the PR",
      warn: kind === "suggestion" ? "Outside the PR's diff: posted as a change to apply by hand" : "Outside the PR's diff: posted as a file comment",
    }[state];
    chip.textContent = text;
    if (state === "good") {
      chip.classList.add("rv-chip-good");
      chip.title = kind === "suggestion"
        ? "The lines you've changed are in the PR's diff, so the author gets a “Commit suggestion” button"
        : "Part of this is in the PR's diff, so GitHub attaches the comment to those lines";
    } else if (state === "warn") {
      chip.classList.add("rv-chip-warn");
      chip.title = "GitHub only allows line comments and one-click suggestions on lines the PR changes (green line numbers)";
    }
    return chip;
  }

  // An edit's composer takes the place of the block it edits (editor.js). While it is open the block is hidden,
  // and so are the cards that show an earlier version of the same edit.
  var editing = null;  // {cell, card, item}
  function hideEdited() {
    root.classList.toggle("rv-editing-open", !!editing && !!article && article.contains(editing.card));
    if (!editing) return;
    if (!article || !article.contains(editing.card)) { editing = null; return; }
    editing.cell.els.forEach(function (e) { e.classList.add("rv-editing"); });
    var n = editing.cell.els[editing.cell.els.length - 1].nextElementSibling;
    for (; n && n.classList.contains("rv-card"); n = n.nextElementSibling) {
      if (n === editing.card) continue;
      if (n.classList.contains("rv-edited") || (editing.item && n.getAttribute("data-rv-item") === editing.item.id)) {
        n.classList.add("rv-editing");
      }
    }
  }
  function stopEditing() {
    document.querySelectorAll(".rv-editing").forEach(function (e) { e.classList.remove("rv-editing"); });
    root.classList.remove("rv-editing-open");
    editing = openBox = null;
  }

  // What is typed in the open box is in no draft yet. Another box, Escape and Submit wait until it is added or
  // cancelled; if the page goes from under it (another page, the diff's boxes, Back, a reload), it is added as it is.
  var openBox = null;  // {card, unsaved(), submit(), close()}
  function boxHasText() {
    if (!openBox || !openBox.unsaved()) return false;
    openBox.card.scrollIntoView({ block: "nearest", behavior: "smooth" });
    toast("You have a box open with text in it. Add it to your review, or cancel it, first.");
    return true;
  }
  function keepBox() { if (openBox && openBox.unsaved()) openBox.submit(); }
  window.addEventListener("pagehide", keepBox);  // (Safari on an iPhone has no beforeunload)

  function openComposer(cell, kind, quote, existing, line) {
    setHover(null);
    if (boxHasText()) return;
    if (openBox) openBox.close();
    if (existing) article.querySelectorAll('[data-rv-item="' + existing.id + '"]').forEach(function (c) { c.remove(); });
    var inPlace = kind === "suggestion";
    var card = el("div", "rv-card rv-composer" + (inPlace ? " rv-inplace" : ""));
    var head = el("div", "rv-card-head");
    var title = el("span", "rv-card-title",
      (kind === "suggestion" ? "Edit " : "Comment on ") + fileName(cell.path));
    var where = el("span", "rv-card-where", "loading lines…");
    head.appendChild(title);
    head.appendChild(where);
    var tabEdit = null, tabChanges = null, undoPr = null;
    if (inPlace) {
      var tabs = el("span", "rv-ed-tabs");
      tabEdit = el("button", "rv-ed-tab", "Edit");
      tabChanges = el("button", "rv-ed-tab", "Changes");
      tabEdit.type = tabChanges.type = "button";
      tabEdit.setAttribute("aria-pressed", "true");
      tabChanges.setAttribute("aria-pressed", "false");
      tabChanges.title = "Only what you have changed, with the lines you removed";
      tabs.appendChild(tabEdit);
      tabs.appendChild(tabChanges);
      head.appendChild(tabs);
      // Shown once it's known that the pull request changes lines here
      undoPr = el("button", "rv-ed-tab rv-ed-undo-pr", "↶ Undo the PR's change");
      undoPr.type = "button";
      undoPr.hidden = true;
      undoPr.title = "Fills in this part as it was before the pull request. Change it further if you like, then add " +
        "it to your review: it is posted like any other edit.";
      head.appendChild(undoPr);
    }
    var chipSlot = el("span", "rv-chip-slot");
    chipSlot.appendChild(whereChip(kind, "loading"));
    head.appendChild(chipSlot);
    card.appendChild(head);

    var quoteBox = null;
    if (quote) {
      quoteBox = el("blockquote", "rv-quote", quote);
      var unquote = el("button", "rv-link", "remove quote");
      unquote.type = "button";
      unquote.addEventListener("click", function () { quoteBox.remove(); quoteBox = null; quote = ""; });
      quoteBox.appendChild(unquote);
      card.appendChild(quoteBox);
    }

    var ed = null, slot = null, changes = null, opened = null;
    if (inPlace) {
      slot = el("div", "rv-ed-slot");
      slot.appendChild(el("div", "rv-ed-loading", "Loading the PR's text for these lines…"));
      changes = el("div", "rv-ed-changes");
      changes.style.display = "none";
      card.appendChild(slot);
      card.appendChild(changes);
      var legend = el("div", "rv-ed-legend");
      legend.innerHTML = '<span><i class="rv-ed-key-pr"></i>lines this PR changes: an edit there is a one-click suggestion</span>' +
        '<span><i class="rv-ed-key-mine"></i>your changes</span>' +
        '<span><i class="rv-ed-key-gone"></i>lines you removed (click the number beside it to see them)</span>';
      card.appendChild(legend);
    }
    // In place, the header and these stay in sight while a long block scrolls past
    var foot = el("div", inPlace ? "rv-composer-foot" : "rv-composer-rest");
    var body = el("textarea", "rv-body");
    body.placeholder = inPlace ? "Why (optional): explain the change, if it needs it" : "Leave a comment";
    body.rows = inPlace ? 1 : 3;
    var error = el("div", "rv-error");
    var actions = el("div", "rv-actions");
    var hint = el("span", "rv-hint", "⌘/Ctrl + Enter to add");
    var cancel = el("button", "rv-btn", "Cancel");
    cancel.type = "button";
    var toFile = !!audit && inPlace;  // an edit in an audit is saved to the checkout's file
    var add = el("button", "rv-btn rv-btn-primary", toFile ? "Save to file" : existing ? "Update" : "Add to review");
    add.type = "button";
    add.title = "⌘/Ctrl + Enter";
    if (toFile) {  // (a file has nowhere to keep a reason)
      body.hidden = true;
      add.title = "Writes this part into the master file in your checkout (" + audit.worktree + ") · ⌘/Ctrl + Enter";
    }
    if (!inPlace) actions.appendChild(hint);
    actions.appendChild(cancel);
    actions.appendChild(add);
    if (inPlace) {  // one row: the reason, then the buttons
      var row = el("div", "rv-composer-row");
      row.appendChild(body);
      row.appendChild(actions);
      foot.appendChild(error);
      foot.appendChild(row);
    } else {
      foot.appendChild(body);
      foot.appendChild(error);
      foot.appendChild(actions);
    }
    card.appendChild(foot);

    var before = existing && existing.body || "";
    body.value = before;
    openBox = {
      card: card, submit: submit, close: close,
      unsaved: function () { return body.value.trim() !== before.trim() || !!ed && ed.getValue() !== opened; },
    };
    if (inPlace) {
      cell.els[0].parentNode.insertBefore(card, cell.els[0]);
      editing = { cell: cell, card: card, item: existing || null };
      hideEdited();
      // (from a pending card, which is under the block: bring the top of the editor into view)
      if (existing) card.scrollIntoView({ block: "start", behavior: "instant" });
    } else {
      insertAfterCell(cell, card);
      body.focus({ preventScroll: true });
      card.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }

    var original = null, source = null;
    function setChip(state) { chipSlot.innerHTML = ""; chipSlot.appendChild(whereChip(kind, state)); }
    function update() {
      if (!source) return;
      var known = !source.local && !source.unchecked;  // (where the lines are in the pull request's diff)
      if (!inPlace) { setChip(source.local ? "loading" : source.unchecked ? "unknown" : source.anchored && source.in_diff ? "good" : "warn"); return; }
      if (!ed) return;
      var oldL = source.lines, newL = newLines(ed.getValue().replace(/\s+$/, ""));
      var base = source.head_start || source.merged_start;
      if (newL.join("\n") === oldL.join("\n").replace(/\s+$/, "")) { setChip("unchanged"); }
      else if (!known) { setChip(source.local ? "loading" : "unknown"); }
      else {
        var span = changedSpan(oldL, newL);
        setChip(source.anchored && inOneHunk(source.hunks, base + span[0], base + span[1] - 1) ? "good" : "warn");
      }
      var c = ed.counts(), n = c.added + c.changed + c.removed;
      tabChanges.textContent = n ? "Changes (" + n + ")" : "Changes";
    }
    function show(which) {
      if (!ed) return;
      var diff = which === "changes";
      tabEdit.setAttribute("aria-pressed", String(!diff));
      tabChanges.setAttribute("aria-pressed", String(diff));
      ed.root.style.display = diff ? "none" : "";
      changes.style.display = diff ? "" : "none";
      changes.innerHTML = "";
      if (diff) {
        var c = ed.counts();
        if (c.added + c.changed + c.removed === 0) {
          changes.appendChild(el("div", "rv-ed rv-ed-view rv-ed-unchanged", "You haven't changed anything yet."));
        } else {
          var only = window.arenaReviewEditor.diffView({
            original: original, text: ed.getValue(), mode: source.cell_type === "code" ? "python" : "markdown",
            firstLine: source.head_start || source.merged_start,
          });
          only.classList.add("rv-ed-folded");
          changes.appendChild(only);
        }
      } else { ed.focus(); }
      // (Changes is far shorter than a long block's editor: its top may now be off the top of the window)
      if (card.getBoundingClientRect().top < 0) card.scrollIntoView({ block: "start", behavior: "instant" });
    }
    function reveal() {
      if (!ed) return;
      ed.revealCaret(head.getBoundingClientRect().bottom, window.innerHeight - foot.getBoundingClientRect().top);
    }
    // "Undo the PR's change": the text of this part before the pull request goes into the editor, as an edit of yours
    function undoThePr() {
      if (!ed) return;
      var label = undoPr.textContent;
      undoPr.disabled = true;
      undoPr.textContent = "Looking it up…";
      var url = basePath + "/api/review/before/?" + new URLSearchParams({ path: cell.path, start: cell.start, end: cell.end, hash: cell.hash || "" });
      fetch(url, { credentials: "same-origin" }).then(function (r) {
        return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "HTTP " + r.status); return j; });
      }).then(function (before) {
        if (!document.contains(card)) return;
        if (before.unchanged) { toast("The pull request doesn't change this part, so there is nothing to undo here."); return; }
        if (before.reason) { toast("This can't be undone in one go: " + before.reason + ". Edit it by hand."); return; }
        show("edit");
        ed.replaceAll(before.lines.join("\n"));
        if (before.new) toast("This part is new in the pull request, so undoing it removes it. Add it to your review to suggest that.");
      }).catch(function (err) {
        toast("Couldn't look up what was here before the pull request (" + err.message + "). Try again in a moment.");
      }).then(function () { undoPr.disabled = false; undoPr.textContent = label; });
    }
    if (inPlace) {
      undoPr.addEventListener("click", undoThePr);
      tabEdit.addEventListener("click", function () { show("edit"); });
      tabChanges.addEventListener("click", function () { show("changes"); });
      card.addEventListener("keyup", reveal);
      card.addEventListener("input", reveal);
    }
    // The block's text is on the page already (the master file's lines, fetched when the page loaded), so the
    // editor opens on it at once. What the site adds a moment later is where those lines are in the pull
    // request: for the chip, the shading of the PR's own lines, and the line numbers of the PR's file.
    var started = false;
    function start(src) {
      started = true;
      source = src;
      var base = src.head_start || src.merged_start;
      where.textContent = linesLabel(base, src.head_end || src.merged_end);
      where.title = cell.path;
      original = src.lines.join("\n");
      if (inPlace) {
        if (!window.arenaReviewEditor) throw new Error("the editor didn't load: reload the page");
        // A conflict starts from the PR's current text (saving re-anchors the edit to it), with the earlier version
        // above to copy from
        var fromCurrent = existing && existing.conflict;
        var code = src.cell_type === "code";
        // ...merged with the edit (merge.js): where both changed the same lines, a conflict to settle in the editor
        var merging = fromCurrent && existing.kind === "suggestion" && existing.original != null && existing.replacement != null &&
          window.arenaReviewMerge ? window.arenaReviewMerge.merge(existing.original, existing.replacement.replace(/\s+$/, ""), original, !code) : null;
        ed = window.arenaReviewEditor.create({
          merge: !!merging,
          text: merging ? merging.text : existing && existing.replacement != null && !fromCurrent ? existing.replacement : original,
          original: original,
          mode: code ? "python" : "markdown",
          // Prose (long lines) wraps; code scrolls sideways
          wrap: !code && src.lines.some(function (l) { return l.length > 90; }),
          firstLine: base,
          // (of `source` as it is when asked: the pull request's diff arrives after the editor has opened)
          isPrLine: function (k) {
            var first = source.head_start || source.merged_start;
            return !!source.anchored && inOneHunk(source.hunks, first + k, first + k);
          },
          // (after each repaint, which in a very long block waits for a pause in the typing: the caret is
          // looked for among the lines as painted)
          onChange: function () { update(); reveal(); },
        });
        opened = ed.getValue();
        slot.innerHTML = "";
        slot.appendChild(ed.root);
        undoPr.hidden = !(src.anchored && src.in_diff);
        if (fromCurrent) {
          var earlier = el("div", "rv-earlier");
          var earlierHead = el("div", "rv-earlier-head");
          earlierHead.appendChild(el("span", null, merging
            ? (merging.conflicts ? "The pull request changed the same lines as your edit in " + merging.conflicts +
                (merging.conflicts === 1 ? " place" : " places") + ", marked below: take a side for each, or rewrite it. "
              : "Your edit, merged into the part as the pull request has it now. ") + "Your edit as you made it:"
            : "Your earlier version (made before the pull request changed this part):"));
          var useIt = el("button", "rv-link", "Use my earlier version");
          useIt.type = "button";
          useIt.addEventListener("click", function () { show("edit"); ed.setValue(existing.replacement); ed.focus(); });
          earlierHead.appendChild(useIt);
          earlier.appendChild(earlierHead);
          earlier.appendChild(el("pre", "rv-suggestion", existing.replacement));
          card.insertBefore(earlier, slot);
        }
        ed.focus();
      }
      update();
    }
    // This page was loaded before the preview was last rebuilt: its blocks' line numbers are the older build's
    function outOfDate(message) {
      where.textContent = linesLabel(cell.start, cell.end);
      chipSlot.innerHTML = "";
      error.textContent = message + " ";
      var reload = el("button", "rv-link", "Reload the page");
      reload.type = "button";
      reload.addEventListener("click", function () { location.reload(); });
      error.appendChild(reload);
      add.disabled = true;  // (a comment too: it would be put on the older build's lines)
      if (inPlace && !(ed && ed.getValue() !== opened)) { slot.innerHTML = ""; ed = null; }  // (what you have typed stays, to copy)
    }
    var here = null;
    try { here = localSource(cell); } catch (e) { /* the site's answer will do */ }
    if (here && here.stale) outOfDate(STALE);
    else {
      if (here) {
        try { start(here); } catch (err) {
          error.textContent = "Couldn't open the editor (" + err.message + ").";
          add.disabled = true;
        }
      }
      fetchSource(cell).then(function (src) {
        if (!document.contains(card)) return;
        if (!started) { start(src); return; }
        if (src.lines.join("\n") !== original) { outOfDate(STALE); return; }
        // Where these lines are in the pull request
        source = src;
        var base = src.head_start || src.merged_start;
        where.textContent = linesLabel(base, src.head_end || src.merged_end);
        if (ed) {
          ed.setFirstLine(base);
          undoPr.hidden = !(src.anchored && src.in_diff);
        }
        update();
      }).catch(function (err) {
        if (!document.contains(card)) return;
        if (err.stale) { outOfDate(err.message); return; }
        if (started) {
          // The text is here, and an edit or comment is placed by the site again when it is submitted: only the
          // chip can't say how
          source = Object.assign({}, source, { local: false, unchecked: true });
          update();
          return;
        }
        where.textContent = linesLabel(cell.start, cell.end);
        chipSlot.innerHTML = "";
        error.textContent = "Couldn't load this part of the PR from GitHub (" + err.message + "). " +
          (inPlace ? "Try again in a moment." : "You can still add the comment.");
        if (inPlace) { add.disabled = true; slot.innerHTML = ""; }
      });
    }

    function close() {
      card.remove();
      stopEditing();
      if (existing) renderCards();  // its pending card comes back
    }
    function submit() {
      error.textContent = "";
      var item = { kind: kind, path: cell.path, start: cell.start, end: cell.end, body: body.value.trim() };
      if (cell.hash) item.hash = cell.hash;
      if (hasCopies(cell)) item.under = headingAbove(masters[cell.path], cell.start);
      if (quote) { item.quote = quote; item.line = existing ? existing.line : line; }
      // The text of the block it is on: to find the block again, or see that it is gone, after the PR moves
      if (!inPlace && original != null) item.original = original;
      if (inPlace) {
        if (!ed) return;
        item.replacement = ed.getValue().replace(/\s+$/, "");
        if (window.arenaReviewMerge && window.arenaReviewMerge.unresolved(item.replacement)) {
          var left = ed.conflicts();
          error.textContent = left ? "Settle the " + (left === 1 ? "conflict" : left + " conflicts") + " first: take a side for each, or rewrite it."
            : "A conflict's marker line is still in the text (<<<<<<< or >>>>>>>): remove it.";
          show("edit");
          return;
        }
        // What it replaces, and how it renders: to show it in place, and to find its lines again after the PR moves
        item.original = original;
        item.cellType = source && source.cell_type || "markdown";
        if (original !== null && item.replacement === original.replace(/\s+$/, "") && !(toFile && existing)) {
          error.textContent = "You haven't changed the text yet.";
          show("edit");
          return;
        }
        if (toFile) {
          add.disabled = true;
          auditPost({
            action: "set", path: cell.path, start: cell.start, end: cell.end, replacement: item.replacement,
            was: existing && !existing.raw ? existing.replacement : original,
          }).then(function () {
            card.remove();
            stopEditing();
            renderCards();
          }).catch(function (err) {
            add.disabled = false;
            error.textContent = err.message;
          });
          return;
        }
      } else if (!item.body) {
        error.textContent = "Write a comment first.";
        body.focus();
        return;
      }
      item.id = existing ? existing.id : newId();
      if (existing && existing.site) item.site = true;  // (still shown as the website will show it, if it was)
      // (by its id: another tab may have changed the draft since the box was opened, and it is another object now)
      var at = draft.items.findIndex(function (i) { return i.id === item.id; });
      if (at < 0) draft.items.push(item); else draft.items[at] = item;
      draft.submittedAt = null;
      saveDraft();
      card.remove();
      stopEditing();
      renderCards();
    }
    add.addEventListener("click", submit);
    cancel.addEventListener("click", close);
    card.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) { ev.preventDefault(); submit(); }
      // (Escape doesn't throw away what is typed: Cancel does)
      if (ev.key === "Escape" && !(openBox && openBox.unsaved())) close();
    });
  }

  // ------------------------------------------------------------------ pending items and GitHub threads, inline
  // A box you can drag taller or shorter by its corner; the height you leave it at is the one the next has
  var boxHeight = null;
  try { boxHeight = localStorage.getItem("arena-review-box-height"); } catch (e) { /* none kept */ }
  if (!/^\d{2,5}(\.\d+)?px$/.test(boxHeight || "")) boxHeight = null;
  function resizable(box) {
    box.classList.add("rv-ed-box");
    if (boxHeight) box.style.height = boxHeight;
    if (window.ResizeObserver) {
      new ResizeObserver(function () {
        var h = box.style.height;  // (set by the drag, not by the page)
        if (!h || h === boxHeight) return;
        boxHeight = h;
        try { localStorage.setItem("arena-review-box-height", h); } catch (e) { /* not kept */ }
      }).observe(box);
    }
    return box;
  }
  // An edit's source as its card shows it: the whole of the block's text, with what the edit changes marked
  // (or, under an edit already shown in full on the page, only the changes with the lines around them)
  function editView(item, changesOnly) {
    if (item.original == null || !window.arenaReviewEditor) return el("pre", "rv-suggestion", item.replacement);
    var view = window.arenaReviewEditor.diffView({
      original: item.original, text: item.replacement, mode: item.cellType === "code" ? "python" : "markdown",
      firstLine: item.firstLine || item.start, context: changesOnly ? 3 : "all",
    });
    if (changesOnly) view.classList.add("rv-ed-folded");
    return resizable(view);
  }
  function pendingCard(item, cell) {
    var card = el("div", "rv-card rv-pending");
    card.setAttribute("data-rv-item", item.id);
    var head = el("div", "rv-card-head");
    head.appendChild(el("span", "rv-chip " + (item.conflict ? "rv-chip-conflict" : item.applied ? "rv-chip-applied" : "rv-chip-pending"),
      item.conflict ? "Conflict" : item.applied ? "In the PR now" : item.file ? "In your checkout" : "Pending"));
    head.appendChild(el("span", "rv-card-title", item.raw ? fileName(item.path) + " · " + item.what
      : item.kind === "suggestion" ? "Your edit" : "Your comment"));
    var inPlace = shownInPlace(item);
    if (inPlace) {
      var flip = el("button", "rv-link", item.showOriginal ? "Show my edit" : "Show original");
      flip.type = "button";
      flip.addEventListener("click", function () { item.showOriginal = !item.showOriginal; renderCards(); });
      head.appendChild(flip);
      if (!item.showOriginal && item.cellType === "code" && item.replacement !== "" && config.converterWorker && window.Worker) {
        // As the website will show it (the exercise's code, the solution's dropdown...), or as the source's lines
        var how = el("button", "rv-link", item.site ? "Show as a diff" : "Show as on the website");
        how.type = "button";
        how.title = item.site ? "The master file's lines, with what you changed marked"
          : "Runs the course's converter on the cell as you have edited it, in this browser. The first time takes a few seconds.";
        how.addEventListener("click", function () {
          item.site = !item.site;
          Object.keys(siteViews).forEach(function (k) { if (siteViews[k].error) delete siteViews[k]; });  // (it tries again)
          renderCards();
        });
        head.appendChild(how);
      }
      if (!item.showOriginal && !(item.site && item.cellType === "code")) {
        var hl = el("label", "rv-card-toggle");
        var box = el("input");
        box.type = "checkbox";
        box.checked = highlight;
        box.addEventListener("change", function () { setHighlight(box.checked); });
        hl.appendChild(box);
        hl.appendChild(document.createTextNode(" Highlight changes"));
        head.appendChild(hl);
      }
    }
    var edit = el("button", "rv-link", "Edit");
    edit.type = "button";
    // Just this one, in the form "Copy my edits" gives a whole draft in: "Restore…" takes it
    var copy = el("button", "rv-link", "Copy");
    copy.type = "button";
    copy.title = "Copies this one " + (item.kind === "suggestion" ? "edit" : "comment") +
      " as text: to keep, or to paste into \u201cRestore…\u201d on a preview";
    copy.addEventListener("click", function () {
      var one = {};
      Object.keys(item).forEach(function (k) { if (["showOriginal", "file", "merge", "applied"].indexOf(k) < 0) one[k] = item[k]; });
      var text = JSON.stringify({ items: [one], summary: "" });
      var done = function () { copy.textContent = "Copied"; setTimeout(function () { copy.textContent = "Copy"; }, 1500); };
      if (navigator.clipboard) navigator.clipboard.writeText(text).then(done, function () { prompt("Copy this:", text); });
      else prompt("Copy this:", text);
    });
    var del = el("button", "rv-link rv-link-danger", item.file ? "Revert" : item.applied ? "Clear" : "Delete");
    del.type = "button";
    if (item.file) del.title = "Puts this back as the pull request has it, in the file in your checkout";
    var tools = el("span", "rv-card-tools");
    if (!item.raw && !item.applied) tools.appendChild(edit);
    if (!item.raw) tools.appendChild(copy);
    tools.appendChild(del);
    head.appendChild(tools);
    card.appendChild(head);
    if (item.quote) card.appendChild(el("blockquote", "rv-quote", item.quote));
    if (item.site && inPlace && item.cellType === "code" && !item.showOriginal) {
      var seen = siteView(item, cell);
      if (seen.error) card.appendChild(el("div", "rv-error", "This can't be shown as on the website: " + seen.error));
      else if (seen.html == null) card.appendChild(el("div", "rv-merge-note", "Building it as the website will show it\u2026 (the first time takes a few seconds)"));
    }
    if (item.applied) {
      card.appendChild(el("div", "rv-applied", "The pull request now has this change, so there is nothing left to post. Clear it."));
    } else if (item.conflict && item.merge) {
      // The edit merged into the part as the pull request has it now (merge.js)
      var note = el("div", item.merge.conflicts ? "rv-error" : "rv-merge-note");
      var act = el("button", "rv-btn rv-btn-primary rv-merge-act");
      act.type = "button";
      if (item.merge.conflicts) {
        note.textContent = "The pull request has changed the same lines as your edit, in " + item.merge.conflicts +
          (item.merge.conflicts === 1 ? " place" : " places") + ". ";
        act.textContent = "Resolve\u2026";
        act.title = "Opens the merge in the editor: each conflict has buttons to take the pull request's lines, yours, or both";
        act.addEventListener("click", function () { openComposer(cell, item.kind, item.quote || "", item); });
      } else {
        note.textContent = "The pull request has changed this part too, but not where you did: your edit still fits. ";
        act.textContent = "Keep my edit on the new text";
        act.title = "Your edit becomes an edit of the part as the pull request has it now (shown below)";
        act.addEventListener("click", function () { rebase(item, item.merge.text); });
      }
      note.appendChild(act);
      card.appendChild(note);
      if (!item.merge.conflicts && window.arenaReviewEditor) {
        var fitted = window.arenaReviewEditor.diffView({
          original: item.merge.theirs, text: item.merge.text, mode: item.cellType === "code" ? "python" : "markdown",
          firstLine: item.merge.start, context: 3,
        });
        fitted.classList.add("rv-ed-folded");
        card.appendChild(resizable(fitted));
      }
    } else if (item.conflict) {
      card.appendChild(el("div", "rv-error", "The pull request has changed this part since you made your edit. " +
        "Click Edit: you'll edit the pull request's current text, with your earlier version beside it to copy from. Or delete your edit."));
    }
    if (item.raw) {
      // A change to the file that isn't one block's (a cell's header lines, two blocks at once, a new cell): shown
      // as the file's lines. It can be taken back here, and edited in the file.
      card.classList.add("rv-raw");
      card.appendChild(el("div", "rv-panel-small", "This change isn't to one part of the page, so it is shown as the " +
        "file's lines (from line " + item.firstLine + "). Edit it in the file."));
      card.appendChild(editView(item));
    } else if (item.kind === "suggestion" && item.replacement != null && !(item.merge && !item.merge.conflicts)) {
      if (inPlace) {
        var src = el("details", "rv-source");
        src.appendChild(el("summary", null, item.replacement === "" ? "Your edit removes this part · what it was"
          : item.showOriginal ? "Your edit" : item.cellType === "code"
            ? "Shown above, with your changes marked · only the changes" : "Shown above as it will read · source"));
        src.appendChild(editView(item, item.cellType === "code" && !item.showOriginal && item.replacement !== ""));
        card.appendChild(src);
      } else {
        card.appendChild(editView(item));
      }
    }
    if (item.body) card.appendChild(el("div", "rv-text", item.body));
    edit.addEventListener("click", function () { openComposer(cell, item.kind, item.quote || "", item); });
    del.addEventListener("click", function () {
      if (item.file) {
        if (!confirm("Put this back as the pull request has it? Your change to " + fileName(item.path) + " is discarded.")) return;
        del.disabled = true;
        auditPost(item.raw ? { action: "revert", path: item.path, op: item.op }
          : { action: "revert", path: item.path, start: item.start, end: item.end })
          .catch(function (err) { del.disabled = false; toast(err.message); });
        return;
      }
      if (!item.applied && !confirm("Delete this " + (item.kind === "suggestion" ? "edit" : "comment") + "? There is no undo.")) return;
      draft.items = draft.items.filter(function (i) { return i !== item; });
      saveDraft();
      renderCards();
    });
    return card;
  }

  function threadCard(thread) {
    var card = el("div", "rv-card rv-thread");
    [thread].concat(thread.replies || []).forEach(function (c, i) {
      var row = el("div", "rv-comment" + (i ? " rv-reply" : ""));
      var head = el("div", "rv-comment-head");
      if (c.avatar_url) {
        var img = el("img", "rv-avatar");
        img.src = c.avatar_url + (c.avatar_url.indexOf("?") < 0 ? "?" : "&") + "s=48";
        img.alt = "";
        head.appendChild(img);
      }
      head.appendChild(el("strong", "rv-user", c.user));
      head.appendChild(el("span", "rv-when", timeAgo(c.created_at)));
      row.appendChild(head);
      var body = el("div", "rv-comment-body markdown-content");
      body.innerHTML = c.html; // GitHub's sanitised rendering
      // The site turns code that starts like a mermaid diagram into a diagram, with mermaid's "loose" setting
      // (which runs a diagram's click actions). That is for the course's own pages: a comment can be from anyone.
      body.querySelectorAll("pre code").forEach(function (code) { code.dataset.mmDone = "1"; });
      row.appendChild(body);
      card.appendChild(row);
    });
    var foot = el("div", "rv-thread-foot");
    var link = el("a", "rv-link", "Reply on GitHub ↗");
    link.href = thread.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    foot.appendChild(link);
    card.appendChild(foot);
    return card;
  }

  // Your edits shown in place: the site renders the edited markdown, and it stands in for the block it replaces.
  var showEdits = true, highlight = true;
  try {
    showEdits = localStorage.getItem("arena-review-show-edits") !== "0";
    highlight = localStorage.getItem("arena-review-highlight") !== "0";
  } catch (e) { /* defaults: on */ }
  // #rv-safe in the URL: edits as cards only (nothing rendered in place, no highlights), to get at the Review panel
  // whatever the edits are
  var safeMode = /(^|[#&])rv-safe\b/.test(location.hash);
  if (safeMode) { showEdits = false; highlight = false; }
  // Highlighting is the one costly thing here: if it ever takes longer than this in all, it turns itself off
  var highlightBudgetMs = 500, highlightSpentMs = 0;
  function setHighlight(on) {
    highlight = on;
    try { localStorage.setItem("arena-review-highlight", on ? "1" : "0"); } catch (e) { /* ignore */ }
    renderCards();
  }

  // ---- what changed, marked in the rendered edit: added words in <ins>, removed ones in <del> at their place.
  // A word-level diff of the rendered text (not the markdown), so syntax and link targets don't show as changes;
  // maths, drawings, code copy buttons and main's words in the one-column diff are left out of it.
  var SKIP = ".katex, svg, .rv-copy, button, .diff-gone";
  function textNodes(root) {
    var out = [];
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: function (n) {
        return n.parentElement && n.parentElement.closest(SKIP) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
      },
    });
    for (var n = walker.nextNode(); n; n = walker.nextNode()) out.push(n);
    return out;
  }
  function tokens(text) { return text.match(/\s+|[\w'’-]+|[^\s\w]/g) || []; }
  // Longest common subsequence over tokens -> list of ["=", a, b] | ["-", a] | ["+", b]
  function diffTokens(a, b) {
    var n = a.length, m = b.length;
    if (n * m > 1e6) return null;  // a very long block: show the edit without highlights rather than stall
    var dp = new Array(n + 1);
    for (var i = 0; i <= n; i++) { dp[i] = new Int32Array(m + 1); }
    for (i = n - 1; i >= 0; i--) {
      for (var j = m - 1; j >= 0; j--) {
        dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    var ops = []; i = 0; j = 0;
    while (i < n && j < m) {
      if (a[i] === b[j]) { ops.push(["=", i++, j++]); }
      else if (dp[i + 1][j] >= dp[i][j + 1]) { ops.push(["-", i++]); }
      else { ops.push(["+", j++]); }
    }
    while (i < n) ops.push(["-", i++]);
    while (j < m) ops.push(["+", j++]);
    return ops;
  }
  // A word-by-word comparison keeps every word the two texts happen to share, so a sentence that was rewritten
  // comes out as single words struck out and added in turn, which can't be read. So an unchanged stretch between
  // two changes that is no longer than either of them isn't kept: it joins them, and the whole reads as one run
  // of removed text followed by one run of added text. (The rule of diff-match-patch's "semantic clean-up", here
  // on words; repeated until nothing joins, since a joined change is longer.) A word swapped in a sentence that
  // is otherwise the same is still marked by itself: the unchanged words around it are longer than the change.
  function tidyDiff(ops, oldTok, newTok) {
    var runs = [];  // {same, old: [indices into oldTok], now: [indices into newTok]}
    ops.forEach(function (op) {
      var same = op[0] === "=", last = runs[runs.length - 1];
      if (!last || last.same !== same) { last = { same: same, old: [], now: [] }; runs.push(last); }
      if (op[0] !== "+") last.old.push(op[1]);
      if (op[0] !== "-") last.now.push(op[op[0] === "=" ? 2 : 1]);
    });
    function size(tok, at) {  // in letters: spaces don't count
      var n = 0;
      for (var i = 0; i < at.length; i++) n += tok[at[i]].trim().length;
      return n;
    }
    for (var joined = true; joined;) {
      joined = false;
      for (var k = 1; k < runs.length - 1; k++) {
        var run = runs[k], before = runs[k - 1], after = runs[k + 1];
        if (!run.same || before.same || after.same) continue;
        var n = size(newTok, run.now);
        if (n <= Math.max(size(oldTok, before.old), size(newTok, before.now)) &&
            n <= Math.max(size(oldTok, after.old), size(newTok, after.now))) {
          before.old = before.old.concat(run.old, after.old);
          before.now = before.now.concat(run.now, after.now);
          runs.splice(k, 2);
          joined = true;
          k--;
        }
      }
    }
    var out = [];
    runs.forEach(function (run) {
      if (run.same) { run.old.forEach(function (i, n) { out.push(["=", i, run.now[n]]); }); return; }
      run.old.forEach(function (i) { out.push(["-", i]); });  // what was removed, then what was added
      run.now.forEach(function (j) { out.push(["+", j]); });
    });
    return out;
  }
  // (for the site's own checks: the changes between two texts as [sign, text] runs)
  window.arenaReviewWordDiff = function (before, after) {
    var a = tokens(before), b = tokens(after), ops = diffTokens(a, b), out = [];
    if (!ops) return null;
    tidyDiff(ops, a, b).forEach(function (op) {
      var text = op[0] === "+" ? b[op[1]] : a[op[1]], last = out[out.length - 1];
      if (last && last[0] === op[0]) last[1] += text; else out.push([op[0], text]);
    });
    return out;
  };
  function markChanges(block, originals) {
    var oldText = originals.map(function (e) { return textNodes(e).map(function (t) { return t.nodeValue; }).join(""); }).join(" ");
    var nodes = textNodes(block);
    var newTok = [], owner = [];  // each token of the edit, and which text node it's in
    nodes.forEach(function (node, k) { tokens(node.nodeValue).forEach(function (t) { newTok.push(t); owner.push(k); }); });
    var oldTok = tokens(oldText);
    var ops = diffTokens(oldTok, newTok);
    if (!ops) return;
    ops = tidyDiff(ops, oldTok, newTok);
    // Per text node: its pieces in order, each kept, added, or removed (removed words go before the next token)
    var pieces = nodes.map(function () { return []; });
    var pendingDel = [];
    function flushDel(k) {
      if (!pendingDel.length) return;
      var text = pendingDel.join("");
      if (text.trim()) pieces[k].push(["-", text]);
      pendingDel = [];
    }
    ops.forEach(function (op) {
      if (op[0] === "-") { pendingDel.push(oldTok[op[1]]); return; }
      var j = op[op[0] === "=" ? 2 : 1], k = owner[j];
      flushDel(k);
      var last = pieces[k][pieces[k].length - 1];
      // Added spaces only count as added between added words, so "warmup and" is one run
      var kind = op[0] === "+" && (newTok[j].trim() || (last && last[0] === "+")) ? "+" : "=";
      if (last && last[0] === kind) last[1] += newTok[j]; else pieces[k].push([kind, newTok[j]]);
    });
    if (nodes.length) flushDel(nodes.length - 1);
    pieces.forEach(function (list) {  // ...but not trailing ones
      for (var i = 0; i < list.length; i++) {
        var m = list[i][0] === "+" && /\s+$/.exec(list[i][1]);
        if (m) { list[i][1] = list[i][1].slice(0, m.index); list.splice(i + 1, 0, ["=", m[0]]); }
      }
    });
    nodes.forEach(function (node, k) {
      if (!pieces[k].some(function (p) { return p[0] !== "="; })) return;
      var frag = document.createDocumentFragment();
      pieces[k].forEach(function (p) {
        if (p[0] === "=") { frag.appendChild(document.createTextNode(p[1])); return; }
        var mark = document.createElement(p[0] === "+" ? "ins" : "del");
        mark.className = p[0] === "+" ? "rv-ins" : "rv-del";
        mark.textContent = p[1];
        frag.appendChild(mark);
      });
      node.parentNode.replaceChild(frag, node);
    });
  }
  var rendered = {};  // markdown -> rendered HTML (or a pending fetch)
  function renderEdit(text) {
    if (rendered[text] === undefined) {
      rendered[text] = null;
      fetch(basePath + "/api/review/render/", {
        method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: text }),
      }).then(function (r) {
        // Refused (too long, or too many at once): this text isn't asked for again; the edit shows as a card
        if (r.status >= 400 && r.status < 500) { rendered[text] = false; renderCards(); return null; }
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      }).then(function (d) { if (d) { rendered[text] = d.html; renderCards(); } })
        .catch(function () {
          rendered[text] = false;
          renderCards();
          setTimeout(function () { delete rendered[text]; renderCards(); }, 30000);  // (another try)
        });
    }
    return rendered[text] || null;
  }

  // ------------------------------------------------------------------ an edit as the website will show it
  // For a code cell, what the page shows is the converter's to say (which lines are the exercise, what goes in the
  // solution's dropdown, what is hidden). So the content repo's converter is run on the master file with the edit
  // in it, in this browser (convert-worker.js), and the part of the page it makes from the cell is rendered by
  // the site as any page is. Nothing is asked for until an edit is first switched to this view.
  var converter = null;   // {worker, files: Promise, asked: {n: resolve}, n}
  var siteViews = {};     // key of an edit's text -> {html} | {error} | {} (on its way)
  function convertMaster(path, text) {
    if (!converter) {
      converter = { worker: new Worker(config.converterWorker), asked: {}, n: 0, sent: false };
      converter.files = fetch(config.converterUrl, { credentials: "same-origin" }).then(function (r) {
        return r.json().then(function (j) { if (!r.ok || !j.files) throw new Error(j.error || "HTTP " + r.status); return j.files; });
      });
      converter.worker.onmessage = function (ev) {
        var done = converter.asked[ev.data.n];
        delete converter.asked[ev.data.n];
        if (done) done(ev.data);
      };
      converter.worker.onerror = function () {
        if (!converter) return;  // (its files couldn't be fetched either)
        Object.keys(converter.asked).forEach(function (n) { converter.asked[n]({ ok: false, error: "the converter stopped" }); });
        converter = null;  // (started afresh next time)
      };
    }
    var day = (/master_([0-9A-Z][0-9a-z_]*)\.py$/.exec(path) || [])[1];
    return converter.files.then(function (files) {
      if (!converter) return { ok: false, error: "the converter couldn't be loaded" };
      return new Promise(function (resolve) {
        var n = ++converter.n;
        converter.asked[n] = resolve;
        converter.worker.postMessage({ n: n, day: (day || "").replace(/_/g, "."), master: path, text: text, files: converter.sent ? null : files });
        converter.sent = true;
      });
    }, function (err) { converter = null; return { ok: false, error: "couldn't get the converter (" + err.message + ")" }; });
  }
  // The part of a page (with its source-map markers) that came from master lines lo..hi: from the first block
  // that starts there to the next block that starts after them, with whatever the converter made in between
  var SITE_MARK = /<!-- arena-src: (?:generated|[^#\n]+#L(\d+)-L\d+(?: h=[0-9a-f]+)?) -->/g;
  function partOf(marked, lo, hi) {
    var from = -1, to = marked.length, m;
    SITE_MARK.lastIndex = 0;
    while ((m = SITE_MARK.exec(marked))) {
      if (m[1] == null) continue;
      var line = +m[1];
      if (from < 0 && line >= lo && line <= hi) from = m.index;
      else if (from >= 0 && (line > hi || line < lo)) { to = m.index; break; }
    }
    if (from < 0) return null;
    return marked.slice(from, to).replace(SITE_MARK, "").replace(/\n=== NEW CHAPTER ===[\s\S]*$/, "").trim();
  }
  function siteView(item, cell) {
    var key = item.path + ":" + cell.start + ":" + sha1(item.replacement);
    var view = siteViews[key];
    if (view) return siteHtml(view);
    view = siteViews[key] = {};
    var hi;
    fetchMaster(item.path).then(function () {  // (after a reload, the file isn't here yet)
      var here = localSource(cell);
      if (!here || here.stale) throw new Error("the page is older than the preview: reload it");
      var lines = masters[item.path], made = newLines(item.replacement);
      hi = cell.end + made.length - (here.merged_end - here.merged_start + 1);
      return convertMaster(item.path, lines.slice(0, here.merged_start - 1).concat(made, lines.slice(here.merged_end)).join("\n"));
    }).then(function (said) {
      if (!said.ok) { view.error = said.error || "the converter failed"; return; }
      var part = partOf(said.marked, cell.start, hi);
      if (part == null) { view.error = "the converter makes nothing of this cell for the website (its filters keep it off the page)"; return; }
      view.markdown = part;
    }).catch(function (err) { view.error = String(err && err.message || err); }).then(function () {
      if (article) renderCards();
    });
    return view;
  }
  // (the site renders the converter's markdown, as it renders a page: asked once the markdown is there)
  function siteHtml(view) {
    if (view.html == null && view.markdown != null) {
      var html = renderEdit(view.markdown);
      if (html != null) view.html = html;
    }
    return view;
  }

  // Where an edit belongs on the page now, or null if that isn't on this page. It is the block it was made on: by its
  // hash and its text, wherever a commit has moved it. A page holds only the blocks of its own subsection, so what
  // is on this page never settles it alone: the same text can be on another page too (two exercises' difficulty
  // boxes are the same lines), and the part an edit was made on can have changed there. What is found is checked
  // against the whole master file, and what isn't is asked of the site, which has all the pages (whereIs).
  //
  // The lines it is found on are noted on the item, in this tab, and NOT written to the draft here: they are saved
  // with the next thing you change. Showing the draft must never write it. Two tabs can be showing two builds of
  // the preview (one loaded before the pull request was pushed to, one after), where the same block is on other
  // lines: if each wrote down the lines it found, each write would wake the other to find its own lines again,
  // for ever, with both tabs' pages frozen by it.
  function cellFrom(path, start) {
    for (var i = 0; i < cells.length; i++) if (cells[i].path === path && cells[i].start === start) return cells[i];
    return null;
  }
  // The lines of the item's file that `part` starts on (1-indexed; under the item's heading, if it has one)
  function copiesOf(part, item) {
    var lines = masters[item.path], at = [];
    for (var j = 0; j + part.length <= lines.length; j++) {
      var k = 0;
      while (k < part.length && lines[j + k] === part[k]) k++;
      if (k === part.length && isUnder(item, j + 1)) at.push(j + 1);
    }
    return at;
  }
  function placeItem(item) {
    item.applied = false;
    item.merge = null;
    var cell = cellFrom(item.path, item.start), lines = masters[item.path];
    // (the master file is on its way, and the cards are drawn again when it is here)
    if (!lines) return cell && (!item.hash || !cell.hash || cell.hash === item.hash) ? cell : null;
    function found(there) {
      item.conflict = false;
      item.partial = false;
      if (there) { item.start = there.start; item.end = there.end; }
      return there;
    }
    if (item.hash) {
      // Where it was, unchanged: on this page, or on another
      if (isUnder(item, item.start) && sha1(lines.slice(item.start - 1, item.end).join("\n")).slice(0, item.hash.length) === item.hash) return found(cell);
      // Moved: a block of this page with the same lines, if the file has them once
      var same = cells.filter(function (c) { return c.path === item.path && c.hash === item.hash && isUnder(item, c.start); });
      if (same.length === 1 && copiesOf(lines.slice(same[0].start - 1, same[0].end), item).length === 1) return found(same[0]);
    }
    if (item.original == null) return item.hash ? displacedTo(item, 0) : cell;
    var orig = item.original.split("\n");
    var hits = copiesOf(orig, item);
    if (cell && hits.indexOf(item.start) >= 0) return found(cell);
    if (hits.indexOf(item.start) >= 0) hits = [item.start];
    if (hits.length !== 1) return displacedTo(item, hits.length);
    item.conflict = false;
    if (item.start !== hits[0]) {
      item.start = hits[0];
      item.end = hits[0] + orig.length - 1;
    }
    // The block that holds it. An edit can start partway into a block (one saved before blocks claimed their
    // opening ``` or <details> line): then it's shown as a card, not in place of the whole block.
    var c = cellAt(item.path, item.start);
    if (c) item.partial = c.start !== item.start;
    return c;
  }

  // The site's answer to where an edit belongs (preview.page_of): {url, start, by, score}, {none: true} if no page
  // is built from its file any more, null if the site couldn't say, undefined while it is being asked
  var placed = {};
  function placeKey(item) { return item.path + "#" + item.start + ":" + (item.hash || "") + ":" + (item.original || "") + ":" + (item.under || ""); }
  function askWhere(item) {
    var ask = { path: item.path, start: item.start };
    if (item.hash) ask.hash = item.hash;
    if (item.original != null) ask.original = item.original;
    if (item.under) ask.under = item.under;
    return fetch(basePath + "/api/review/where/", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(ask),
    }).then(function (r) {
      if (r.status === 404) return { none: true };
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    });
  }
  function whereIs(item) {
    var key = placeKey(item);
    if (!(key in placed)) {
      placed[key] = undefined;
      askWhere(item).then(function (said) { placed[key] = said; renderCards(); }, function () {
        placed[key] = null;
        setTimeout(function () { delete placed[key]; renderCards(); }, 30000);  // (asked again)
      });
    }
    return placed[key];
  }
  // An edit whose block isn't in the file as it was, or is there `copies` times: the part it is about now
  function displacedTo(item, copies) {
    item.conflict = true;
    item.partial = false;
    var said = whereIs(item);
    // (not known yet, or the site couldn't say: no guess from what is on this page. The review panel lists it)
    if (!said || said.none) return null;
    var gone = said.by === "near" && !copies;
    if (!samePage(said.url)) return displaced(item, null, null, gone);
    var there = cellFrom(item.path, said.start);
    // (its card is always on the page it is said to be on, by the nearest block if need be: it can be dealt with there)
    return displaced(item, there && said.by !== "near" && said.score >= MERGEABLE ? there : null, there || closestCell(item.path, said.start), gone);
  }
  function closestCell(path, line) {
    var best = null, least = Infinity;
    cells.forEach(function (c) {
      var far = c.start <= line && line <= c.end ? 0 : Math.min(Math.abs(line - c.start), Math.abs(line - c.end));
      if (c.path === path && far < least) { best = c; least = far; }
    });
    return best;
  }

  // An edit whose part the pull request has changed since it was made (`their`: what that part is now, if it can
  // be told, and is on this page; `beside`: where its card goes otherwise; `gone`: no page has anything like the
  // part any more). Either the pull request now has the edit, and nothing is left to do (item.applied); or the edit is
  // merged into the part as it is now (merge.js), which goes cleanly or leaves conflicts to settle (item.merge).
  var MERGEABLE = 0.5;  // the share of words a block must have in common with what an edit was made on, to be the same part
  function displaced(item, their, beside, gone) {
    item.conflict = true;
    var M = window.arenaReviewMerge;
    if (item.kind !== "suggestion" || item.replacement == null || !M) return their || beside;
    var made = item.replacement.replace(/\s+$/, ""), now = null;
    try { now = their && localSource(their); } catch (e) { /* no text to compare with */ }
    if (now && now.stale) now = null;
    var theirs = now ? now.lines.join("\n") : null;
    if (theirs === null) {
      // No part of the page resembles what the edit was made on. If the edit's own text is in the file, once, the
      // pull request has it; if the edit removed the part, it is removed.
      var madeLines = newLines(made);
      if (!madeLines.length) {
        if (gone) { item.conflict = false; item.applied = true; }
        return beside;
      }
      if (made.replace(/\s/g, "").length < 20) return beside;  // (too little to know it by)
      var at = copiesOf(madeLines, item);
      if (at.length === 1) { item.conflict = false; item.applied = true; return cellAt(item.path, at[0]) || beside; }
      return beside;
    }
    var merged = M.merge(item.original, made, theirs, item.cellType !== "code");
    if (!merged.conflicts && merged.text.replace(/\s+$/, "") === theirs.replace(/\s+$/, "")) {
      // Merging the edit in changes nothing: the pull request has made the same change
      item.conflict = false;
      item.applied = true;
      return their;
    }
    item.merge = { text: merged.text, conflicts: merged.conflicts, theirs: theirs, start: their.start, end: their.end, hash: their.hash };
    return their;
  }
  // The edit as it comes out of a merge, on the part as the pull request has it now: an ordinary pending edit
  function rebase(item, text) {
    var m = item.merge;
    item.start = m.start;
    item.end = m.end;
    if (m.hash) item.hash = m.hash; else delete item.hash;
    if (item.under) item.under = headingAbove(masters[item.path], m.start);
    item.original = m.theirs;
    item.replacement = text.replace(/\s+$/, "");
    item.conflict = false;
    item.merge = null;
    delete item.sent;
    draft.submittedAt = null;
    saveDraft();
    renderCards();
  }

  function renderCards() {
    if (!article) return;
    article.querySelectorAll(".rv-pending, .rv-thread, .rv-edited").forEach(function (c) { c.remove(); });
    article.querySelectorAll(".rv-replaced").forEach(function (e) { e.classList.remove("rv-replaced"); });
    article.querySelectorAll(".rv-removed").forEach(function (e) { e.classList.remove("rv-removed"); });
    if (threads) {
      threads.threads.forEach(function (t) {
        var cell = cellAt(t.path, t.merged_line);
        if (!cell) return;
        insertAfterCell(cell, threadCard(t));
      });
    }
    draft.items.forEach(function (item) {
      try { renderItem(item); } catch (err) {
        // One edit that can't be shown must not stop the page, or the others: it stays in the draft
        if (window.console) console.error("review: couldn't show edit", item.id, err);
      }
    });
    hideEdited();
    renderBar();
    arrive();
  }

  // An edit is shown in place of its block: prose as it will read (the site renders it), a code cell as its source
  function shownInPlace(item) {
    return item.kind === "suggestion" && showEdits && !item.conflict && !item.applied && !item.partial && !item.raw &&
      (item.cellType !== "code" ? rendered[item.replacement] !== false : item.original != null && !!window.arenaReviewEditor);
  }
  var highlighted = {};  // item id -> {key, html}: the edit with its changes marked, worked out once
  // An edit read from the checkout is on the block the site says: its lines are this preview's
  function fileCell(item) {
    for (var i = 0; i < cells.length; i++) {
      if (cells[i].path === item.path && cells[i].start === item.start && cells[i].end === item.end) return cells[i];
    }
    return null;
  }
  function renderItem(item) {
      var cell = item.file ? fileCell(item) : placeItem(item);
      if (!cell) return;
      if (shownInPlace(item) && !item.showOriginal && item.replacement === "") {
        cell.els.forEach(function (e) { e.classList.add("rv-removed"); });
      } else if (shownInPlace(item) && !item.showOriginal && item.cellType === "code" && item.site && siteView(item, cell).html != null) {
        var asSite = el("div", "rv-card rv-edited rv-edited-site");
        asSite.innerHTML = siteView(item, cell).html;
        if (window.renderMath) window.renderMath(asSite);
        cell.els.forEach(function (e) { e.classList.add("rv-replaced"); });
        insertAfterCell(cell, asSite);
      } else if (shownInPlace(item) && !item.showOriginal && item.cellType === "code") {
        var code = el("div", "rv-card rv-edited rv-edited-code");
        var full = window.arenaReviewEditor.diffView({
          original: item.original, text: item.replacement, mode: "python", firstLine: item.start, context: "all", marks: highlight,
        });
        full.classList.add("rv-ed-full");
        code.appendChild(full);
        cell.els.forEach(function (e) { e.classList.add("rv-replaced"); });
        insertAfterCell(cell, code);
      } else if (shownInPlace(item) && !item.showOriginal) {
        var html = renderEdit(item.replacement);
        if (html != null) {
          var block = el("div", "rv-card rv-edited");
          var key = (highlight ? "h:" : "p:") + item.start + ":" + item.replacement;
          var cached = highlighted[item.id];
          if (cached && cached.key === key) {
            block.innerHTML = cached.html;
          } else {
            block.innerHTML = html;
            if (window.renderMath) window.renderMath(block);
            if (highlight) {
              var t0 = performance.now();
              if (window.renderMath) cell.els.forEach(function (e) { window.renderMath(e); });  // (the page's own may come later)
              markChanges(block, cell.els);
              highlightSpentMs += performance.now() - t0;
              if (highlightSpentMs > highlightBudgetMs) {
                highlight = false;
                toast("Highlighting your changes was slowing the page down, so it's off for now. Your edits are all still here.");
              }
            }
            highlighted[item.id] = { key: key, html: block.innerHTML };
          }
          cell.els.forEach(function (e) { e.classList.add("rv-replaced"); });
          insertAfterCell(cell, block);
        }
      }
      insertAfterCell(cell, pendingCard(item, cell));
  }

  function fetchThreads() {
    fetch(basePath + "/api/review/comments/", { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .catch(function () { return { threads: [], outdated: 0, error: "Couldn't load the PR's comments" }; })
      .then(function (data) {
        threads = data;
        if (data.error) toast(data.error + ", so this page doesn't show them.");
        renderCards();
        renderBar();
      });
  }

  // ------------------------------------------------------------------ the review bar (bottom right)
  var bar = el("div", "rv-bar");
  var barButton = el("button", "rv-bar-button");
  barButton.type = "button";
  var panel = el("div", "rv-panel");
  bar.appendChild(panel);
  bar.appendChild(barButton);
  document.body.appendChild(bar);
  var panelOpen = false;

  barButton.addEventListener("click", function () {
    panelOpen = !panelOpen;
    renderBar();
  });

  function renderBar() {
    var n = draft.items.length;
    barButton.innerHTML = "";
    var icon = el("span", "rv-bar-icon");
    icon.innerHTML = ICON.comment;
    barButton.appendChild(icon);
    var nEdits = draft.items.filter(function (i) { return i.kind === "suggestion"; }).length;
    var nConflicts = draft.items.filter(function (i) { return i.conflict; }).length;
    barButton.appendChild(el("span", "rv-bar-label", n
      ? (nEdits ? nEdits + " edit" + (nEdits === 1 ? "" : "s") : "") + (nEdits && n > nEdits ? " · " : "") +
        (n > nEdits ? (n - nEdits) + " comment" + (n - nEdits === 1 ? "" : "s") : "") + " pending"
      : "Review this PR"));
    barButton.classList.toggle("rv-bar-has-items", n > 0);
    bar.classList.toggle("rv-open", panelOpen);
    // (drawn again while the overall comment is being typed, the cursor stays in it)
    var typing = panel.contains(document.activeElement) ? document.activeElement.selectionStart : null;
    panel.innerHTML = "";
    if (!panelOpen) return;

    var top = el("div", "rv-panel-head");
    top.appendChild(el("strong", null, "Your review of PR #" + config.pr));
    var close = el("button", "rv-link", "Close");
    close.type = "button";
    close.addEventListener("click", function () { panelOpen = false; renderBar(); });
    top.appendChild(close);
    panel.appendChild(top);

    if (audit) {
      var here = el("div", "rv-panel-note rv-panel-audit");
      here.appendChild(el("span", null, "Auditing in " + audit.worktree + ". Edits are what your master files change " +
        "since the pull request's commit " + audit.head + ": make them here or in your editor."));
      panel.appendChild(here);
      if (auditDown) panel.appendChild(el("p", "rv-error", "The site on this machine isn't answering: is the audit still running? (git audit-pr " + config.pr + " starts it again.)"));
      (auditState.problems || []).forEach(function (text) { panel.appendChild(el("p", "rv-error", text)); });
      if ((auditState.others || []).length) {
        var others = auditState.others;
        panel.appendChild(el("p", "rv-panel-small", "Also changed in your checkout, and not shown on these pages: " +
          others.slice(0, 4).map(fileName).join(", ") + (others.length > 4 ? " and " + (others.length - 4) + " more" : "") + "."));
      }
    }
    if (draft.submittedAt && !audit) {
      var note = el("div", "rv-panel-note");
      note.appendChild(el("span", null, "You submitted this draft " + timeAgo(draft.submittedAt) + ". If it posted, clear it here."));
      var clear = el("button", "rv-btn", "Clear draft");
      clear.type = "button";
      clear.addEventListener("click", function () { draft = { items: [], summary: "", submittedAt: null }; saveDraft(); renderCards(); });
      note.appendChild(clear);
      panel.appendChild(note);
    }

    if (!n) {
      var help = el("div", "rv-panel-help");
      help.innerHTML =
        "<p><b>Hover</b> over any part of the page to <b>comment</b> on it or <b>edit</b> it; " +
        "or <b>select text</b> to comment on just that.</p>" +
        (audit
          ? "<p>An edit is saved to the master file in your checkout, as an unstaged change; and a change you make " +
            "to a master file in your editor shows here as an edit. Comments are kept in this browser.</p>"
          : "<p>Your edits show on the page straight away and are kept in this browser until you commit them " +
            "to the pull request (if you can push to it) or submit them as a review of suggestions. " +
            "Comments go in the review.</p>");
      panel.appendChild(help);
    } else {
      var list = el("ol", "rv-panel-list");
      draft.items.forEach(function (item) {
        var li = el("li");
        var a = el("button", "rv-panel-item");
        a.type = "button";
        if (item.conflict) a.classList.add("rv-panel-conflict");
        var here = !!(article && article.querySelector('[data-rv-item="' + item.id + '"]'));
        if (!here) a.classList.add("rv-panel-elsewhere");
        a.title = item.conflict ? "The pull request has changed this part: click to go to it and redo or delete your edit"
          : here ? "" : "On another page of this preview: click to go to it";
        a.appendChild(el("span", "rv-panel-kind", item.conflict ? "Conflict" : item.applied ? "In the PR" : item.kind === "suggestion" ? "Edit" : "Comment"));
        a.appendChild(el("span", "rv-panel-file", fileName(item.path) + " · L" + item.start));
        var text = (item.body || item.replacement || (item.kind === "suggestion" ? "(removes this part)" : ""))
          .replace(/\s+/g, " ").slice(0, 80);
        a.appendChild(el("span", "rv-panel-snippet", text));
        a.addEventListener("click", function () {
          if (!showCard(item)) goToItsPage(item, a);
        });
        li.appendChild(a);
        list.appendChild(li);
      });
      panel.appendChild(list);
      if (nConflicts) {
        panel.appendChild(el("p", "rv-error", nConflicts + " of your edits " + (nConflicts === 1 ? "is a conflict" : "are conflicts") +
          " (in red): the pull request changed that text after you edited it. Click " + (nConflicts === 1 ? "it" : "one") +
          " to go to it: its card merges your edit into the new text, or lets you settle where the two disagree. You can commit once there are none."));
      }
      var nApplied = draft.items.filter(function (i) { return i.applied; }).length;
      if (nApplied) {
        var done = el("p", "rv-panel-small", nApplied + " of your edits " + (nApplied === 1 ? "is" : "are") + " in the pull request now, and won't be posted again. ");
        var clearDone = el("button", "rv-link", "Clear " + (nApplied === 1 ? "it" : "them"));
        clearDone.type = "button";
        clearDone.addEventListener("click", function () {
          draft.items = draft.items.filter(function (i) { return !i.applied; });
          saveDraft();
          renderCards();
        });
        done.appendChild(clearDone);
        panel.appendChild(done);
      }
      if (nEdits) {
        var toggleLabel = el("label", "rv-panel-toggle");
        var toggle = el("input");
        toggle.type = "checkbox";
        toggle.checked = showEdits;
        toggle.addEventListener("change", function () {
          showEdits = toggle.checked;
          try { localStorage.setItem("arena-review-show-edits", showEdits ? "1" : "0"); } catch (e) { /* ignore */ }
          renderCards();
        });
        toggleLabel.appendChild(toggle);
        toggleLabel.appendChild(document.createTextNode(" Show my edits on the page"));
        panel.appendChild(toggleLabel);
        var hlLabel = el("label", "rv-panel-toggle");
        var hlBox = el("input");
        hlBox.type = "checkbox";
        hlBox.checked = highlight;
        hlBox.disabled = !showEdits;
        hlBox.addEventListener("change", function () { setHighlight(hlBox.checked); });
        hlLabel.appendChild(hlBox);
        hlLabel.appendChild(document.createTextNode(" Highlight what I changed"));
        panel.appendChild(hlLabel);
      }
      if (draft.items.some(function (i) { return !onThisPage(i); })) {
        panel.appendChild(el("p", "rv-panel-small", "Those marked \u2197 are on other pages of this preview (click one to go to it); they're all submitted together."));
      }
    }

    var summaryLabel = el("label", "rv-label", "Overall comment (optional)");
    var summary = el("textarea", "rv-body");
    summary.rows = 2;
    summary.value = draft.summary || "";
    summary.placeholder = "A note for the whole review";
    summary.addEventListener("input", function () {
      draft.summary = summary.value;
      persist();
      if (submit) submit.disabled = !n && !summary.value.trim();
    });
    panel.appendChild(summaryLabel);
    panel.appendChild(summary);
    if (typing != null) { summary.focus({ preventScroll: true }); summary.setSelectionRange(typing, typing); }

    var backup = el("div", "rv-panel-backup");
    var copyBtn = el("button", "rv-link", "Copy my edits");
    copyBtn.type = "button";
    copyBtn.title = "Copies everything in this draft as text: keep it as a backup, or paste it into another browser";
    copyBtn.addEventListener("click", function () {
      // (in an audit: as a draft of the site's, which "Restore…" takes on the live preview too)
      var text = audit ? JSON.stringify(sendable()) : stored();
      var done = function () { copyBtn.textContent = "Copied"; setTimeout(function () { copyBtn.textContent = "Copy my edits"; }, 1500); };
      if (navigator.clipboard) navigator.clipboard.writeText(text).then(done, function () { prompt("Copy this:", text); });
      else prompt("Copy this:", text);
    });
    var restoreBtn = el("button", "rv-link", "Restore…");
    restoreBtn.type = "button";
    restoreBtn.title = "Paste a draft copied with \u201cCopy my edits\u201d: what it holds is added to this one";
    restoreBtn.addEventListener("click", function () {
      var text = prompt("Paste a draft copied with \u201cCopy my edits\u201d:");
      if (!text) return;
      try {
        var d = cleanDraft(JSON.parse(text));
        if (!d.items.length && !d.summary) throw new Error("not a draft");
        if (draft.summary.indexOf(d.summary) < 0) draft.summary += (draft.summary && "\n\n") + d.summary;
        var have = {}; draft.items.forEach(function (i) { have[i.id] = true; });
        var edits = [];
        d.items.forEach(function (i) {
          if (audit && i.kind === "suggestion") edits.push(i);
          else if (!have[i.id]) draft.items.push(i);
        });
        saveDraft(); renderCards();
        if (edits.length) restoreToFiles(edits);
      } catch (e) { alert("That isn't a copied draft."); }
    });
    backup.appendChild(copyBtn);
    if (nEdits && config.patchUrl) {
      // The site works the change out against the pull request's files and answers with a file: the page stays
      var patchBtn = el("button", "rv-link", "Download as .patch");
      patchBtn.type = "button";
      patchBtn.title = "Your edits as a patch file, to apply on the pull request's branch with git apply (comments aren't part of one)";
      patchBtn.addEventListener("click", function () { postForm(config.patchUrl, sendable()); });
      backup.appendChild(patchBtn);
    }
    backup.appendChild(restoreBtn);
    if (audit) {  // (the patch of an audit is git's own, of the checkout: see where config.patchUrl is emptied)
      var diffLink = el("a", "rv-link", "Download as .patch");
      diffLink.href = audit.patchUrl;
      diffLink.title = "Everything your checkout changes since the pull request's commit (git diff " + audit.head + ")";
      backup.appendChild(diffLink);
    }
    panel.appendChild(backup);

    var actions = el("div", "rv-actions");
    if (audit) {
      // Nothing is posted from an audit: the edits are files, to commit; a file's edits are never thrown away here
      if (n > nEdits) {
        var drop = el("button", "rv-btn rv-btn-quiet", "Discard comments");
        drop.type = "button";
        drop.addEventListener("click", function () {
          if (!confirm("Discard your " + (n - nEdits) + " pending comments? (Your files are left as they are.)")) return;
          draft.items = draft.items.filter(function (i) { return i.file; });
          saveDraft();
          renderCards();
        });
        actions.appendChild(drop);
      }
      panel.appendChild(el("p", "rv-panel-small", "To send these to the pull request: commit and push your files' " +
        "changes (after git audit-done), or use \u201cCopy my edits\u201d and \u201cRestore…\u201d on the live preview " +
        "to post them as suggestions and comments."));
      panel.appendChild(actions);
      return;
    }
    if (n) {
      var discard = el("button", "rv-btn rv-btn-quiet", "Discard all");
      discard.type = "button";
      discard.addEventListener("click", function () {
        if (!confirm("Discard all " + n + " pending comments?")) return;
        draft = { items: [], summary: "", submittedAt: null };
        saveDraft();
        renderCards();
      });
      actions.appendChild(discard);
    }
    var submit = el("button", "rv-btn" + (nEdits ? "" : " rv-btn-primary"), nEdits ? "Submit as review…" : "Submit review…");
    submit.type = "button";
    submit.disabled = !n && !(draft.summary || "").trim();
    submit.title = "Post your comments, and your edits as suggestions, as one GitHub review. You see exactly what will be posted first.";
    submit.addEventListener("click", submitReview);
    actions.appendChild(submit);
    if (nEdits && config.commitUrl) {
      var commit = el("button", "rv-btn rv-btn-primary", "Commit " + nEdits + " edit" + (nEdits === 1 ? "" : "s") + "…");
      commit.type = "button";
      commit.disabled = nConflicts > 0;
      if (nConflicts) commit.title = "Resolve the conflicts (in red) first";
      commit.title = "Commit your edits to the pull request's branch, as you. You see the diff first; needs push access.";
      commit.addEventListener("click", commitEdits);
      actions.appendChild(commit);
    }
    panel.appendChild(actions);

    if (threads && threads.outdated) {
      var older = el("a", "rv-panel-small", threads.outdated + " older comment" + (threads.outdated === 1 ? "" : "s") + " on GitHub aren't on these lines any more ↗");
      older.href = config.prUrl + "/files";
      older.target = "_blank";
      older.rel = "noopener noreferrer";
      panel.appendChild(older);
    }
  }
  function onThisPage(item) {
    return !!(article && article.querySelector('[data-rv-item="' + item.id + '"]'));
  }

  // A pasted draft's edits, in an audit: each is written to its file, one after another. One whose part isn't in
  // this preview as it was (the draft is of another commit) is left out, and said.
  function restoreToFiles(edits) {
    var failed = [], at = 0;
    function next() {
      if (at >= edits.length) {
        var n = edits.length - failed.length;
        toast(failed.length
          ? n + " of the " + edits.length + " edits " + (n === 1 ? "was" : "were") + " written to your files. Not written: " +
            failed.map(function (i) { return fileName(i.path) + " line " + i.start; }).join(", ") +
            ". There, the part isn't in this preview as it was when the edit was made, or your checkout has changed it already."
          : "All " + edits.length + " edit" + (edits.length === 1 ? " was" : "s were") + " written to your files.");
        return;
      }
      var i = edits[at++];
      auditPost({
        action: "set", path: i.path, start: i.start, end: i.end, hash: i.hash || "", was: i.original,
        replacement: i.replacement || "",
      }).catch(function () { failed.push(i); }).then(next);
    }
    next();
  }

  function postForm(url, payload) {
    var form = el("form");
    form.method = "post";
    form.action = url;
    [["draft", JSON.stringify(payload)], ["back", location.href.split("#")[0]]].forEach(function (kv) {
      var input = el("input");
      input.type = "hidden";
      input.name = kv[0];
      input.value = kv[1];
      form.appendChild(input);
    });
    document.body.appendChild(form);
    form.submit();
  }

  function commitEdits() {
    if (boxHasText()) return;
    postForm(config.commitUrl, {
      items: draft.items.filter(function (i) { return i.kind === "suggestion" && !i.applied; }).map(function (i) {
        var o = { id: i.id, kind: "suggestion", path: i.path, start: i.start, end: i.end, replacement: i.replacement };
        ["under", "hash", "original"].forEach(function (k) { if (i[k] != null && i[k] !== "") o[k] = i[k]; });
        return o;
      }),
    });
  }

  function toast(text) {
    var box = el("div", "rv-toast", text);
    document.body.appendChild(box);
    setTimeout(function () { box.remove(); }, 10000);
  }

  // ---- an edit or comment of the review that is on another page of the preview: the site says which, and the
  // browser goes there, to the card itself (#rv-item=<id>, taken up by arrive() on that page)
  function samePage(url) {
    var norm = function (path) {
      try { path = decodeURIComponent(path); } catch (e) { /* as it is */ }
      path = path.replace(/\/+$/, "");
      // (a section's own address shows its first subsection)
      var rest = basePath && path.indexOf(basePath) === 0 ? path.slice(basePath.length) : path;
      return rest.split("/").filter(Boolean).length === 2 ? path + "/intro" : path;
    };
    return norm(new URL(url, location.href).pathname) === norm(location.pathname);
  }
  function showCard(item) {
    var card = article && article.querySelector('[data-rv-item="' + item.id + '"]');
    if (!card) return false;
    panelOpen = false;
    renderBar();
    card.scrollIntoView({ block: "center", behavior: "smooth" });
    card.classList.add("rv-flash");
    setTimeout(function () { card.classList.remove("rv-flash"); }, 1200);
    return true;
  }
  function goToItsPage(item, link) {
    if (link.classList.contains("rv-panel-going")) return;
    link.classList.add("rv-panel-going");
    askWhere(item).then(function (said) {
      link.classList.remove("rv-panel-going");
      if (said.none) {
        toast("No page of this preview is built from " + fileName(item.path) + " any more, so that " +
          (item.kind === "suggestion" ? "edit" : "comment") + " can't be shown. Use Copy my edits to keep it, or Discard all to drop it.");
        return;
      }
      var to = said.url + "#rv-item=" + encodeURIComponent(item.id);
      if (!samePage(said.url)) { location.assign(to); return; }
      // It is on this page after all: the answer places it, or this page is older than the preview, and is loaded again
      placed[placeKey(item)] = said;
      renderCards();
      if (showCard(item)) return;
      history.replaceState(null, "", to);
      location.reload();
    }).catch(function () {
      link.classList.remove("rv-panel-going");
      toast("Couldn't find which page that is on. Try again in a moment.");
    });
  }
  var arriving = null;  // the item this page was opened for, until its card is there to scroll to
  (function () {
    var m = /^#rv-item=([A-Za-z0-9_-]+)$/.exec(location.hash);
    if (!m) return;
    arriving = { id: m[1], until: Date.now() + 15000 };
    history.replaceState(null, "", location.pathname + location.search);
    // The page is drawn again, and changes height, as the comments, the diff view, the maths and the pictures come
    // in: the card is kept in the middle meanwhile, unless the reader starts to scroll or click
    var again = setInterval(function () { if (arriving) arrive(); else clearInterval(again); }, 250);
    ["wheel", "touchstart", "mousedown", "keydown"].forEach(function (what) {
      addEventListener(what, function () { arriving = null; }, { once: true, passive: true });
    });
  })();
  function arrive() {
    if (!arriving || !article) return;
    if (Date.now() > arriving.until) { arriving = null; return; }
    var card = article.querySelector('[data-rv-item="' + arriving.id + '"]');
    if (!card) return;
    arriving.until = Math.min(arriving.until, Date.now() + 5000);  // (5 seconds from when it is first there)
    for (var d = card.closest("details"); d; d = d.parentElement && d.parentElement.closest("details")) d.open = true;
    card.scrollIntoView({ block: "center", behavior: "instant" });
    if (card === arriving.card) return;
    arriving.card = card;  // (drawn again, it lights up again)
    card.classList.add("rv-flash");
    setTimeout(function () { card.classList.remove("rv-flash"); }, 1600);
  }

  // The result page sends you back with #rv-committed=<ids>-<sha>: those edits are in the PR now. Or with
  // #rv-posted=<ids>: those comments are on it, and the overall comment
  function takeCommitted() {
    var m = /^#rv-(?:posted|committed)=([a-z0-9.]*)(?:-([0-9a-f]{7}))?$/.exec(location.hash);
    if (!m) return;
    var ids = m[1].split(".");
    // (what you changed after you submitted it, in another tab, isn't what was posted: that stays)
    if (!m[2] && draft.summary === draft.sent) draft.summary = "";
    if (!m[2]) draft.submittedAt = null;
    var before = draft.items.length;
    draft.items = draft.items.filter(function (i) { return ids.indexOf(i.id) < 0 || (!m[2] && !i.sent); });
    var n = before - draft.items.length;
    saveDraft();
    history.replaceState(null, "", location.pathname + location.search);
    var toast = el("div", "rv-toast", !m[2] ? "Your review is on the pull request, so it is out of your draft." :
      "Committed " + n + " edit" + (n === 1 ? "" : "s") + " as " + m[2] + ". This preview shows them once it has rebuilt from the new commit, in a few minutes.");
    document.body.appendChild(toast);
    setTimeout(function () { toast.remove(); }, 12000);
  }

  // The draft as it is sent to the site
  function sendable() {
    return {
      summary: draft.summary || "",
      items: draft.items.filter(function (i) { return !i.raw && !i.applied; }).map(function (i) {
        // With what its block was (hash, original): the site places it by that, not by line numbers that may be
        // from before the pull request's last push
        var o = { kind: i.kind, path: i.path, start: i.start, end: i.end };
        // ...and with its id and the kind of cell it is in, which the site doesn't use: the confirmation page hands
        // what it was sent back for "Copy my edits", and "Restore…" on a preview reads that
        ["id", "body", "quote", "line", "under", "hash", "original", "cellType"].forEach(function (k) { if (i[k] != null && i[k] !== "") o[k] = i[k]; });
        // (an edit's text goes even when it is empty: that edit removes its block)
        if (i.kind === "suggestion" && typeof i.replacement === "string") o.replacement = i.replacement;
        return o;
      }),
    };
  }
  function submitReview() {
    if (boxHasText()) return;
    var form = el("form");
    form.method = "post";
    form.action = config.startUrl;
    var payload = sendable();
    [["draft", JSON.stringify(payload)], ["back", location.href]].forEach(function (kv) {
      var input = el("input");
      input.type = "hidden";
      input.name = kv[0];
      input.value = kv[1];
      form.appendChild(input);
    });
    draft.submittedAt = new Date().toISOString();
    draft.sent = draft.summary;
    draft.items.forEach(function (i) { i.sent = true; });  // (an item saved again is a new one, without this)
    persist();
    document.body.appendChild(form);
    form.submit();
  }

  // ------------------------------------------------------------------ keep up with re-renders
  // chapter-nav.js swaps the article on navigation, and diff.js rebuilds it when its view is toggled. Re-scan
  // whenever the article in #content-area is one we haven't annotated.
  function refresh() {
    var art = currentArticle();
    if (openBox && !openBox.card.isConnected) { article = null; keepBox(); stopEditing(); }
    if (!art) { article = null; return; }
    // (a block can be replaced after it was scanned: a diagram is, once it is drawn)
    if (art === article && cells.length && cells.every(function (c) { return c.els.every(function (e) { return e.isConnected; }); })) return;
    article = art;
    article.classList.add("rv-article");
    setHover(null);
    scan(article);
    renderCards();
    renderBar();
  }
  var pending = null;
  var observer = new MutationObserver(function () {
    if (pending) return;
    pending = setTimeout(function () { pending = null; refresh(); }, 50);
  });
  var area = document.getElementById("content-area");
  if (area) observer.observe(area, { childList: true, subtree: true });
  document.addEventListener("arena:content-rendered", function () { setTimeout(refresh, 0); });
  // Another tab changed the draft: show it here too. Nothing here writes the draft back (see placeItem), so two
  // tabs can't keep waking each other up; and however fast the other tab writes, this one takes the draft in a
  // few times a second at most, as it is by then.
  var fromOtherTab = null;
  window.addEventListener("storage", function (ev) {
    if (ev.key !== DRAFT_KEY || ev.newValue === lastSaved) return;
    if (fromOtherTab) return;
    fromOtherTab = setTimeout(function () {
      fromOtherTab = null;
      var now = null;
      try { now = localStorage.getItem(DRAFT_KEY); } catch (e) { return; }
      if (now === lastSaved || now === stored()) return;
      lastSaved = now;
      draft = loadDraft();
      renderCards();
      renderBar();
    }, 150);
  });

  // Say in the banner that the page can be reviewed
  var controls = document.getElementById("diff-controls");
  if (controls) {
    var hint = el("button", "rv-banner-hint");
    hint.type = "button";
    hint.innerHTML = ICON.comment + "<span>Hover anything to comment or edit</span>";
    hint.title = "Your comments go to the pull request on GitHub";
    hint.addEventListener("click", function () { panelOpen = true; renderBar(); });
    controls.parentNode.insertBefore(hint, controls);
  }

  // Read-only view of how the page's blocks map to master-file lines, for checking that mapping
  window.arenaReviewUnits = function () {
    return cells.map(function (c) {
      var lines = masters[c.path];
      return { path: c.path, start: c.start, end: c.end, tag: c.els[0] && c.els[0].tagName,
               text: (c.els[0] && c.els[0].textContent || "").trim().slice(0, 60),
               source: lines ? lines.slice(c.start - 1, c.end) : null };
    });
  };

  // #rv-profile: a "Record 10 s" button that profiles this page in the reviewer's own browser and reports which
  // functions took the time (JS Self-Profiling API; the server must send "Document-Policy: js-profiling")
  if (/(^|[#&])rv-profile\b/.test(location.hash)) {
    var rec = el("button", "rv-btn rv-btn-primary rv-profile-btn", "Record 10 s");
    rec.type = "button";
    document.body.appendChild(rec);
    rec.addEventListener("click", function () {
      if (typeof window.Profiler !== "function") { alert("This browser can't profile pages (it needs Chrome or Edge)."); return; }
      var profiler;
      try { profiler = new window.Profiler({ sampleInterval: 10, maxBufferSize: 100000 }); }
      catch (e) { alert("Profiling isn't allowed on this page: " + e.message); return; }
      var longTasks = [], po = null;
      try {
        po = new PerformanceObserver(function (l) { l.getEntries().forEach(function (e) { longTasks.push(e.duration); }); });
        po.observe({ type: "longtask", buffered: false });
      } catch (e) { /* no long-task timing */ }
      var t0 = performance.now(), left = 10;
      rec.disabled = true;
      var tick = setInterval(function () { left--; rec.textContent = "Recording… " + left + " s (use the page as usual)"; }, 1000);
      rec.textContent = "Recording… 10 s (use the page as usual)";
      setTimeout(function () {
        clearInterval(tick);
        profiler.stop().then(function (trace) {
          if (po) po.disconnect();
          var secs = (performance.now() - t0) / 1000, busy = 0, self = {}, total = {};
          function frameName(i) {
            var f = trace.frames[i], res = f.resourceId != null ? trace.resources[f.resourceId] : "";
            return (f.name || "(anonymous)") + " @ " + String(res).split("/").pop() + ":" + (f.line || "?");
          }
          trace.samples.forEach(function (smp) {
            if (smp.stackId == null) return;
            busy++;
            var st = trace.stacks[smp.stackId], seen = {};
            var top = frameName(st.frameId);
            self[top] = (self[top] || 0) + 1;
            for (var x = st; x; x = x.parentId != null ? trace.stacks[x.parentId] : null) {
              var nm = frameName(x.frameId);
              if (!seen[nm]) { total[nm] = (total[nm] || 0) + 1; seen[nm] = 1; }
            }
          });
          function top(o, n) {
            return Object.keys(o).sort(function (a, b) { return o[b] - o[a]; }).slice(0, n)
              .map(function (k) { return "  " + String(o[k] * 10).padStart(6) + " ms  " + k; }).join("\n");
          }
          var report = [
            "rv-profile " + new Date().toISOString() + "  " + navigator.userAgent,
            "page: " + location.pathname + "  edits: " + draft.items.length + "  units: " + cells.length +
              "  DOM nodes: " + document.getElementsByTagName("*").length,
            "JS busy: " + (busy * 10 / 1000).toFixed(2) + " s of " + secs.toFixed(1) + " s (" +
              Math.round(busy * 10 / 10 / secs) + "% of the main thread)",
            "long tasks (>50 ms): " + longTasks.length + ", " + Math.round(longTasks.reduce(function (a, b) { return a + b; }, 0)) +
              " ms in all, longest " + Math.round(Math.max.apply(null, longTasks.concat([0]))) + " ms",
            "top functions by own time:", top(self, 15),
            "top functions including what they call:", top(total, 15),
          ].join("\n");
          var box = el("div", "rv-profile-report");
          var ta = el("textarea"); ta.value = report; ta.rows = 18; ta.readOnly = true;
          var copy = el("button", "rv-btn rv-btn-primary", "Copy report");
          copy.type = "button";
          copy.addEventListener("click", function () { ta.select(); navigator.clipboard.writeText(report).then(function () { copy.textContent = "Copied"; }); });
          var close = el("button", "rv-btn", "Close"); close.type = "button";
          close.addEventListener("click", function () { box.remove(); });
          box.appendChild(ta); box.appendChild(copy); box.appendChild(close);
          document.body.appendChild(box);
          rec.disabled = false; rec.textContent = "Record 10 s";
        });
      }, 10000);
    });
  }

  root.classList.add("rv-enabled");
  takeCommitted();
  refresh();
  renderBar();
  fetchThreads();
  if (audit) {
    // The checkout's files are read again every second, while this tab is in view
    setInterval(pollAudit, 1000);
    document.addEventListener("visibilitychange", pollAudit);
    pollAudit();
  }
})();
