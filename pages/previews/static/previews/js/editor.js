/**
 * editor.js — the editor that "Edit" opens in place of a block on a PR preview page (review.js uses it).
 *
 * It shows the master file's text for the block, coloured as code is on the page, at its full height: the page
 * scrolls, not a box. The lines the pull request changes are tinted. What you change is marked more strongly, as you
 * type: a line you added or changed in green, with the characters you changed darker, and a red bar with a count
 * where you removed lines. Click a marked line's number to see what was there, and to put it back.
 *
 * It is a <textarea>, so typing, selection, undo, paste and input methods are the browser's own. Its text is
 * transparent, and it lies exactly over a copy of the text which carries the colours. For the two to line up, every
 * character must be as wide in the copy as in the textarea: one monospace font, and no bold, italic or ligatures
 * (so a keyword has the page's colour, not its weight).
 *
 *   window.arenaReviewEditor = { create, diffView, tokenize, diffLines }
 */
(function () {
  "use strict";

  function esc(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }
  function wordSet(s) {
    var o = Object.create(null);
    s.split(" ").forEach(function (w) { o[w] = 1; });
    return o;
  }

  // ------------------------------------------------------------------ colours: [class, text] pairs
  // Python's classes are the ones Pygments gives, so the page's own theme (pygments.css) colours them.
  var KEYWORD = wordSet("as assert async await break case class continue def del elif else except finally for global " +
    "if lambda match nonlocal pass raise return try while with yield");
  var NAMESPACE = wordSet("import from");
  var CONSTANT = wordSet("True False None");
  var WORD_OP = wordSet("and or not in is");
  var PSEUDO = wordSet("self cls");
  var BUILTIN = wordSet("abs all any bool bytes callable dict dir divmod enumerate filter float format frozenset " +
    "getattr hasattr hash id input int isinstance issubclass iter len list map max min next object open ord pow " +
    "print property range repr reversed round set setattr slice sorted staticmethod classmethod str sum super tuple " +
    "type vars zip");
  // A master's own markers, which decide what the page and the notebooks show
  var DIRECTIVE = /^#\s*(?:(?:END\s+)?(?:SOLUTION|EXERCISE|HIDE|PY|COLAB)\b|!\s*(?:CELL TYPE|FILTERS|TAGS):)/;
  var PYTHON = new RegExp([
    "(#[^\\n]*)",                                             // 1 a comment
    "((?:[rRbBuUfF]{1,2})?(?:\"\"\"|'''))",                     // 2 the start of a triple-quoted string
    "((?:[rRbBuUfF]{1,2})?\"(?:\\\\.|[^\"\\\\\\n])*\"?)",      // 3 "a string"
    "((?:[rRbBuUfF]{1,2})?'(?:\\\\.|[^'\\\\\\n])*'?)",         // 4 'a string'
    "((?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|\\d[\\d_]*(?:\\.[\\d_]*)?(?:[eE][+-]?\\d+)?[jJ]?)(?![A-Za-z_]))",  // 5 a number
    "([A-Za-z_][A-Za-z0-9_]*)",                               // 6 a name
    "(@)",                                                    // 7
    "([-+*/%=<>!&|^~:]+)",                                    // 8 operators
    "([()\\[\\]{},.;])",                                      // 9 punctuation
    "([ \\t]+|\\n)",                                          // 10 space
    "([\\s\\S])",                                             // 11 anything else
  ].join("|"), "g");

  function python(text) {
    var out = [], m, after = "", lineStart = true;
    PYTHON.lastIndex = 0;
    while ((m = PYTHON.exec(text))) {
      var t = m[0], cls = "";
      if (m[1] != null) {
        cls = DIRECTIVE.test(t) ? "rv-t-directive" : "c1";
      } else if (m[2] != null) {
        // ...to its end, which may be many lines on (or never: then the rest is the string)
        var quote = t.slice(-3), at = PYTHON.lastIndex, end = -1;
        while (end < 0) {
          var k = text.indexOf(quote, at);
          if (k < 0) break;
          var slashes = 0;
          while (k - 1 - slashes >= 0 && text[k - 1 - slashes] === "\\") slashes++;
          if (slashes % 2 === 0) end = k + 3; else at = k + 1;
        }
        if (end < 0) end = text.length;
        t = text.slice(m.index, end);
        PYTHON.lastIndex = end;
        cls = quote === '"""' ? "s2" : "s1";
      } else if (m[3] != null) { cls = "s2"; }
      else if (m[4] != null) { cls = "s1"; }
      else if (m[5] != null) { cls = /[.eEjJ]/.test(t) && !/^0[xX]/.test(t) ? "mf" : "mi"; }
      else if (m[6] != null) {
        if (after === "def") cls = "nf";
        else if (after === "class") cls = "nc";
        else if (KEYWORD[t]) cls = "k";
        else if (NAMESPACE[t]) cls = "kn";
        else if (CONSTANT[t]) cls = "kc";
        else if (WORD_OP[t]) cls = "ow";
        else if (PSEUDO[t]) cls = "bp";
        else if (BUILTIN[t]) cls = "nb";
        else cls = "n";
      } else if (m[7] != null) {
        // A decorator is an @ that starts its line; anywhere else it multiplies matrices
        var name = lineStart && /^@[A-Za-z_][\w.]*/.exec(text.slice(m.index));
        if (name) { t = name[0]; PYTHON.lastIndex = m.index + t.length; cls = "nd"; } else { cls = "o"; }
      } else if (m[8] != null) { cls = "o"; }
      else if (m[9] != null) { cls = "p"; }
      out.push([cls, t]);
      if (t === "\n") lineStart = true; else if (m[10] == null) lineStart = false;
      if (m[10] == null) after = m[6] != null ? t : "";
    }
    return out;
  }

  // Markdown, by line: enough to find your way about the source (headings, code, maths, HTML, links)
  var INLINE = new RegExp([
    "(`+)(?:(?!\\1)[^\\n])+?\\1",                    // `code`
    "(\\$\\$?)(?:\\\\.|[^$\\\\\\n])+?\\2",           // $maths$
    "(<!--[^\\n]*?-->|</?[A-Za-z][^>\\n]*>)",        // 3 HTML
    "(\\*\\*(?=\\S)(?:[^*\\n]|\\*(?!\\*))+?\\*\\*)", // 4 **strong**
    "(!?\\[)([^\\]\\n]*)(\\]\\()([^)\\n]*)(\\))",    // 5-9 [a link](to)
  ].join("|"), "g");

  function inline(line, out) {
    var lead = /^(\s*(?:>\s?)+|\s*(?:[-*+]|\d+[.)])\s+)/.exec(line);
    var from = 0, m;
    if (/^\s{0,3}#{1,6}\s/.test(line)) { out.push(["rv-t-head", line]); return; }
    if (lead) { out.push(["rv-t-mark", lead[0]]); from = lead[0].length; }
    INLINE.lastIndex = from;
    while ((m = INLINE.exec(line))) {
      if (m.index > from) out.push(["", line.slice(from, m.index)]);
      if (m[1] != null) out.push(["rv-t-code", m[0]]);
      else if (m[2] != null) out.push(["rv-t-math", m[0]]);
      else if (m[3] != null) out.push(["rv-t-tag", m[0]]);
      else if (m[4] != null) out.push(["rv-t-strong", m[0]]);
      else {
        out.push(["rv-t-mark", m[5]]);
        if (m[6]) out.push(["rv-t-link", m[6]]);
        out.push(["rv-t-mark", m[7]]);
        if (m[8]) out.push(["rv-t-url", m[8]]);
        out.push(["rv-t-mark", m[9]]);
      }
      from = INLINE.lastIndex;
    }
    if (from < line.length) out.push(["", line.slice(from)]);
  }

  function markdown(text) {
    var lines = text.split("\n"), rows = [], i = 0;  // rows[k]: the pieces of line k
    while (i < lines.length) {
      var open = /^(\s*)(`{3,}|~{3,})\s*([\w+-]*)/.exec(lines[i]);
      if (!open) {
        var row = [];
        inline(lines[i], row);
        rows.push(row);
        i++;
        continue;
      }
      rows.push([["rv-t-fence", lines[i]]]);
      i++;
      var body = [];
      while (i < lines.length) {
        var close = /^\s*(`{3,}|~{3,})\s*$/.exec(lines[i]);
        if (close && close[1][0] === open[2][0] && close[1].length >= open[2].length) break;
        body.push(lines[i]);
        i++;
      }
      if (body.length && /^(python|py|python3)$/i.test(open[3])) {
        byLine(python(body.join("\n"))).forEach(function (r) { rows.push(r); });
      } else {
        body.forEach(function (l) { rows.push(l ? [["rv-t-code", l]] : []); });
      }
      if (i < lines.length) { rows.push([["rv-t-fence", lines[i]]]); i++; }  // (a fence may never be closed)
    }
    var out = [];
    rows.forEach(function (r, k) {
      if (k) out.push(["", "\n"]);
      Array.prototype.push.apply(out, r);
    });
    return out;
  }

  function tokenize(text, mode) { return mode === "python" ? python(text) : markdown(text); }

  // The tokens of each line (a token over several lines, a docstring say, is in each of them)
  function byLine(tokens) {
    var lines = [[]];
    tokens.forEach(function (tok) {
      var parts = tok[1].split("\n");
      for (var k = 0; k < parts.length; k++) {
        if (k) lines.push([]);
        if (parts[k]) lines[lines.length - 1].push([tok[0], parts[k]]);
      }
    });
    return lines;
  }
  // One line as HTML; the characters from c0 up to c1 (the ones changed) inside <mark>
  function lineHtml(tokens, c0, c1) {
    var html = "", col = 0;
    function span(cls, text, marked) {
      var s = cls ? '<span class="' + cls + '">' + esc(text) + "</span>" : esc(text);
      return marked ? '<mark class="rv-ed-chars">' + s + "</mark>" : s;
    }
    tokens.forEach(function (tok) {
      var text = tok[1], start = col, end = col + text.length;
      col = end;
      if (c0 == null || c1 <= start || end <= c0) { html += span(tok[0], text, false); return; }
      var a = Math.max(c0, start) - start, b = Math.min(c1, end) - start;
      if (a > 0) html += span(tok[0], text.slice(0, a), false);
      html += span(tok[0], text.slice(a, b), true);
      if (b < text.length) html += span(tok[0], text.slice(b), false);
    });
    return html;
  }

  // ------------------------------------------------------------------ what you changed
  // How much of the shorter of two lines is still there at the ends of the other (indentation aside): a line with a
  // comment added after it, or a name changed in the middle, is the same line changed
  function alike(a, b) {
    a = a.trim(); b = b.trim();
    var n = Math.min(a.length, b.length), p = 0, q = 0;
    if (!n) return a.length === b.length ? 1 : 0;
    while (p < n && a[p] === b[p]) p++;
    while (q < n - p && a[a.length - 1 - q] === b[b.length - 1 - q]) q++;
    return (p + q) / n;
  }
  /**
   * The lines of `b` (the text now) against those of `a` (the text you started from):
   *   lines[j] = { orig: its index in a, or -1 if it is yours,
   *                was: the line of a it replaces (a line you changed, rather than added),
   *                cut: the lines of a you removed just above it }
   *   tail = the lines of a you removed after the last line
   */
  function diffLines(a, b) {
    var n = a.length, m = b.length, p = 0, q = 0, i, j;
    while (p < n && p < m && a[p] === b[p]) p++;
    while (q < n - p && q < m - p && a[n - 1 - q] === b[m - 1 - q]) q++;
    var orig = new Array(m);
    for (j = 0; j < m; j++) orig[j] = j < p ? j : j >= m - q ? n - (m - j) : -1;
    var an = n - p - q, bn = m - p - q;
    if (an && bn && an * bn <= 4e6) {  // the longest run of lines the two middles share, in order
      var dp = new Array(an + 1);
      for (i = 0; i <= an; i++) dp[i] = new Int32Array(bn + 1);
      for (i = an - 1; i >= 0; i--) {
        for (j = bn - 1; j >= 0; j--) {
          dp[i][j] = a[p + i] === b[p + j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
        }
      }
      i = 0; j = 0;
      while (i < an && j < bn) {
        if (a[p + i] === b[p + j]) { orig[p + j] = p + i; i++; j++; }
        else if (dp[i + 1][j] >= dp[i][j + 1]) i++;
        else j++;
      }
    }
    var lines = b.map(function (text, k) { return { orig: orig[k], was: null, cut: [] }; });
    var tail = [];
    i = 0; j = 0;
    while (i < n || j < m) {
      if (j < m && orig[j] === i) { i++; j++; continue; }
      var added = [];
      while (j < m && orig[j] === -1) added.push(j++);
      var stop = j < m ? orig[j] : n, r = i;
      // A line of yours replaces the first removed line still to come that it resembles; the removed lines
      // passed over on the way were cut above it. Lines rewritten beyond recognition, as many as were removed,
      // replace them one for one.
      var pairs = [], from = r;
      added.forEach(function (bj) {
        for (var s = from; s < stop; s++) {
          if (alike(a[s], b[bj]) >= 0.5) { pairs.push([bj, s]); from = s + 1; return; }
        }
      });
      if (!pairs.length && added.length === stop - r) pairs = added.map(function (bj, k) { return [bj, r + k]; });
      pairs.forEach(function (pair) {
        for (; r < pair[1]; r++) lines[pair[0]].cut.push(a[r]);
        lines[pair[0]].was = a[r++];
      });
      for (; r < stop; r++) { if (j < m) lines[j].cut.push(a[r]); else tail.push(a[r]); }
      i = stop;
    }
    return { lines: lines, tail: tail };
  }
  // The characters of `now` that differ from `was`: [from, to)
  function changedChars(was, now) {
    var p = 0, q = 0;
    while (p < was.length && p < now.length && was[p] === now[p]) p++;
    while (q < was.length - p && q < now.length - p && was[was.length - 1 - q] === now[now.length - 1 - q]) q++;
    return [p, now.length - q];
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function plural(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }

  // ------------------------------------------------------------------ the editor
  /**
   * opts: text (what to show), original (what the block's text was: the marks are against it), mode ("python" or
   * "markdown"), wrap (long lines wrap, as prose; otherwise they scroll sideways), firstLine (the number of the
   * first line in the PR's file), isPrLine(k) (whether the pull request changes line k of original), onChange().
   */
  function create(opts) {
    var original = opts.original.split("\n");
    var root = el("div", "rv-ed" + (opts.wrap ? " rv-ed-wrap" : ""));
    var gutter = el("div", "rv-ed-gutter");
    var scroll = el("div", "rv-ed-scroll");
    var sizer = el("div", "rv-ed-sizer");
    var back = el("pre", "rv-ed-back codehilite");
    back.setAttribute("aria-hidden", "true");
    var ta = el("textarea", "rv-ed-input");
    ta.spellcheck = !!opts.wrap;
    ta.wrap = opts.wrap ? "soft" : "off";
    ta.setAttribute("autocapitalize", "off");
    ta.setAttribute("autocomplete", "off");
    ta.setAttribute("aria-label", "The master file's text for this part");
    ta.value = opts.text;
    sizer.appendChild(back);
    sizer.appendChild(ta);
    scroll.appendChild(sizer);
    root.appendChild(gutter);
    root.appendChild(scroll);
    var pop = null, state = null, shown = [], numbers = [];

    function paint() {
      var text = ta.value, lines = text.split("\n");
      var diff = diffLines(original, lines);
      // Emptied: every line is removed, and the one empty line the box shows is not a line of yours
      if (text === "") diff = { lines: [{ orig: -2, was: null, cut: [] }], tail: original.slice() };
      var tokens = byLine(tokenize(text, opts.mode));
      var html = [], nums = [], counts = { added: 0, changed: 0, removed: diff.tail.length };
      // A merge's conflicts (merge.js): the marker lines, the pull request's side and the edit's are tinted apart
      var conflicts = opts.merge && window.arenaReviewMerge ? window.arenaReviewMerge.conflictsIn(lines) : [], side = {};
      conflicts.forEach(function (c) {
        for (var k = c.start; k <= c.end; k++) {
          side[k] = k === c.start || k === c.middle || k === c.end ? " rv-ed-conf-mark" : k < c.middle ? " rv-ed-conf-theirs" : " rv-ed-conf-mine";
        }
      });
      for (var j = 0; j < lines.length; j++) {
        var d = diff.lines[j], cls = "rv-ed-line" + (side[j] || ""), range = null, mark = side[j] || "";
        if (d.orig >= 0) {
          if (opts.isPrLine && opts.isPrLine(d.orig)) { cls += " rv-ed-pr"; mark = " rv-ed-pr"; }
        } else if (d.was != null) {
          cls += " rv-ed-mine"; mark = " rv-ed-mine rv-ed-has-was"; counts.changed++;
          range = changedChars(d.was, lines[j]);
          if (range[0] >= range[1]) range = null;
        } else if (d.orig === -1) { cls += " rv-ed-mine"; mark = " rv-ed-mine"; counts.added++; }
        counts.removed += d.cut.length;
        if (d.cut.length) { cls += " rv-ed-cut-above"; mark += " rv-ed-cut-above"; }
        var last = j === lines.length - 1 && diff.tail.length;
        if (last) { cls += " rv-ed-cut-below"; mark += " rv-ed-cut-below"; }
        html.push('<div class="' + cls + '">' + lineHtml(tokens[j] || [], range && range[0], range && range[1]) + "</div>");
        nums.push('<div class="rv-ed-num' + mark + '" data-line="' + j + '">' +
          (d.cut.length ? '<button type="button" class="rv-ed-cut" data-cut="' + j + '" title="' +
            plural(d.cut.length, "line") + ' removed here: click to see">−' + d.cut.length + "</button>" : "") +
          (d.was != null ? '<button type="button" class="rv-ed-was" data-was="' + j + '" title="You changed this line: click to see what it was">' +
            (opts.firstLine + j) + "</button>" : String(opts.firstLine + j)) +
          (last ? '<button type="button" class="rv-ed-cut rv-ed-cut-tail" data-cut="tail" title="' +
            plural(diff.tail.length, "line") + ' removed here: click to see">−' + diff.tail.length + "</button>" : "") +
          "</div>");
      }
      patch(back, shown, html);
      patch(gutter, numbers, nums);
      shown = html; numbers = nums;
      state = { lines: lines, diff: diff, counts: counts, conflicts: conflicts };
      if (opts.wrap) level();
      layChoices();
      ta.scrollTop = 0; ta.scrollLeft = 0;  // it is as big as its text: only the page (or the box, sideways) scrolls
    }
    // Only the lines that changed are replaced (typing in a long block repaints one line)
    function patch(parent, before, after) {
      if (before.length !== after.length || parent.children.length !== after.length) { parent.innerHTML = after.join(""); return; }
      for (var k = 0; k < after.length; k++) if (before[k] !== after[k]) parent.children[k].outerHTML = after[k];
    }
    // Wrapped lines are of different heights: each number is as tall as its line
    function level() {
      var heights = [], k;
      for (k = 0; k < back.children.length; k++) heights.push(back.children[k].getBoundingClientRect().height);
      for (k = 0; k < gutter.children.length; k++) gutter.children[k].style.height = heights[k] + "px";
      if (state) layChoices();
    }

    // ---- a merge's conflicts: on each one's first line, the buttons that take a side
    var choices = null;
    function layChoices() {
      if (!opts.merge) return;
      if (!choices) {
        choices = el("div", "rv-ed-choices");
        choices.addEventListener("click", function (ev) {
          var b = ev.target.closest("[data-take]");
          if (b) take(+b.getAttribute("data-conflict"), b.getAttribute("data-take"));
        });
        root.appendChild(choices);
      }
      var top = root.getBoundingClientRect().top, html = "";
      state.conflicts.forEach(function (c, k) {
        var line = back.children[c.start];
        if (!line) return;
        html += '<div class="rv-ed-choice" style="top:' + (line.getBoundingClientRect().top - top) + 'px">' +
          '<button type="button" data-conflict="' + k + '" data-take="theirs" title="Keep these lines as the pull request has them now">Take the PR\u2019s</button>' +
          '<button type="button" data-conflict="' + k + '" data-take="mine" title="Keep these lines as your edit had them">Take mine</button>' +
          '<button type="button" data-conflict="' + k + '" data-take="both" title="Keep both: the pull request\u2019s lines, then yours">Take both</button>' +
          "</div>";
      });
      if (choices.innerHTML !== html) choices.innerHTML = html;
    }
    // One conflict settled: its marker lines go, and of its two sides what was chosen stays (undo brings it back)
    function take(k, which) {
      var c = state.conflicts[k];
      if (!c) return;
      var kept = window.arenaReviewMerge.taken(state.lines, c, which);
      var from = offsetOf(c.start), to = offsetOf(c.end) + state.lines[c.end].length;
      if (kept.length) { insert(kept.join("\n"), from, to); return; }
      // Nothing is kept: the line break goes with the lines
      if (to < ta.value.length) to += 1; else if (from > 0) from -= 1;
      insert("", from, to);
    }

    // ---- typing
    function insert(text, from, to) {
      // (through the browser's own editing, so that undo goes back over it)
      ta.focus({ preventScroll: true });
      ta.setSelectionRange(from, to);
      var done = false;
      try {
        done = text === "" ? from === to || document.execCommand("delete") : document.execCommand("insertText", false, text);
      } catch (e) { /* not there: below */ }
      if (!done) { ta.setRangeText(text, from, to, "end"); ta.dispatchEvent(new Event("input", { bubbles: true })); }
    }
    ta.addEventListener("keydown", function (ev) {
      if (ev.isComposing || ev.altKey || ev.metaKey || ev.ctrlKey) return;
      var v = ta.value, s = ta.selectionStart, e = ta.selectionEnd;
      var lineStart = v.lastIndexOf("\n", s - 1) + 1;
      if (ev.key === "Enter" && !ev.shiftKey) {
        // The new line starts where this one does (one step in after a line that ends with a colon)
        var indent = /^[ \t]*/.exec(v.slice(lineStart, s))[0];
        if (opts.mode === "python" && /:\s*(#.*)?$/.test(v.slice(lineStart, s))) indent += "    ";
        if (!indent) return;
        ev.preventDefault();
        insert("\n" + indent, s, e);
      } else if (ev.key === "Tab" && !opts.wrap) {
        ev.preventDefault();
        if (s === e && !ev.shiftKey) { insert("    ".slice((s - lineStart) % 4), s, e); return; }
        // Several lines: all of them move a step in, or back
        var end = v.indexOf("\n", Math.max(s, e - 1));
        if (end < 0) end = v.length;
        var block = v.slice(lineStart, end).split("\n").map(function (l) {
          return ev.shiftKey ? l.replace(/^( {1,4}|\t)/, "") : (l ? "    " + l : l);
        }).join("\n");
        insert(block, lineStart, end);
        ta.setSelectionRange(lineStart, lineStart + block.length);
      }
    });
    // Painting is done at once, so the colours never lag behind the text. In a block so long that it takes a
    // while (thousands of lines, changed in places far apart), it waits for a pause in the typing instead.
    var slow = false, waiting = null;
    function repaint() {
      waiting = null;
      var t0 = performance.now();
      paint();
      slow = performance.now() - t0 > 30;
      if (opts.onChange) opts.onChange();
    }
    ta.addEventListener("input", function () {
      closePop();
      if (!slow) { repaint(); return; }
      clearTimeout(waiting);
      waiting = setTimeout(repaint, 150);
    });

    // ---- what was there: shown from a marked line's number, with a way to put it back
    function closePop() { if (pop) { pop.remove(); pop = null; } }
    function offsetOf(line) {
      var at = 0;
      for (var k = 0; k < line; k++) at += state.lines[k].length + 1;
      return at;
    }
    function openPop(anchor, title, text, restore) {
      closePop();
      pop = el("div", "rv-ed-pop");
      var head = el("div", "rv-ed-pop-head");
      head.appendChild(el("span", null, title));
      var put = el("button", "rv-link", "Put back");
      put.type = "button";
      put.addEventListener("click", function () { closePop(); restore(); });
      var close = el("button", "rv-link", "Close");
      close.type = "button";
      close.addEventListener("click", closePop);
      head.appendChild(put);
      head.appendChild(close);
      pop.appendChild(head);
      pop.appendChild(el("pre", "rv-ed-pop-text", text));
      pop.style.top = (anchor.getBoundingClientRect().bottom - root.getBoundingClientRect().top + 2) + "px";
      root.appendChild(pop);
    }
    gutter.addEventListener("click", function (ev) {
      var cut = ev.target.closest("[data-cut]"), was = ev.target.closest("[data-was]");
      if (cut) {
        var tail = cut.getAttribute("data-cut") === "tail", j = tail ? state.lines.length : +cut.getAttribute("data-cut");
        var gone = tail ? state.diff.tail : state.diff.lines[j].cut;
        openPop(cut, "You removed " + plural(gone.length, "line") + " here:", gone.join("\n"), function () {
          if (tail) insert("\n" + gone.join("\n"), ta.value.length, ta.value.length);
          else insert(gone.join("\n") + "\n", offsetOf(j), offsetOf(j));
        });
      } else if (was) {
        var k = +was.getAttribute("data-was"), before = state.diff.lines[k].was;
        openPop(was, "This line was:", before, function () { insert(before, offsetOf(k), offsetOf(k) + state.lines[k].length); });
      }
    });

    // The page scrolls to keep the caret in sight, between whatever covers the top and bottom of the window (the
    // composer's own header and buttons stay there); sideways, the box of a long line of code does
    var charWidth = 0;
    function scrollPage(by) {
      // Whatever scrolls the page up and down here: the window, or a column of the layout. At once, not gliding
      // (the page's scrolling is smooth): the next key would measure from halfway there.
      for (var e = root.parentElement; e && e !== document.body && e !== document.documentElement; e = e.parentElement) {
        if (/(auto|scroll)/.test(getComputedStyle(e).overflowY) && e.scrollHeight > e.clientHeight) {
          e.scrollTo({ top: e.scrollTop + by, behavior: "instant" });
          return;
        }
      }
      window.scrollBy({ top: by, behavior: "instant" });
    }
    function revealCaret(coveredTop, coveredBottom) {
      if (document.activeElement !== ta) return;
      var at = ta.selectionDirection === "backward" ? ta.selectionStart : ta.selectionEnd;
      var before = ta.value.slice(0, at), j = before.split("\n").length - 1, line = back.children[j];
      if (!line) return;
      var r = line.getBoundingClientRect(), low = window.innerHeight - (coveredBottom || 0), high = coveredTop || 0;
      if (r.height < low - high) {
        if (r.top < high) scrollPage(r.top - high - 12);
        else if (r.bottom > low) scrollPage(r.bottom - low + 12);
      }
      if (opts.wrap) return;
      if (!charWidth) {
        var probe = el("span", null, "0000000000");
        back.appendChild(probe);
        charWidth = probe.getBoundingClientRect().width / 10;
        probe.remove();
      }
      var x = 12 + (before.length - before.lastIndexOf("\n") - 1) * charWidth;
      if (x < scroll.scrollLeft + 24) scroll.scrollLeft = Math.max(0, x - 48);
      else if (x > scroll.scrollLeft + scroll.clientWidth - 24) scroll.scrollLeft = x - scroll.clientWidth + 48;
    }

    // (also what places a merge's buttons once the editor is on the page: it is painted before it is put there)
    if (window.ResizeObserver && (opts.wrap || opts.merge)) new ResizeObserver(opts.wrap ? level : layChoices).observe(back);
    paint();
    return {
      root: root,
      textarea: ta,
      getValue: function () { return ta.value; },
      setValue: function (text) { ta.value = text; closePop(); repaint(); },
      counts: function () { if (waiting) { clearTimeout(waiting); repaint(); } return state.counts; },
      // How many of a merge's conflicts are still to settle
      conflicts: function () { if (waiting) { clearTimeout(waiting); repaint(); } return state.conflicts.length; },
      focus: function () { ta.focus({ preventScroll: true }); },
      // All of the text replaced, as if typed over it (so undo brings back what was there)
      replaceAll: function (text) { insert(text, 0, ta.value.length); },
      revealCaret: revealCaret,
      // The number of the first line, once the site has said where the block is in the pull request's file; and
      // the lines shaded again (opts.isPrLine may answer differently by then)
      setFirstLine: function (n) { opts.firstLine = n; shown = []; numbers = []; paint(); },
    };
  }

  // ------------------------------------------------------------------ an edit, read-only: what changed, with the lines around it
  /**
   * opts: original, text, mode, firstLine, and
   *   context: how many unchanged lines to keep each side of a change, the rest folding away (3 if not given);
   *            "all" for the whole text;
   *   marks: false for the text as it would be, with nothing marked.
   * Removed lines are rows of their own here, in red, above what replaced them.
   */
  function diffView(opts) {
    // (an edit with no text at all removes its block: no lines, rather than one empty line)
    var before = opts.original.split("\n"), after = opts.text === "" ? [] : opts.text.split("\n");
    var marks = opts.marks !== false, all = opts.context === "all" || !marks;
    var diff = diffLines(before, after);
    var tokens = byLine(tokenize(opts.text, opts.mode));
    var context = opts.context == null ? 3 : opts.context;
    var rows = [];  // {kind: "same" | "mine" | "cut", html, number}
    function cut(text) { if (marks) rows.push({ kind: "cut", html: esc(text), number: "−" }); }
    after.forEach(function (line, j) {
      var d = diff.lines[j], range = null;
      d.cut.forEach(cut);
      if (d.was != null) { cut(d.was); range = changedChars(d.was, line); if (range[0] >= range[1] || !marks) range = null; }
      rows.push({ kind: d.orig >= 0 || !marks ? "same" : "mine", number: opts.firstLine + j,
                  html: lineHtml(tokens[j] || [], range && range[0], range && range[1]) });
    });
    diff.tail.forEach(cut);
    var keep = rows.map(function () { return all; });
    rows.forEach(function (r, k) {
      if (all || r.kind === "same") return;
      for (var c = Math.max(0, k - context); c <= Math.min(rows.length - 1, k + context); c++) keep[c] = true;
    });
    // (prose wraps, as in the editor; code scrolls sideways)
    var root = el("div", "rv-ed rv-ed-view" + (opts.mode === "markdown" ? " rv-ed-wrap" : ""));
    var back = el("pre", "rv-ed-back codehilite");
    var html = "", k = 0;
    while (k < rows.length) {
      if (!keep[k]) {
        var from = k;
        while (k < rows.length && !keep[k]) k++;
        html += '<div class="rv-ed-fold">⋯ ' + plural(k - from, "unchanged line") + "</div>";
        continue;
      }
      var r = rows[k++];
      html += '<div class="rv-ed-line' + (r.kind === "mine" ? " rv-ed-mine" : r.kind === "cut" ? " rv-ed-gone" : "") +
        '"><span class="rv-ed-view-num">' + r.number + "</span>" + r.html + "</div>";
    }
    back.innerHTML = html;
    root.appendChild(back);
    // In a box shorter than the text, the first change can be below its edge: it opens there (once it is on the page)
    setTimeout(function () {
      var row = back.querySelector(".rv-ed-mine") || back.querySelector(".rv-ed-gone");
      var at = row && (row.querySelector(".rv-ed-chars") || row);
      if (at && at.offsetTop + at.offsetHeight > root.clientHeight) root.scrollTop = at.offsetTop - root.clientHeight / 3;
    }, 0);
    return root;
  }

  window.arenaReviewEditor = { create: create, diffView: diffView, tokenize: tokenize, diffLines: diffLines };
})();
