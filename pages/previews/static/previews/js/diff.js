/**
 * diff.js — the PR-preview "diff" view: this page side by side with the same
 * page on the live site, differences highlighted like a git diff.
 *
 * Ported from iliad-team/iliad-intensive (public/diff.js); the block/word diff
 * and the alignment pass are theirs, the fetching and the wiring are ours.
 *
 * Loaded ONLY inside a PR preview (base.html adds the script when the view
 * passes a `preview`), and inert unless the page shows a section article and
 * the banner's #diff-toggle checkbox exists.
 *
 * How it works
 *   1. Fetch this section twice from the section API: the preview's copy
 *      (<base path>/api/<chapter>/<section>/) and the live site's
 *      (/api/<chapter>/<section>/). Both are this origin, and the API returns
 *      rendered HTML per subsection, so there is nothing to scrape. If the
 *      current subsection does not exist on main, the checkbox disables itself
 *      and says so.
 *   2. Render both (KaTeX, copy buttons) and split them into LEAF BLOCKS —
 *      paragraphs, headings, list items, display equations, code blocks,
 *      tables — by descending through containers (div, details, ul...) until
 *      an element has no block children. A display equation is keyed by its
 *      TeX source, everything else by its normalised text and where its links,
 *      pictures and embedded plots point.
 *   3. Sequence-diff the two block lists (common prefix/suffix stripped, then
 *      LCS). Unmatched blocks are removed (red, left) or added (green, right);
 *      a removed+added pair that share enough words is a MODIFIED pair, and
 *      gets a word-level diff inside (inline maths is one atomic token).
 *   4. Lay both articles out in two columns, then ALIGN them: for every matched
 *      pair, whichever side sits higher gets a spacer above it so the pair
 *      shares a row. Removed/added blocks therefore face a blank on the other
 *      side, exactly like GitHub's split view. Because the columns share the
 *      page's scroll, they stay in sync for free; "sync scroll" off gives each
 *      column its own scrollbar instead.
 *
 * Solutions (<details>) that contain a change are opened so the change shows.
 * Turning the view off re-renders the article from the preview's HTML.
 *
 * The two checkboxes are independent; the view is on when either is ticked.
 *   diff vs main on                    two columns, as above
 *   diff vs main on, in one column on  ONE COLUMN: this PR's column alone, at
 *       the usual width, read as a git diff: added blocks green, an edited
 *       block with the words it lost struck out in red in front of the green
 *       ones that replaced them, and the blocks main had that this PR drops
 *       put back where they were, in red (unify, mergeWords). "hide unchanged"
 *       folds it as it folds the two columns.
 *   diff vs main off, hide unchanged on   PR-ONLY: just this PR's column, at
 *       the usual width, its changes still tinted and the unchanged runs
 *       folded. Main is still fetched and diffed (that is how "unchanged" is
 *       known); its column is built but hidden (html.diff-pr-only), and
 *       nothing is aligned, since there is nothing beside it to line up with.
 *   both off                           the plain page.
 *
 * "hide unchanged" (off by default): the article's top-level blocks — paragraphs,
 * headings, whole exercise boxes, lists — that match on both sides fold away,
 * one block of context kept beside each change, one strip per run of blocks
 * under a heading, naming it and saying how many blocks it holds. Clicking a
 * strip unfolds that run; clicking it again folds it back. Unticking the box
 * shows everything. Folds go in both columns and are levelled like any
 * matched pair. Also ported from iliad-intensive (foldUnchanged).
 *
 * The site navigates client-side (chapter-nav.js swaps #content-area), so the
 * view follows the `arena:content-rendered` event rather than page loads.
 */
(function () {
  "use strict";

  var toggle = document.getElementById("diff-toggle");
  var syncBox = document.getElementById("diff-sync");
  var hideBox = document.getElementById("diff-hide");
  var oneBox = document.getElementById("diff-one");
  var status = document.getElementById("diff-status");
  var controls = document.getElementById("diff-controls");
  var contentArea = document.getElementById("content-area");
  if (!toggle || !controls) return;
  if (!contentArea) { controls.hidden = true; return; }

  var root = document.documentElement;
  var KEY = "arena.diff";
  var SYNC_KEY = "arena.diffSync";
  var HIDE_KEY = "arena.diffHide";
  var ONE_KEY = "arena.diffOne";
  var basePath = window.ARENA_BASE_PATH || "";

  var view = null;      // the two-column element, while the diff is showing
  var gen = 0;          // bumped by every enable/teardown; stale fetches check it
  var article = null;   // the live <article>, moved into the right column
  var prHtml = null;    // what to put back into it on teardown
  var fetches = {};     // api url -> promise of its JSON

  function store(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
  function load(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function say(msg) { if (status) status.textContent = msg || ""; }

  // ------------------------------------------------------------ fetch both sides
  // [chapterId, sectionId, subsectionId?] from the URL, preview prefix removed.
  function where() {
    var path = location.pathname;
    if (basePath && path.indexOf(basePath) === 0) path = path.slice(basePath.length);
    // Subsection ids are not always ASCII; the URL percent-encodes them.
    return path.split("/").filter(Boolean).map(function (part) {
      try { return decodeURIComponent(part); } catch (e) { return part; }
    });
  }
  function fetchSection(prefix, parts) {
    var url = prefix + "/api/" + parts[0] + "/" + parts[1] + "/";
    if (!fetches[url]) {
      fetches[url] = fetch(url, { credentials: "same-origin" }).then(function (r) {
        if (!r.ok) { var err = new Error("HTTP " + r.status); err.status = r.status; throw err; }
        return r.json();
      });
      fetches[url].catch(function () { delete fetches[url]; });
    }
    return fetches[url];
  }
  function pick(data, subsectionId) {
    var subs = (data && data.subsections) || [];
    if (!subsectionId) return subs[0] || null;
    for (var i = 0; i < subs.length; i++) if (subs[i].id === subsectionId) return subs[i];
    return null;
  }
  function fill(el, html) {
    el.innerHTML = html;
    if (window.renderMath) window.renderMath(el);
    if (window.addCodeCopyButtons) window.addCodeCopyButtons(el);
  }

  // ------------------------------------------------------------ leaf blocks
  var BLOCK = /^(P|DIV|SECTION|UL|OL|LI|DETAILS|SUMMARY|H[1-6]|BLOCKQUOTE|TABLE|PRE|FIGURE|HEADER|FOOTER|ASIDE|NAV|HR)$/;

  function isAtomic(el) {
    return el.matches(".katex-display, table, pre, figure, svg, img, hr, .mermaid");
  }
  function hasBlockChildren(el) {
    for (var c = el.firstElementChild; c; c = c.nextElementSibling) {
      if (BLOCK.test(c.tagName) || c.classList.contains("katex-display")) return true;
    }
    return false;
  }
  // A container may hold inline runs beside its block children (an <li> whose
  // text is followed by a nested <ul>). Wrap each such run so it is a leaf too.
  // The article itself (`top`) holds them as well: a paragraph that goes on
  // after a display equation is bare text there, with its links and code
  // beside it. There a run is wrapped only if it has text, and never takes in
  // a comment: the source-map markers stay between the article's blocks.
  function wrapInlineRuns(el, top) {
    var run = [];
    var flush = function () {
      // The copy button that right-sidebar.js hangs on a code block is chrome,
      // not content.
      var meaningful = run.some(function (n) {
        if (top) return n.nodeType === 3 && /\S/.test(n.nodeValue);
        return n.nodeType === 1 ? !n.matches(".code-copy-button") : /\S/.test(n.nodeValue);
      });
      if (meaningful) {
        var span = document.createElement("span");
        span.className = "diff-inline-run";
        run[0].parentNode.insertBefore(span, run[0]);
        run.forEach(function (n) { span.appendChild(n); });
      }
      run = [];
    };
    var kids = Array.prototype.slice.call(el.childNodes);
    kids.forEach(function (n) {
      var block = n.nodeType === 1 && (BLOCK.test(n.tagName) || n.classList.contains("katex-display") || n.classList.contains("diff-spacer"));
      if (block || (top && n.nodeType === 8)) flush(); else run.push(n);
    });
    flush();
  }
  function leaves(el, out) {
    for (var c = el.firstElementChild; c; c = c.nextElementSibling) {
      if (c.matches(".diff-spacer, .code-copy-button")) continue;  // chrome, not content
      if (isAtomic(c) || !hasBlockChildren(c)) out.push(c);
      else { wrapInlineRuns(c); leaves(c, out); }
    }
    return out;
  }
  // KaTeX keeps the TeX source in its MathML annotation.
  function tex(el) {
    var ann = el.querySelector("annotation");
    return ann ? ann.textContent : el.textContent;
  }
  function blockKey(el) {
    if (el.classList.contains("katex-display")) return "M" + tex(el);
    return el.tagName + ":" + (el.textContent || "").replace(/\s+/g, " ").trim() + targets(el);
  }
  // Where its links, pictures and embedded plots point: elsewhere is a change, though the text is the same. (Not
  // Colab links, which the preview rewrites, nor #links, which build() renames in main's copy; and a link to a page
  // of the course is the same link in the preview and on the site.)
  function targets(el) {
    return [el].concat(Array.prototype.slice.call(el.querySelectorAll("[src], [href]"))).map(function (e) {
      var to = (e.getAttribute("src") || e.getAttribute("href") || "")
        .replace(/^(https:\/\/learn\.arena\.education|\/pr-preview\/pr-\d+)(?=\/chapter)/, "");
      return /^(#|https:\/\/colab\.)/.test(to) ? "" : " " + to;
    }).join("");
  }

  // ------------------------------------------------------------ sequence diff
  // ops: ["=", i, j] | ["-", i, -1] | ["+", -1, j], in order.
  function diffSeq(a, b) {
    var n = a.length, m = b.length, pre = 0, suf = 0, i, j;
    while (pre < n && pre < m && a[pre] === b[pre]) pre++;
    while (suf < n - pre && suf < m - pre && a[n - 1 - suf] === b[m - 1 - suf]) suf++;
    var ops = [];
    for (i = 0; i < pre; i++) ops.push(["=", i, i]);
    var N = n - pre - suf, M = m - pre - suf;
    if (N && M && N * M <= 6e6) {
      var W = M + 1, L = new Uint32Array((N + 1) * W);
      for (i = N - 1; i >= 0; i--) {
        for (j = M - 1; j >= 0; j--) {
          L[i * W + j] = a[pre + i] === b[pre + j]
            ? L[(i + 1) * W + j + 1] + 1
            : Math.max(L[(i + 1) * W + j], L[i * W + j + 1]);
        }
      }
      i = 0; j = 0;
      while (i < N && j < M) {
        if (a[pre + i] === b[pre + j]) { ops.push(["=", pre + i, pre + j]); i++; j++; }
        else if (L[(i + 1) * W + j] >= L[i * W + j + 1]) { ops.push(["-", pre + i, -1]); i++; }
        else { ops.push(["+", -1, pre + j]); j++; }
      }
      while (i < N) ops.push(["-", pre + i++, -1]);
      while (j < M) ops.push(["+", -1, pre + j++]);
    } else {
      for (i = 0; i < N; i++) ops.push(["-", pre + i, -1]);
      for (j = 0; j < M; j++) ops.push(["+", -1, pre + j]);
    }
    for (i = 0; i < suf; i++) ops.push(["=", n - suf + i, m - suf + i]);
    return ops;
  }

  // Within each run of removed/added blocks, pair up the ones that are the
  // same kind of element and share enough words: those are edits, not a
  // deletion plus an unrelated insertion. Returns ops with "~" pairs.
  function words(el) {
    var set = {};
    (el.textContent || "").toLowerCase().split(/[^a-z0-9\\]+/).forEach(function (w) { if (w) set[w] = 1; });
    return set;
  }
  function similarity(a, b) {
    var wa = words(a), wb = words(b), inter = 0, union = 0, k;
    for (k in wa) { union++; if (wb[k]) inter++; }
    for (k in wb) { if (!wa[k]) union++; }
    return union ? inter / union : 0;
  }
  function pairEdits(ops, A, B) {
    var out = [], run = [];
    var flush = function () {
      if (!run.length) return;
      var dels = run.filter(function (o) { return o[0] === "-"; });
      var ins = run.filter(function (o) { return o[0] === "+"; });
      var cands = [];
      dels.forEach(function (d) {
        ins.forEach(function (n) {
          var a = A[d[1]], b = B[n[2]];
          if (a.tagName !== b.tagName) return;
          var s = a.classList.contains("katex-display") ? 0.5 : similarity(a, b);
          if (s >= 0.3) cands.push([s, d, n]);
        });
      });
      cands.sort(function (x, y) { return y[0] - x[0]; });
      var usedD = new Set(), usedI = new Set(), pair = new Map();
      cands.forEach(function (c) {
        if (usedD.has(c[1]) || usedI.has(c[2])) return;
        usedD.add(c[1]); usedI.add(c[2]); pair.set(c[1], c[2]);
      });
      dels.forEach(function (d) {
        if (pair.has(d)) out.push(["~", d[1], pair.get(d)[2]]);
        else out.push(d);
      });
      ins.forEach(function (n) { if (!usedI.has(n)) out.push(n); });
      run = [];
    };
    ops.forEach(function (o) {
      if (o[0] === "=") { flush(); out.push(o); } else run.push(o);
    });
    flush();
    return out;
  }

  // ------------------------------------------------------------ word diff
  function tokens(el) {
    var out = [];
    (function walk(n, to) {
      if (n.nodeType === 3) {
        var re = /\s+|\S+/g, m, t = n.nodeValue;
        while ((m = re.exec(t))) {
          out.push({ node: n, start: m.index, end: m.index + m[0].length, key: /^\s+$/.test(m[0]) ? " " : m[0] + to });
        }
      } else if (n.nodeType === 1) {
        if (n.classList.contains("katex")) { out.push({ el: n, key: "M" + tex(n) }); return; }
        if (n.tagName === "A") to = targets(n);  // (a link that goes elsewhere is another word)
        for (var c = n.firstChild; c; c = c.nextSibling) walk(c, to);
      }
    })(el, "");
    return out;
  }
  function applyMarks(toks, idxs, cls) {
    // Back to front: wrapping a range splits its text node, which would move
    // the offsets of every token after it in that node.
    for (var q = idxs.length - 1; q >= 0; q--) {
      var t = toks[idxs[q]];
      if (t.key === " ") continue;
      if (t.el) { t.el.classList.add(cls); continue; }
      var r = document.createRange();
      r.setStart(t.node, t.start); r.setEnd(t.node, t.end);
      var mark = document.createElement("mark");
      mark.className = cls;
      try { r.surroundContents(mark); } catch (e) {}
    }
  }
  function markWords(a, b) {
    var ta = tokens(a), tb = tokens(b);
    if (!ta.length || !tb.length || ta.length * tb.length > 4e6) return;
    var ops = diffSeq(ta.map(function (t) { return t.key; }), tb.map(function (t) { return t.key; }));
    var del = [], ins = [];
    ops.forEach(function (o) { if (o[0] === "-") del.push(o[1]); else if (o[0] === "+") ins.push(o[2]); });
    applyMarks(ta, del, "diff-del");
    applyMarks(tb, ins, "diff-ins");
  }

  // ------------------------------------------------------------ alignment
  function openDetails(el) {
    for (var d = el.closest("details"); d; d = d.parentElement && d.parentElement.closest("details")) d.open = true;
  }
  function mkSpacer() {
    var s = document.createElement("div");
    s.className = "diff-spacer";
    s.setAttribute("aria-hidden", "true");
    return s;
  }
  // Grow (or create) the spacer above `el`, hoisted out of any box `el` opens,
  // so the blank sits between boxes rather than inside one.
  function pad(el, colRoot, px) {
    var target = el;
    while (target.parentElement !== colRoot && !target.previousElementSibling) target = target.parentElement;
    var s = target.previousElementSibling;
    if (!(s && s.classList.contains("diff-spacer"))) {
      s = mkSpacer();
      target.parentNode.insertBefore(s, target);
      openDetails(s);
    }
    var h = Math.max(0, (parseFloat(s.style.height) || 0) + px);
    s.style.height = h + "px";
    // Hatch the blanks that stand in for a missing block; the few px that
    // only true-up margins around a spacer stay invisible.
    s.classList.toggle("diff-gap", h >= 20);
  }
  // One pass: measure every matched pair (no DOM writes), then pad whichever
  // side of each pair sits higher. Column shifts accumulate downwards, so the
  // predicted position of a pair is its measured top plus the padding already
  // added above it in its column.
  function settle(pairs, rootL, rootR) {
    // (not what is folded, or in a closed <details>, which has a size all the same)
    var rects = pairs.map(function (p) { return p[0].checkVisibility() && p[1].checkVisibility() && [p[0].getBoundingClientRect(), p[1].getBoundingClientRect()]; });
    // (from the top of each column: with "sync scroll" off they are scrolled apart)
    var accL = -rootL.getBoundingClientRect().top, accR = -rootR.getBoundingClientRect().top, moved = 0;
    pairs.forEach(function (p, k) {
      if (!rects[k]) return;
      var ra = rects[k][0], rb = rects[k][1];
      var d = (ra.top + accL) - (rb.top + accR);
      if (Math.abs(d) < 0.5) return;
      if (d > 0) { pad(p[1], rootR, d); accR += d; } else { pad(p[0], rootL, -d); accL += -d; }
      moved++;
    });
    return moved;
  }

  function topOf(el, root) {
    while (el && el.parentElement !== root) el = el.parentElement;
    return el;
  }

  // ------------------------------------------------------------ one column
  // "in one column": the PR's article alone, as a git diff reads. What main had and this PR drops is put back at
  // its place, in red: words inside the block they were in, whole blocks between their neighbours.

  // An edited block as one block: the words of `a` (main's) that `b` (the PR's) no longer has go into b, struck
  // out, in front of what took their place, and b's new words are marked. False if it can't be done (too long).
  function mergeWords(a, b) {
    var ta = tokens(a), tb = tokens(b);
    if (!ta.length || !tb.length || ta.length * tb.length > 4e6) return false;
    var ops = diffSeq(ta.map(function (t) { return t.key; }), tb.map(function (t) { return t.key; }));
    // A space between two changes is part of one change, not what separates two: "a shorter case" that became
    // "the same scenario" reads as one phrase struck out and one put in, not word by word
    var joins = ops.map(function (o, k) {
      return o[0] === "=" && ta[o[1]].key === " " && k > 0 && k < ops.length - 1 && ops[k - 1][0] !== "=" && ops[k + 1][0] !== "=";
    });
    // Between two tokens that both sides have, everything of a's is gone: one run, to go in front of b's first
    // new token there
    var gone = {}, added = {}, run = null, j = 0;
    var lose = function (i) {
      if (!run) {
        var at = j;
        while (at > 0 && added[at - 1]) at--;
        run = gone[at] = gone[at] || { from: i, to: i };
      }
      run.to = i;
    };
    ops.forEach(function (o, k) {
      if (joins[k]) { lose(o[1]); added[o[2]] = true; j = o[2] + 1; return; }
      if (o[0] === "=") { run = null; j = o[2] + 1; return; }
      if (o[0] === "+") { added[o[2]] = true; j = o[2] + 1; return; }
      lose(o[1]);
    });
    var struck = function (g) {  // main's tokens g.from..g.to, as they were, or null if they are nothing but space
      var k, only = true;
      for (k = g.from; k <= g.to; k++) if (ta[k].key !== " ") { only = false; break; }
      if (only) return null;
      var from = document.createRange(), first = ta[g.from], last = ta[g.to];
      if (first.el) from.setStartBefore(first.el); else from.setStart(first.node, first.start);
      if (last.el) from.setEndAfter(last.el); else from.setEnd(last.node, last.end);
      var del = document.createElement("del");
      del.className = "diff-gone";
      del.appendChild(from.cloneContents());
      Array.prototype.forEach.call(del.querySelectorAll("[id]"), function (e) { e.removeAttribute("id"); });
      Array.prototype.forEach.call(del.querySelectorAll(".katex"), function (e) { e.classList.add("diff-del"); });
      return del;
    };
    var put = function (q) {  // what went, in front of b's token q (or after its last)
      var del = gone[q] && struck(gone[q]);
      if (!del) return;
      var t = tb[q], into = document.createRange();
      if (t) { if (t.el) into.setStartBefore(t.el); else into.setStart(t.node, t.start); }
      else { var last = tb[tb.length - 1]; if (last.el) into.setStartAfter(last.el); else into.setStart(last.node, last.end); }
      into.collapse(true);
      into.insertNode(del);
    };
    // Back to front: a wrapped or inserted range splits its text node, which would move every later offset in it
    put(tb.length);
    for (var q = tb.length - 1; q >= 0; q--) {
      var t = tb[q];
      if (added[q] && t.el) t.el.classList.add("diff-ins");
      else if (added[q]) {
        // One mark for a run of new words in the same piece of text, the spaces between them included
        var p = q;
        while (p > 0 && added[p - 1] && !tb[p - 1].el && tb[p - 1].node === t.node && !gone[p]) p--;
        var lo = p, hi = q;
        while (lo < hi && tb[lo].key === " ") lo++;
        while (hi > lo && tb[hi].key === " ") hi--;
        if (tb[lo].key !== " ") {
          var r = document.createRange();
          r.setStart(t.node, tb[lo].start); r.setEnd(t.node, tb[hi].end);
          var mark = document.createElement("mark");
          mark.className = "diff-ins";
          try { r.surroundContents(mark); } catch (e) {}
        }
        for (var k = q; k > p; k--) put(k);  // (none, but for a run cut short by one)
        q = p;
      }
      put(q);
    }
    return true;
  }

  // Where a node goes when it is put in front of `el`: in front of the source-map marker (a comment) that says
  // which lines of the master `el` came from, so the marker still stands directly before its own block.
  function beforeWithItsMarker(el) {
    var ref = el;
    for (var p = el.previousSibling; p; p = p.previousSibling) {
      if (p.nodeType === 8) { ref = p; continue; }
      if (p.nodeType === 3 && !/\S/.test(p.nodeValue)) continue;
      break;
    }
    return ref;
  }

  // Put what this PR removes into the PR's column, where it was. `olds` are main's halves of edited pairs that
  // couldn't be merged word by word (a table, an equation, a figure): each goes directly above its new version.
  function unify(ops, A, B, base, art, olds) {
    var removed = new Set(), partner = new Map(), order = new Map();
    A.forEach(function (el, i) { order.set(el, i); });
    ops.forEach(function (o) {
      if (o[0] === "-") removed.add(A[o[1]]);
      else if (o[0] !== "+") partner.set(A[o[1]], B[o[2]]);
    });
    olds.forEach(function (pair) {
      pair[0].classList.add("diff-from-main");
      var here = pair[1].parentElement === art ? beforeWithItsMarker(pair[1]) : pair[1];
      here.parentNode.insertBefore(pair[0], here);
    });
    if (!removed.size) return;
    // How many leaves each of main's containers holds, and how many of them are removed
    var total = new Map(), gone = new Map();
    A.forEach(function (leaf) {
      for (var p = leaf.parentElement; p && p !== base; p = p.parentElement) {
        total.set(p, (total.get(p) || 0) + 1);
        if (removed.has(leaf)) gone.set(p, (gone.get(p) || 0) + 1);
      }
    });
    var allGone = function (el) { return removed.has(el) || (total.has(el) && total.get(el) === gone.get(el)); };
    var kept = function (el) { return partner.has(el) || (total.has(el) && total.get(el) > (gone.get(el) || 0)); };
    // A removed leaf stands for the largest thing removed with it: a list all of whose items went is one unit
    var units = [], seen = new Set();
    A.forEach(function (leaf) {
      if (!removed.has(leaf)) return;
      var unit = leaf;
      while (unit.parentElement && unit.parentElement !== base && allGone(unit.parentElement)) unit = unit.parentElement;
      if (!seen.has(unit)) { seen.add(unit); units.push(unit); }
    });
    var keptLeaf = function (el, last) {  // the first (or last) leaf in `el` that the PR still has
      if (partner.has(el)) return el;
      var found = null;
      A.forEach(function (leaf) { if (partner.has(leaf) && el.contains(leaf) && (last || !found)) found = leaf; });
      return found;
    };
    // The PR's counterpart of `sibling` (a child of main's container P that the PR still has), if the PR nests
    // it the same way
    var counterpart = function (sibling, P, last) {
      var leaf = keptLeaf(sibling, last), x = leaf && partner.get(leaf);
      for (var up = leaf; x && up !== sibling; up = up.parentElement) x = x.parentElement === art ? null : x.parentElement;
      if (!x || !x.parentElement) return null;
      var same = P === base ? x.parentElement === art : x.parentElement !== art && x.parentElement.tagName === P.tagName;
      return same ? x : null;
    };
    var tail = new Map();  // what was last put after a block: the next one removed after the same block follows it
    var after = function (x, unit) {
      var ref = tail.get(x) || x;
      ref.parentNode.insertBefore(unit, ref.nextSibling);
      tail.set(x, unit);
    };
    var leafRange = function (unit) {  // the positions among main's leaves of the unit's first and last
      if (order.has(unit)) return [order.get(unit), order.get(unit)];
      var lo = -1, hi = -1;
      A.forEach(function (leaf, i) { if (unit.contains(leaf)) { if (lo < 0) lo = i; hi = i; } });
      return [lo, hi];
    };
    units.forEach(function (unit) {
      var P = unit.parentElement, sib, x = null, where = "";
      for (sib = unit.previousElementSibling; sib && !x; sib = sib.previousElementSibling) {
        if (kept(sib)) { x = counterpart(sib, P, true); where = "after"; break; }
      }
      if (!x) {
        for (sib = unit.nextElementSibling; sib && !x; sib = sib.nextElementSibling) {
          if (kept(sib)) { x = counterpart(sib, P, false); where = "before"; break; }
        }
      }
      var piece = unit;
      if (!x) {
        // Its place in the PR isn't nested as it was in main: between the top-level blocks around it instead
        if (unit.tagName === "LI" && /^(UL|OL)$/.test(P.tagName)) { piece = P.cloneNode(false); piece.removeAttribute("id"); }
        else if (!BLOCK.test(unit.tagName) && !unit.classList.contains("katex-display")) piece = document.createElement("div");
        if (piece !== unit) piece.appendChild(unit);
        var range = leafRange(unit), i;
        for (i = range[0] - 1; i >= 0 && !x; i--) if (partner.has(A[i])) { x = topOf(partner.get(A[i]), art); where = "after"; }
        for (i = range[1] + 1; i < A.length && !x; i++) if (partner.has(A[i])) { x = topOf(partner.get(A[i]), art); where = "before"; }
      }
      piece.classList.add("diff-from-main");
      if (!x) art.insertBefore(piece, art.firstChild);
      else if (where === "after") after(x, piece);
      else { var ref = x.parentElement === art ? beforeWithItsMarker(x) : x; ref.parentNode.insertBefore(piece, ref); }
      openDetails(piece);
    });
  }

  // ------------------------------------------------------------ hide unchanged
  var CONTEXT = 1;                     // unchanged top-level blocks kept beside a change
  function isHeading(el) { return /^H[1-6]$/.test(el.tagName); }
  // Fold at the level of the article's TOP-LEVEL blocks — a paragraph, a
  // heading, a whole exercise box, a list — not the leaves inside them, so an
  // unchanged stretch vanishes with its chrome instead of leaving empty boxes
  // and lone headings behind. A PR top corresponds to the base top that holds
  // the other half of any matched leaf pair inside it; a top is foldable when
  // nothing in it changed. Runs of foldable tops keep CONTEXT blocks beside
  // each change and fold the rest, one strip per heading (a heading starts a
  // new strip and names it). The article's two ends have no change beyond
  // them, so they keep no context. Returns the number of tops hidden; the
  // strips are pushed onto `pairs` so settle() keeps them level.
  function foldUnchanged(ops, A, B, pairs, realign, rootA, rootB) {
    var CHANGED = ".diff-removed, .diff-added, .diff-modified";
    var changedIn = function (top) { return top.matches(CHANGED) || !!top.querySelector(CHANGED); };
    var partner = new Map();           // PR top -> base top
    ops.forEach(function (o) {
      if (o[0] !== "=") return;
      var ta = topOf(A[o[1]], rootA), tb = topOf(B[o[2]], rootB);
      if (ta && tb && !partner.has(tb)) partner.set(tb, ta);
    });
    var tops = function (root) {
      return Array.prototype.filter.call(root.children, function (t) { return !t.classList.contains("diff-spacer"); });
    };
    var idxA = new Map();
    tops(rootA).forEach(function (t, i) { idxA.set(t, i); });
    var hidden = 0, run = [], lastA = -1, sawChange = false;

    var foldSegment = function (seg) {                 // seg: [[prTop, baseTop], …]
      var head = isHeading(seg[0][0]) ? seg[0][0].textContent.replace(/\s+/g, " ").trim() : null;
      var n = seg.length - (head ? 1 : 0);             // blocks besides the heading
      if (head ? n < 1 : n < 2) return;                // nothing worth a strip
      var els = [];
      seg.forEach(function (p) { els.push(p[0], p[1]); });
      var folded = true;
      var mk = function (before) {
        var f = document.createElement("div");
        f.className = "diff-fold";
        f.setAttribute("role", "button");
        f.tabIndex = 0;
        before.parentNode.insertBefore(f, before);
        return f;
      };
      var fb = mk(seg[0][0]), fa = mk(seg[0][1]);
      // The strip stays either way and toggles the run: the same click that
      // shows the blocks hides them again. Both columns' strips are a matched
      // pair, so their row is re-levelled with the rest after each toggle.
      var apply = function () {
        els.forEach(function (el) { el.classList.toggle("diff-hidden", folded); });
        var text = "⋯ " + (head ? "§ " + head + " — " : "") +
          n + " unchanged block" + (n === 1 ? "" : "s") +
          (folded ? " — click to show" : " shown — click to hide");
        fa.textContent = text; fb.textContent = text;
        fa.classList.toggle("diff-fold-open", !folded);
        fb.classList.toggle("diff-fold-open", !folded);
      };
      var toggleRun = function () { folded = !folded; apply(); realign(); };
      apply();
      [fa, fb].forEach(function (f) {
        f.addEventListener("click", toggleRun);
        f.addEventListener("keydown", function (e) {
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggleRun(); }
        });
      });
      pairs.push([fa, fb]);
      hidden += seg.length;
    };
    var flush = function (atEnd) {
      // Context after a change is worth keeping when it is prose; a heading
      // there only names the next stretch, which its strip does already, so
      // it folds with it. Context BEFORE a change stays whatever it is — a
      // heading there says which part the change sits in.
      var lead = !sawChange || (run.length && isHeading(run[0][0])) ? 0 : CONTEXT;
      var inner = run.slice(lead, run.length - (atEnd ? 0 : CONTEXT));
      run = [];
      if (!inner.length) return;
      var seg = [];
      inner.forEach(function (p) {
        if (isHeading(p[0]) && seg.length) { foldSegment(seg); seg = []; }
        seg.push(p);
      });
      foldSegment(seg);
    };
    tops(rootB).forEach(function (tb) {
      var ta = partner.get(tb);
      // Foldable: unchanged on both sides, and its partner follows the previous
      // one in the base column, so the two columns fold the same stretch.
      if (ta && !changedIn(tb) && !changedIn(ta) && idxA.get(ta) > lastA) {
        run.push([tb, ta]);
        lastA = idxA.get(ta);
        return;
      }
      flush(false);
      sawChange = true;
      if (ta && idxA.has(ta)) lastA = Math.max(lastA, idxA.get(ta));
    });
    flush(true);
    return hidden;
  }

  // ------------------------------------------------------------ build / teardown
  function column(label, cls, content) {
    var col = document.createElement("div");
    col.className = "diff-col " + cls;
    var head = document.createElement("div");
    head.className = "diff-col-head";
    head.textContent = label;
    col.appendChild(head);
    col.appendChild(content);
    return col;
  }

  function build(baseHtml) {
    var base = document.createElement("article");
    base.className = "markdown-content";
    fill(base, baseHtml);
    // Its ids and #links must not collide with (or jump to) the PR column.
    Array.prototype.forEach.call(base.querySelectorAll("[id]"), function (e) { e.id = "base-" + e.id; });
    Array.prototype.forEach.call(base.querySelectorAll('a[href^="#"]'), function (a) {
      a.setAttribute("href", "#base-" + a.getAttribute("href").slice(1));
    });
    // Start the PR side from the same clean render as the base side.
    fill(article, prHtml);

    var prOnly = !toggle.checked;
    // (until you choose: one column where two would be a few words wide each, as on a phone)
    if (oneBox && load(ONE_KEY) === null) oneBox.checked = contentArea.clientWidth < 600;
    var oneColumn = !prOnly && !!(oneBox && oneBox.checked);
    view = document.createElement("div");
    view.className = "diff-view";
    article.parentNode.insertBefore(view, article);
    view.appendChild(column("main (live site)", "diff-col-base", base));
    view.appendChild(column("this pull request", "diff-col-pr", article));
    root.classList.add("diff-open");
    root.classList.toggle("diff-pr-only", prOnly);
    root.classList.toggle("diff-one-column", oneColumn);

    wrapInlineRuns(base, true);
    wrapInlineRuns(article, true);
    var A = leaves(base, []), B = leaves(article, []);
    var ops = pairEdits(diffSeq(A.map(blockKey), B.map(blockKey)), A, B);
    var pairs = [], removed = 0, added = 0, modified = 0, olds = [];
    ops.forEach(function (o) {
      if (o[0] === "=") { pairs.push([A[o[1]], B[o[2]]]); return; }
      if (o[0] === "-") { A[o[1]].classList.add("diff-removed"); openDetails(A[o[1]]); removed++; return; }
      if (o[0] === "+") { B[o[2]].classList.add("diff-added"); openDetails(B[o[2]]); added++; return; }
      var a = A[o[1]], b = B[o[2]];
      a.classList.add("diff-modified"); b.classList.add("diff-modified");
      openDetails(a); openDetails(b);
      modified++;
      // In one column, text and code read as one block with its lost words struck out; anything else that was
      // edited (a table, an equation, a figure) shows the old one above the new
      var whole = isAtomic(a) && !a.matches("pre");
      if (oneColumn && !whole && mergeWords(a, b)) { b.classList.add("diff-merged"); return; }
      if (!a.classList.contains("katex-display")) markWords(a, b);
      if (oneColumn) { olds.push([a, b]); b.classList.add("diff-new-below"); } else pairs.push([a, b]);
    });
    if (oneColumn) unify(ops, A, B, base, article, olds);
    var built = view;
    var align = function () {
      if (view !== built || prOnly || oneColumn) return;
      // Spacers only ever grow, so they are re-derived from a clean slate each time.
      Array.prototype.forEach.call(view.querySelectorAll(".diff-spacer"), function (s) { s.remove(); });
      // settle() accumulates shifts down the column, so the pairs must be in
      // column order — the folds were appended after the matched pairs.
      pairs.sort(function (x, y) { return x[0].getBoundingClientRect().top - y[0].getBoundingClientRect().top; });
      // (again while margins stop collapsing around new spacers)
      for (var n = 0; n < 6 && settle(pairs, base, article); n++);
    };
    var hidden = hideBox && hideBox.checked
      ? foldUnchanged(ops, A, B, pairs, align, base, article)
      : 0;
    say((removed + added + modified
      ? "−" + removed + " +" + added + " ~" + modified + " blocks"
      : "no differences in this subsection") + (hidden ? " · " + hidden + " unchanged hidden" : ""));

    // Now, and again whenever a column's height changes: fonts, images, diagrams, a dropdown, the window's width.
    align();
    var soon, watch = new ResizeObserver(function () { clearTimeout(soon); soon = setTimeout(align, 100); });
    watch.observe(base);
    watch.observe(article);
  }

  // Put the article back where it was, rendered afresh. If chapter-nav has
  // already replaced #content-area's contents, the view is gone with them and
  // there is nothing to restore.
  function teardown() {
    if (view && view.parentNode) {
      fill(article, prHtml);
      view.parentNode.replaceChild(article, view);
    }
    view = null;
    gen++;
    root.classList.remove("diff-open", "diff-pr-only", "diff-one-column");
    say("");
  }

  // ------------------------------------------------------------ controls
  function active() { return toggle.checked || !!(hideBox && hideBox.checked); }

  function enable() {
    var parts = where();
    article = contentArea.querySelector("article.markdown-content");
    if (parts.length < 2 || !article) { say(""); return; }
    say("loading main…");
    var mineGen = ++gen;
    // (main has no such page when the PR adds the day: nothing to compare with, which isn't an error)
    var mains = fetchSection("", parts).catch(function (err) { if (err.status === 404) return null; throw err; });
    Promise.all([fetchSection(basePath, parts), mains]).then(function (both) {
      // Navigated away, or the boxes changed (which rebuilds), while loading.
      if (mineGen !== gen || !active() || where().join("/") !== parts.join("/")) return;
      if (!article.isConnected) return;
      if (!both[1]) { say("no diff: this page is new on this PR"); return; }
      var mine = pick(both[0], parts[2]), theirs = pick(both[1], parts[2]);
      if (!mine) { say("no diff: subsection not found"); return; }
      if (!theirs) { say("no diff: subsection is new on this PR"); return; }
      prHtml = mine.html;
      build(theirs.html);
    }).catch(function (err) {
      if (mineGen === gen) say("no diff: " + err.message);
    });
  }

  // Which columns show and what folds are decided while the view is built,
  // so any change rebuilds it (both sections are already fetched).
  function refresh() {
    teardown();
    if (active()) enable();
  }

  toggle.addEventListener("change", function () {
    store(KEY, toggle.checked ? "1" : "0");
    refresh();
  });

  // Client-side navigation rendered a new subsection.
  document.addEventListener("arena:content-rendered", refresh);

  // A link of the table of contents to a heading that is folded away: open its fold, and go there at once
  // (levelling the columns again stops a smooth scroll in Safari)
  document.addEventListener("click", function (ev) {
    var link = ev.target.closest(".toc-link"), to = link && document.getElementById(link.getAttribute("href").slice(1));
    var at = to && to.closest(".diff-hidden");
    while (at && !at.classList.contains("diff-fold")) at = at.previousElementSibling;
    if (at) { at.click(); to.scrollIntoView({ behavior: "instant" }); }
  }, true);

  if (syncBox) {
    var applySync = function () {
      root.classList.toggle("diff-unsync", !syncBox.checked);
      store(SYNC_KEY, syncBox.checked ? "1" : "0");
    };
    if (load(SYNC_KEY) === "0") syncBox.checked = false;
    applySync();
    syncBox.addEventListener("change", applySync);
  }

  if (oneBox) {
    if (load(ONE_KEY) === "1") oneBox.checked = true;
    oneBox.addEventListener("change", function () {
      store(ONE_KEY, oneBox.checked ? "1" : "0");
      refresh();
    });
  }

  if (hideBox) {
    if (load(HIDE_KEY) === "1") hideBox.checked = true;
    hideBox.addEventListener("change", function () {
      store(HIDE_KEY, hideBox.checked ? "1" : "0");
      refresh();
    });
  }

  if (load(KEY) === "1") toggle.checked = true;
  if (active()) enable();
})();
