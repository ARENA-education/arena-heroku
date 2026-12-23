/* The preview banner: folding it away, and saying whether the page is of the pull request's latest commit.
 *
 * window.arenaPreviewBanner.show(status) puts a status in the banner:
 *   {state: "current" | "building" | "ready" | "failed" | "behind" | "conflict" | "unknown",
 *    shown: the commit this page was built from, head: the pull request's latest commit,
 *    when: "40 s ago" (when that happened), url: where to read why a build failed}
 */
(function () {
  "use strict";
  var banner = document.querySelector(".preview-banner");
  if (!banner) return;
  var fold = document.getElementById("preview-banner-fold");
  var slot = document.getElementById("preview-status");

  // ------------------------------------------------------------------ folding
  function setFolded(folded) {
    banner.classList.toggle("preview-banner-folded", folded);
    fold.setAttribute("aria-expanded", folded ? "false" : "true");
    fold.title = folded ? "Show the preview bar" : "Fold this bar away (a thin strip stays)";
    try { localStorage.setItem("arena-preview-banner-folded", folded ? "1" : "0"); } catch (e) { /* not kept */ }
  }
  setFolded(banner.classList.contains("preview-banner-folded"));
  fold.addEventListener("click", function (ev) {
    ev.stopPropagation();
    setFolded(!banner.classList.contains("preview-banner-folded"));
  });
  // Folded, the whole strip opens it (except a button or link in it)
  banner.addEventListener("click", function (ev) {
    if (banner.classList.contains("preview-banner-folded") && !ev.target.closest("a, button, input, label")) setFolded(false);
  });

  // ------------------------------------------------------------------ the status
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function sha(text) { return el("code", "preview-status-sha", String(text || "").slice(0, 7)); }
  // What each state says: in the bar, in a few words for the folded strip, and at length when pointed at
  function parts(full, list) {
    list.forEach(function (part) { full.appendChild(typeof part === "string" ? document.createTextNode(part) : part); });
  }
  var SAY = {
    current: function (s, full) {
      parts(full, ["Up to date with the PR · ", sha(s.shown)]);
      return ["up to date", "This page is of the pull request's latest commit."];
    },
    building: function (s, full) {
      parts(full, ["Rebuilding for ", sha(s.head), s.when ? " (pushed " + s.when + ")" : "", " · showing ", sha(s.shown)]);
      return ["rebuilding…", "The pull request has a newer commit, and its preview is being built (a couple of minutes). " +
        "This page still shows the commit before it."];
    },
    ready: function (s, full) {
      parts(full, ["Newer build ready: ", sha(s.head), " · showing ", sha(s.shown)]);
      return ["newer build ready", "The preview of the pull request's latest commit is published. Reload to see it: " +
        "your pending comments and edits are kept."];
    },
    failed: function (s, full) {
      parts(full, ["Latest commit ", sha(s.head), " didn't build · showing ", sha(s.shown)]);
      return ["latest commit didn't build", "The check that builds the pages failed for the pull request's latest commit, " +
        "so this page is of an earlier one."];
    },
    behind: function (s, full) {
      parts(full, ["Behind the PR: showing ", sha(s.shown), ", PR is at ", sha(s.head)]);
      return ["behind the PR", "The pull request has a newer commit and no build ran for it (it changes nothing a page is " +
        "built from, or the build hasn't started)."];
    },
    conflict: function (s, full) {
      parts(full, ["Conflicts with main: can't rebuild · showing ", sha(s.shown)]);
      return ["can't rebuild: conflicts with main", "The pull request doesn't merge into main as it is, so GitHub builds " +
        "no preview for its newer commits until that is resolved."];
    },
    unknown: function (s, full) {
      parts(full, ["Couldn't check for newer commits"]);
      return ["couldn't check for newer commits", "GitHub didn't answer when asked for the pull request's latest commit."];
    },
  };
  function show(status) {
    slot.innerHTML = "";
    if (!status || !SAY[status.state]) { slot.hidden = true; return; }
    slot.hidden = false;
    slot.className = "preview-status preview-status-" + status.state;
    slot.appendChild(el("i", "preview-status-mark"));
    var full = el("span", "preview-status-full");
    var said = SAY[status.state](status, full);
    slot.title = said[1];
    slot.appendChild(full);
    slot.appendChild(el("span", "preview-status-brief", said[0]));
    if (status.state === "ready") {
      var reload = el("button", "preview-status-action", "Reload");
      reload.type = "button";
      reload.title = "Load the newer build (your pending comments and edits are kept)";
      reload.addEventListener("click", function () { location.reload(); });
      slot.appendChild(reload);
    }
    if (status.state === "failed" && status.url) {
      var why = el("a", "preview-status-action", "Why ↗");
      why.href = status.url;
      why.target = "_blank";
      why.rel = "noopener noreferrer";
      slot.appendChild(why);
    }
  }
  window.arenaPreviewBanner = { show: show, setFolded: setFolded };

  // ------------------------------------------------------------------ asking the site
  // Twice a minute while the tab is in view (every ten seconds while a build is on its way), the site says which
  // commit its preview is of and where the pull request is (status.py). This page is of the commit it was loaded
  // with: if the site's preview is another by now, a newer build is there to load.
  var url = banner.dataset.statusUrl, pageHead = banner.dataset.head || "";
  if (!url || !/^[0-9a-f]{40}$/.test(pageHead) || !window.fetch) return;
  function ago(stamp) {
    var s = (Date.now() - Date.parse(stamp)) / 1000;
    if (!isFinite(s) || s < 0) return "";
    if (s < 90) return Math.max(1, Math.round(s)) + " s ago";
    if (s < 5400) return Math.round(s / 60) + " min ago";
    if (s < 129600) return Math.round(s / 3600) + " h ago";
    return Math.round(s / 86400) + " days ago";
  }
  var timer = null, asking = false, last = null;
  function take(said) {
    last = said;
    if (said.shown && said.shown !== pageHead) {
      show({ state: "ready", shown: pageHead, head: said.shown });
    } else {
      show({ state: said.state, shown: pageHead, head: said.head, when: said.since ? ago(said.since) : "", url: said.url });
    }
  }
  function ask() {
    clearTimeout(timer);
    if (document.hidden || asking) return;
    asking = true;
    fetch(url, { cache: "no-store", credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (said) { take(said && said.state ? said : { state: "unknown" }); })
      .catch(function () { take({ state: "unknown" }); })
      .then(function () {
        asking = false;
        timer = setTimeout(ask, last && last.state === "building" ? 10000 : 30000);
      });
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden) ask(); });
  ask();
})();
