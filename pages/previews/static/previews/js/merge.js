/**
 * Merging an edit into a part of the page that the pull request has changed since the edit was made.
 *
 * A pending edit is "this part's text was A; make it B". If a later commit has made the part C, the edit can't be
 * posted as it is. What it meant can usually be worked out, the way git merges two branches: whatever the edit
 * changed (A to B) is applied to C, wherever the commit (A to C) didn't change the same lines. Where both changed
 * the same lines, there is a conflict, written into the text as git writes one:
 *
 *     <<<<<<< The pull request now
 *     the lines as the pull request has them
 *     =======
 *     the lines as your edit has them
 *     >>>>>>> Your edit
 *
 * for the reviewer to choose between (editor.js puts buttons on each) or rewrite.
 *
 * In prose, where a paragraph is one long line, two changes to different sentences of a paragraph would be a
 * conflict of whole lines. So there the same is tried on words before giving up, and taken only if the two
 * changes are some words apart: two rewordings that touch are for a person to read.
 *
 * window.arenaReviewMerge:
 *   merge(base, mine, theirs, prose) -> { text, conflicts }   (conflicts: how many, 0 if it merged cleanly)
 *   conflictsIn(lines) -> [{ start, middle, end }]            (the lines of each conflict's three markers)
 *   taken(lines, conflict, which) -> the lines that replace the conflict ("theirs", "mine" or "both")
 *   unresolved(text) -> whether one of the markers is still in the text
 */
(function () {
  "use strict";
  var THEIRS = "<<<<<<< The pull request now", MIDDLE = "=======", MINE = ">>>>>>> Your edit";

  function same(x, y) {
    if (x.length !== y.length) return false;
    for (var i = 0; i < x.length; i++) if (x[i] !== y[i]) return false;
    return true;
  }

  // The pairs [i, j] of a longest run of items that a and b share, in order
  function pairs(a, b) {
    var n = a.length, m = b.length, p = 0, q = 0, out = [], i, j;
    while (p < n && p < m && a[p] === b[p]) { out.push([p, p]); p++; }
    while (q < n - p && q < m - p && a[n - 1 - q] === b[m - 1 - q]) q++;
    var an = n - p - q, bn = m - p - q;
    if (an && bn && an * bn <= 4e6) {
      var dp = new Array(an + 1);
      for (i = 0; i <= an; i++) dp[i] = new Int32Array(bn + 1);
      for (i = an - 1; i >= 0; i--) {
        for (j = bn - 1; j >= 0; j--) {
          dp[i][j] = a[p + i] === b[p + j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
        }
      }
      i = 0; j = 0;
      while (i < an && j < bn) {
        if (a[p + i] === b[p + j]) { out.push([p + i, p + j]); i++; j++; }
        else if (dp[i + 1][j] >= dp[i][j + 1]) i++;
        else j++;
      }
    }
    for (i = 0; i < q; i++) out.push([n - q + i, m - q + i]);
    return out;
  }

  // base, mine and theirs cut where all three have the same item: [{ same: [...] } | { base, mine, theirs }]
  function three(base, mine, theirs) {
    var toMine = {}, toTheirs = {};
    pairs(base, mine).forEach(function (p) { toMine[p[0]] = p[1]; });
    pairs(base, theirs).forEach(function (p) { toTheirs[p[0]] = p[1]; });
    var chunks = [], run = [], b = 0, m = 0, t = 0;
    function flush() { if (run.length) { chunks.push({ same: run }); run = []; } }
    for (var i = 0; i < base.length; i++) {
      if (toMine[i] === undefined || toTheirs[i] === undefined) continue;
      var mi = toMine[i], ti = toTheirs[i];
      if (i > b || mi > m || ti > t) {
        flush();
        chunks.push({ base: base.slice(b, i), mine: mine.slice(m, mi), theirs: theirs.slice(t, ti) });
      }
      run.push(base[i]);
      b = i + 1; m = mi + 1; t = ti + 1;
    }
    flush();
    if (b < base.length || m < mine.length || t < theirs.length) {
      chunks.push({ base: base.slice(b), mine: mine.slice(m), theirs: theirs.slice(t) });
    }
    return chunks;
  }
  // Whose a changed chunk is: "theirs" (only the pull request changed it), "mine", "both" (the same change), or
  // null (each changed it its own way: a conflict)
  function whose(chunk) {
    if (same(chunk.mine, chunk.base)) return "theirs";
    if (same(chunk.theirs, chunk.base)) return "mine";
    if (same(chunk.mine, chunk.theirs)) return "both";
    return null;
  }

  function tokens(text) { return text.match(/\s+|[\w'’-]+|[^\s\w]/g) || []; }
  // The three texts merged word by word, or null if the two changes touch or come within a few words of each other
  var APART = 3;  // words that must lie unchanged between a change of mine and a change of theirs
  function byWords(base, mine, theirs) {
    var chunks = three(tokens(base), tokens(mine), tokens(theirs)), out = [], last = null, between = 0;
    for (var k = 0; k < chunks.length; k++) {
      var c = chunks[k];
      if (c.same) {
        between += c.same.filter(function (t) { return /\w/.test(t); }).length;
        Array.prototype.push.apply(out, c.same);
        continue;
      }
      var who = whose(c);
      if (!who) return null;
      if (who !== "both") {
        if (last && last !== who && between < APART) return null;
        last = who;
        between = 0;
      }
      Array.prototype.push.apply(out, who === "theirs" ? c.theirs : c.mine);
    }
    return out.join("");
  }

  function merge(base, mine, theirs, prose) {
    var chunks = three(base.split("\n"), mine.split("\n"), theirs.split("\n")), out = [], conflicts = 0;
    chunks.forEach(function (c) {
      if (c.same) { Array.prototype.push.apply(out, c.same); return; }
      var who = whose(c);
      if (who) { Array.prototype.push.apply(out, who === "theirs" ? c.theirs : c.mine); return; }
      if (prose) {
        var worded = byWords(c.base.join("\n"), c.mine.join("\n"), c.theirs.join("\n"));
        if (worded !== null) { Array.prototype.push.apply(out, worded.split("\n")); return; }
      }
      conflicts++;
      out.push(THEIRS);
      Array.prototype.push.apply(out, c.theirs);
      out.push(MIDDLE);
      Array.prototype.push.apply(out, c.mine);
      out.push(MINE);
    });
    return { text: out.join("\n"), conflicts: conflicts };
  }

  function conflictsIn(lines) {
    var found = [], start = -1, middle = -1;
    for (var i = 0; i < lines.length; i++) {
      if (lines[i] === THEIRS) { start = i; middle = -1; }
      else if (start >= 0 && middle < 0 && lines[i] === MIDDLE) middle = i;
      else if (start >= 0 && middle >= 0 && lines[i] === MINE) {
        found.push({ start: start, middle: middle, end: i });
        start = -1; middle = -1;
      }
    }
    return found;
  }
  function taken(lines, conflict, which) {
    var theirs = lines.slice(conflict.start + 1, conflict.middle), mine = lines.slice(conflict.middle + 1, conflict.end);
    return which === "theirs" ? theirs : which === "mine" ? mine : theirs.concat(mine);
  }
  function unresolved(text) {
    return text.split("\n").some(function (line) { return line === THEIRS || line === MINE; });
  }

  window.arenaReviewMerge = {
    merge: merge, conflictsIn: conflictsIn, taken: taken, unresolved: unresolved,
    marks: { theirs: THEIRS, middle: MIDDLE, mine: MINE },
  };
})();
