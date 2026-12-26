"""
Comments and suggested edits from a PR preview, posted to the pull request on GitHub.

A reviewer reading /pr-preview/pr-<N>/... can comment on any part of a page, or suggest an edit to it. Both are
attached to the lines of the master file that part came from, and land on the pull request as review comments:
a suggestion becomes a ```suggestion block, which the PR's author applies with "Commit suggestion". The PR's
existing review comments are shown on the preview next to the parts they're about. See README.md in this folder.

Where the lines come from: the content repo builds each preview page with a marker before every block (a paragraph,
a list, a code block, a dropdown), `<!-- arena-src: <master path>#L<start>-L<end> h=<hash> -->`, giving the master
lines that block came from, or `<!-- arena-src: generated -->` before a block the converter made. It publishes the
master files next to the pages. Those are
the master files of the PR *merged into main*; GitHub wants lines of the PR's head commit, so the two are matched
up by content (`_LineMap`).

Who can post: the reviewer signs in with GitHub (a GitHub App's user-to-server token, "Pull requests: write" on the
content repo only), and the review is posted as them. The token is used for that one review, then the reviewer's
authorization of the App is removed (which revokes the token): nothing stores it, and GitHub asks them again for
the next review, so nothing can be posted in their name without their seeing GitHub's own screen. The page that
collects the comments is the preview, which renders a PR author's HTML, so everything that touches GitHub sign-in
happens on the main site instead (PREVIEW_SITE_URL / MAIN_SITE_URL), behind a confirmation page that shows exactly
what will be posted.

With REVIEW_COMMITS, that page also has a choice for the edits: suggestions, or one commit on the PR's branch, made with
the reviewer's token, so only by someone who may push there.

Environment:
  GITHUB_APP_CLIENT_ID, GITHUB_APP_CLIENT_SECRET   the GitHub App's OAuth credentials (posting is off without them)
  MAIN_SITE_URL, PREVIEW_SITE_URL                  the two origins (unset: one origin serves both, for development)
  REVIEW_COMMITS                                   "1" lets reviewers commit their edits to the PR's branch (the App then
                                                   needs "Contents" too). Only with the two origins set, on different
                                                   hosts, or in development
  GH_TOKEN                                         (already used) reads the PR's diff and comments
  GITHUB_API_URL, GITHUB_WEB_URL                   only to point at a stand-in GitHub, in development and tests
"""

import base64
import collections
import contextlib
import difflib
import functools
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
import unicodedata
from urllib.parse import quote, urlencode, urlsplit

import requests
from django.conf import settings
from django.core.cache import cache
from django.http import Http404, HttpResponse, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.templatetags.static import static
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import linediff
from . import preview as previews

logger = logging.getLogger(__name__)

# A master file's path. No folder may start with a dot, so "." and ".." can't appear: the path goes into URLs that
# are fetched with the site's GitHub token, and an HTTP client folds "x/../" away.
MASTER_PATH_RE = re.compile(r"\Ainfrastructure/chapters/([A-Za-z0-9_-][A-Za-z0-9_.-]*/)*master_[A-Za-z0-9_.-]+\.py\Z")
# The edges of a master cell that aren't its content: a markdown cell's r''' ... ''' and blank lines.
_WRAPPER_LINES = {"r'''", "'''", 'r"""', '"""'}
# Hidden in the bodies of the comments this posts, so the preview can place a file-level one (which GitHub doesn't
# tie to a line) next to its lines.
LINES_TAG_RE = re.compile(r"<!-- arena-preview: L(\d+)-L(\d+) -->")

MAX_ITEMS = 200  # comments and edits in one review: an audit of a whole day can have a hundred
MAX_TEXT = 20_000  # a comment, a quote, the summary
MAX_EDIT = 60_000  # an edit: the whole text of the block it replaces (the course's longest block is 54,000)
MAX_DRAFT = 300_000  # all the text of one review
MAX_COMMENT = 65_000  # one comment as posted (GitHub's own limit is 65,536)
REVIEW_TTL = 15 * 60  # seconds from "Submit" to "Post"
_API_CACHE_SECONDS = 15
_API_CACHE_ENTRIES = 100


# --------------------------------------------------------------------------------------------------- configuration


def api_url() -> str:
    return os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")


def web_url() -> str:
    return os.environ.get("GITHUB_WEB_URL", "https://github.com").rstrip("/")


def repo() -> str:
    return f"{os.environ.get('GH_OWNER', 'ARENA-education')}/{os.environ.get('GH_REPO', 'ARENA_materials')}"


def main_site_url(request) -> str:
    return os.environ.get("MAIN_SITE_URL", "").rstrip("/") or request.build_absolute_uri("/").rstrip("/")


def posting_enabled() -> bool:
    return bool(os.environ.get("GITHUB_APP_CLIENT_ID") and os.environ.get("GITHUB_APP_CLIENT_SECRET"))


def commits_enabled() -> bool:
    """Whether reviewers can commit their edits from the preview. Off, edits go only into reviews, as suggestions
    the PR's author applies on GitHub, and the GitHub App needs no "Contents" permission. It stays off while previews,
    which are a PR author's HTML, share a host with the page that commits (hosts.py)."""
    main, preview = (urlsplit(os.environ.get(name, "")).hostname for name in ("MAIN_SITE_URL", "PREVIEW_SITE_URL"))
    apart = bool(main and preview and main != preview)
    # (DEBUG can be on at Heroku too, and that is no developer's own machine)
    return os.environ.get("REVIEW_COMMITS", "") == "1" and (apart or settings.DEBUG and not settings.ON_HEROKU)


def _read_headers() -> dict:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token := os.environ.get("GH_TOKEN"):
        headers["Authorization"] = f"token {token}"
    return headers


_api_cache: dict[str, tuple[float, object]] = {}
_api_lock = threading.Lock()


def _github_get(path: str, accept: str | None = None, paginate: bool = False, keep: float = _API_CACHE_SECONDS):
    """GET from the GitHub API with the site's own read token, cached for a few seconds (or `keep`; 0: not at all)."""
    key = f"{accept}:{path}"
    with _api_lock:
        hit = _api_cache.get(key)
    if hit and time.time() - hit[0] < keep:
        return hit[1]
    headers = _read_headers()
    if accept:
        headers["Accept"] = accept
    url = f"{api_url()}{path}"
    result = [] if paginate else None
    while url:
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        if not paginate:
            # Raw file contents: UTF-8 whatever the headers say (requests guesses Latin-1 without a charset)
            result = resp.json() if "json" in (accept or "json") else resp.content.decode("utf-8")
            break
        result.extend(resp.json())
        url = resp.links.get("next", {}).get("url")
    if keep:
        with _api_lock:
            _api_cache[key] = (time.time(), result)
            for old in [k for k, (at, _) in _api_cache.items() if time.time() - at > 3600]:  # (nothing is kept longer)
                del _api_cache[old]
            while len(_api_cache) > _API_CACHE_ENTRIES:
                _api_cache.pop(next(iter(_api_cache)))
    return result


class _Budget:
    """What one address may ask of this worker process in a period: so many requests, or so many seconds of work.

    Starting a review and rendering an edit need no sign-in, so without a limit anyone could fill the store of
    reviews waiting to be posted (pushing other people's out), or keep the workers busy rendering markdown. Kept
    in memory, for each worker: a restart forgets it, which is fine for a limit like this.
    """

    def __init__(self, limit: float, period: float):
        self.limit, self.period = limit, period
        self._spent: dict[str, collections.deque] = {}
        self._lock = threading.Lock()

    def left(self, who: str) -> float:
        now = time.monotonic()
        with self._lock:
            spent = self._spent.get(who)
            if not spent:
                return self.limit
            while spent and now - spent[0][0] > self.period:
                spent.popleft()
            return self.limit - sum(amount for _, amount in spent)

    def spend(self, who: str, amount: float = 1.0) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._spent) > 5000:  # forget the addresses with nothing recent
                for key in [k for k, v in self._spent.items() if not v or now - v[-1][0] > self.period]:
                    del self._spent[key]
            self._spent.setdefault(who, collections.deque()).append((now, amount))


_STARTS = _Budget(60, 10 * 60)  # reviews one address can bring to the confirmation page in 10 minutes
_RENDERING = _Budget(10, 60)  # seconds of markdown rendering for one address in a minute


def _client(request) -> str:
    """The address a request came from. Behind Heroku's router that is the last entry of X-Forwarded-For (the
    router adds it; anything before it is whatever the client sent)."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return forwarded.rsplit(",", 1)[-1].strip() or request.META.get("REMOTE_ADDR", "")


# ------------------------------------------------------------------------------------------------- lines and diffs


def cell_type_at(lines: list[str], line: int) -> str:
    """The type (markdown or code) of the master cell holding a 1-indexed line: its `# ! CELL TYPE:` header above it."""
    for i in range(min(line, len(lines)) - 1, -1, -1):
        if lines[i].startswith("# ! CELL TYPE: "):
            return lines[i].removeprefix("# ! CELL TYPE: ").strip()
    return "markdown"


def cell_content_range(lines: list[str], start: int, end: int) -> tuple[int, int] | None:
    """The part of a master cell (1-indexed, inclusive lines) that is its content: no r''' wrapper, no blank edges."""
    start, end = max(start, 1), min(end, len(lines))
    while start <= end and (lines[start - 1].strip() in _WRAPPER_LINES or not lines[start - 1].strip()):
        start += 1
    while end >= start and (lines[end - 1].strip() in _WRAPPER_LINES or not lines[end - 1].strip()):
        end -= 1
    return (start, end) if start <= end else None


class _LineMap:
    """Lines of the merged master file <-> lines of the PR head's, wherever the two have the same text."""

    def __init__(self, merged: list[str], head: list[str]):
        self.to_head: dict[int, int] = {}
        if merged == head:
            self.to_head = {i: i for i in range(1, len(merged) + 1)}
        else:
            # (linediff, not difflib by itself: that takes a second over a long master file, on every request)
            for tag, i1, i2, j1, _ in linediff.opcodes(merged, head):
                if tag == "equal":
                    for k in range(i2 - i1):
                        self.to_head[i1 + k + 1] = j1 + k + 1
        self.to_merged = {h: m for m, h in self.to_head.items()}

    def head_range(self, start: int, end: int) -> tuple[int, int] | None:
        """The head's lines for merged lines start..end, if they're all there, in one piece."""
        mapped = [self.to_head.get(i) for i in range(start, end + 1)]
        if None in mapped or mapped != list(range(mapped[0], mapped[0] + len(mapped))):
            return None
        return mapped[0], mapped[-1]


def diff_hunks(patch: str | None) -> list[tuple[int, int]]:
    """The head-side line ranges (inclusive) of each hunk in a unified diff: the lines a review comment can be on."""
    hunks = []
    for match in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", patch or "", re.MULTILINE):
        start, count = int(match.group(1)), int(match.group(2) or 1)
        if count:
            hunks.append((start, start + count - 1))
    return hunks


_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def before_the_pr(head: list[str], patch: str, first: int, last: int) -> tuple[list[str] | None, str]:
    """Lines first..last of a file at the pull request's head as they were before it, read back from its diff
    (`patch`, as GitHub's API gives it for the file): the lines it added are taken out, and the lines it removed
    are put back. Returns (lines, "") or (None, why not).

    Lines the PR removed from right above or below these lines, with no unchanged line between, are put back too:
    a line taken off the start of a paragraph is part of what the paragraph was. A change that replaces these
    lines together with their neighbours, in one go, can't be undone for these lines alone."""
    put_back: dict[int, list[str]] = {}  # head line -> the removed lines that go back in before it
    added: set[int] = set()
    run, at = None, 0  # the change being read (removed lines, then added ones), and the head line the diff is at
    runs = []
    for line in patch.split("\n"):
        hunk = _HUNK_RE.match(line)
        if hunk:
            run, at = None, int(hunk.group(1))
            continue
        if not at or line.startswith("\\"):  # before the first hunk; "\ No newline at end of file"
            continue
        if line[:1] in "-+":
            if run is None:
                run = {"at": at, "added": 0, "removed": []}
                runs.append(run)
            if line[0] == "-":
                run["removed"].append(line[1:])
                continue
            run["added"] += 1
        else:
            run = None
        # an added or an unchanged line: it is line `at` of the head, if the diff is of this file as it is now
        if at <= len(head) and head[at - 1] != line[1:]:
            return None, "the pull request has changed since this page was loaded: reload it"
        at += 1
    for run in runs:
        a, b = run["at"], run["at"] + run["added"] - 1
        if not run["added"]:
            if first <= a <= last + 1:
                put_back.setdefault(a, []).extend(run["removed"])
        elif b < first or a > last:
            continue
        elif first <= a and b <= last:
            put_back.setdefault(a, []).extend(run["removed"])
            added.update(range(a, b + 1))
        elif not run["removed"]:  # new lines, some of them here: those go
            added.update(range(max(a, first), min(b, last) + 1))
        else:
            return None, "the pull request rewrote this part together with the part next to it"
    lines = []
    for n in range(first, last + 1):
        lines.extend(put_back.get(n, []))
        if n not in added:
            lines.append(head[n - 1])
    lines.extend(put_back.get(last + 1, []))
    return lines, ""


def in_one_hunk(hunks: list[tuple[int, int]], start: int, end: int) -> bool:
    return any(a <= start and end <= b for a, b in hunks)


def changed_span(old: list[str], new: list[str]) -> tuple[int, int, int, int]:
    """old[a:b] -> new[c:d] is the edit, with the common lines at either end left out. A pure insertion takes in the
    line before it (or after, at the start), since a suggestion has to replace at least one line. review.js
    computes the same span to tell the reviewer, while they type, whether their edit can be a one-click suggestion."""
    p = 0
    while p < len(old) and p < len(new) and old[p] == new[p]:
        p += 1
    q = 0
    while q < len(old) - p and q < len(new) - p and old[-1 - q] == new[-1 - q]:
        q += 1
    a, b, c, d = p, len(old) - q, p, len(new) - q
    if a == b:
        if a > 0:
            a, c = a - 1, c - 1
        elif b < len(old):
            b, d = b + 1, d + 1
    return a, b, c, d


def _normalise(text: str) -> str:
    """Rendered text and its markdown source, compared loosely: no markup characters, case or extra spaces."""
    return re.sub(r"\s+", " ", re.sub(r"[*_`#>\[\]()!|\\$]", "", text)).strip().lower()


def quote_lines(lines: list[str], quote: str, line: str = "") -> tuple[int, int] | None:
    """The (0-indexed, inclusive) source lines a quote of the rendered page came from, if it can be found. `line` is
    the whole line of the page it begins on: a name can be on many lines of a code cell."""
    quoted = [_normalise(l) for l in quote.splitlines() if _normalise(l)]
    if not quoted:
        return None
    first, last = quoted[0][:40], quoted[-1][-40:]
    norm, line = [_normalise(l) for l in lines], _normalise(line)
    for i in sorted(range(len(norm)), key=lambda i: (norm[i] != line, line not in norm[i])):
        if first and first in norm[i]:
            for j in range(i, len(norm)):
                if last in norm[j]:
                    return i, j
            return i, i
    return None


# ------------------------------------------------------------------------------------------------ the PR's sources


class Moved(Exception):
    """The block a comment or edit was made on isn't in the preview any more: the pull request changed its text."""


class Stale(Exception):
    """A page asked about a block by line numbers that aren't that block's any more: the page was loaded before
    the preview was last rebuilt (the pull request was pushed to, or main moved), and a browser keeps a page for a
    few minutes."""

    message = ("This page is older than the pull request's preview, which has been rebuilt since it was loaded: "
               "these aren't this part's lines any more.")


def block_hash(lines: list[str]) -> str:
    """The hash a page's marker gives for a block's master lines (the content repo's converter computes the same)."""
    return hashlib.sha1("\n".join(lines).encode()).hexdigest()[:8]


_sources: dict[tuple, tuple] = {}  # (repo, pr, path, head, hash of the merged text) -> ReviewContext.sources()
_sources_lock = threading.Lock()
_SOURCES_KEPT = 24  # master files (a megabyte or so each, with the map)


class ReviewContext:
    """What's needed to place comments on one PR preview: its master files, merged and at the head, and its diff."""

    def __init__(self, preview: dict, fetch_preview_text):
        self.preview = preview
        self.pr = preview["pr"]
        self.head_sha = preview["head_sha"]
        self.masters = [m for m in preview.get("masters", []) if MASTER_PATH_RE.match(m)]
        self._fetch_preview_text = fetch_preview_text
        self._files: dict[str, dict] | None = None
        self._maps: dict[str, tuple[list[str], list[str], _LineMap]] = {}

    def check_path(self, path: str) -> None:
        if path not in self.masters:
            raise Http404("Not a master file of this preview")

    def files(self) -> dict[str, dict]:
        """What the pull request changes, up to the commit the preview shows, as GitHub's API lists it: {path: file}.

        (Not what it changes by now: a review goes on the commit the preview shows, and GitHub checks the lines of its
        comments against that commit's diff.)"""
        if self._files is None:
            pull = f"/repos/{repo()}/pulls/{self.pr}"
            base = quote(_github_get(pull)["base"]["ref"], safe="")
            change = f"/repos/{repo()}/compare/{base}...{self.head_sha}"
            files = _github_get(f"{change}?per_page=1", keep=600)["files"]  # (one of its commits, and all its files...)
            if len(files) == 300:  # (...or the first 300 of them: then the latest commit's have to do)
                change, files = pull, _github_get(f"{pull}/files?per_page=100", paginate=True)
            self._files = {f["filename"]: f for f in files}
            long = [f for f in files if f["filename"] in self.masters and f["status"] != "added" and "patch" not in f]
            if long:
                # GitHub leaves out the lines of a long change, but takes comments on them all the same. The .diff has them
                from . import audit  # (audit.py builds on this module)

                try:
                    diff = audit._files_of(_github_get(change, accept="application/vnd.github.diff", keep=0))
                    for f in long:
                        f["patch"] = diff.get(f["filename"], {}).get("patch", "")
                except requests.RequestException:
                    logger.warning("No .diff of PR #%s: comments on its long changes go on the whole file", self.pr)
        return self._files

    def sources(self, path: str) -> tuple[list[str], list[str], _LineMap]:
        """(merged lines, head lines, map between them) for one of the preview's master files."""
        self.check_path(path)
        if path not in self._maps:
            text = self._fetch_preview_text(path)
            # What is worked out from a file's text is kept from one request to the next: every click on "Edit"
            # asks for it. (The text itself is fetched again, cheaply, to see that the preview is still that one.)
            key = (repo(), self.pr, path, self.head_sha, hashlib.sha1(text.encode()).hexdigest())
            with _sources_lock:
                kept = _sources.get(key)
            if kept is None:
                merged = text.splitlines()
                if re.fullmatch(r"[0-9a-f]{40}", self.head_sha):
                    head = _github_get(  # a file at a commit never changes: kept for an hour
                        f"/repos/{repo()}/contents/{path}?ref={self.head_sha}", accept="application/vnd.github.raw",
                        keep=3600,
                    ).splitlines()
                else:
                    head = merged
                kept = (merged, head, _LineMap(merged, head))
                with _sources_lock:
                    _sources[key] = kept
                    while len(_sources) > _SOURCES_KEPT:
                        del _sources[next(iter(_sources))]
            self._maps[path] = kept
        return self._maps[path]

    def anchor(self, item: dict) -> tuple[int, int]:
        """The lines of the block a draft item was made on, as they are in the preview now.

        A draft is kept in the reviewer's browser, with the line numbers its block had when it was written. If the
        pull request has been pushed to since, those numbers can be other text now: posting to them would put the
        comment, or worse the edit, on the wrong lines. So an item carries what its block was (the hash from the
        page's marker, and for an edit the text itself) and is placed by that: where it says if the block is still
        there, wherever the block has moved to if it is found once elsewhere, and otherwise not at all (Moved).
        An item with neither (from an older draft) is taken at its word. One on a block with copies in the file also
        says which heading its block was `under`: a copy under another heading won't do.
        """
        merged = self.sources(item["path"])[0]
        start, end = item["start"], min(item["end"], len(merged))
        digest, original = item.get("hash"), item.get("original")
        its = lambda i: not item.get("under") or previews.heading_above(merged, i + 1) == item["under"]
        if digest:
            if block_hash(merged[start - 1 : end]) == digest and its(start - 1):
                return start, end
            size = item["end"] - item["start"] + 1
            found = [i for i in range(len(merged) - size + 1) if block_hash(merged[i : i + size]) == digest and its(i)]
            if len(found) == 1:
                return found[0] + 1, found[0] + size
        if original is not None:
            text = original.split("\n")
            content = cell_content_range(merged, start, end)
            if content and merged[content[0] - 1 : content[1]] == text and its(content[0] - 1):
                return start, end
            found = [i for i in _find(merged, text) if its(i)]
            if len(found) == 1:
                return found[0] + 1, found[0] + len(text)
        if digest or original is not None:
            raise Moved(item["path"])
        return start, end

    def locate(self, path: str, start: int, end: int, digest: str | None = None) -> dict:
        """Where a cell (merged lines from its marker) is in the PR's head, and how a comment on it can be posted.
        `digest` is the hash the page's marker gave for the cell: if its lines aren't those any more, Stale."""
        merged, head, line_map = self.sources(path)
        if digest and block_hash(merged[max(start, 1) - 1 : end]) != digest:
            raise Stale(path)
        content = cell_content_range(merged, start, end)
        if content is None:
            raise Http404("Empty cell")
        head_range = line_map.head_range(*content)
        result = {
            "path": path,
            "merged_start": content[0],
            "merged_end": content[1],
            "anchored": head_range is not None,
            "in_diff": False,
            "head_start": None,
            "head_end": None,
            "lines": merged[content[0] - 1 : content[1]],
            "cell_type": cell_type_at(merged, content[0]),
        }
        if head_range is not None:
            result["head_start"], result["head_end"] = head_range
            result["lines"] = head[head_range[0] - 1 : head_range[1]]
            changed = self.files().get(path, {})
            # Every line of a file the PR adds is in its diff. (For a very large one GitHub's API sends no patch
            # to read that from, though it takes line comments and suggestions anywhere in it: a new day's master.)
            in_diff = [(1, len(head))] if changed.get("status") == "added" else diff_hunks(changed.get("patch"))
            hunks = [(max(a, head_range[0]), min(b, head_range[1])) for a, b in in_diff
                     if a <= head_range[1] and b >= head_range[0]]
            result["hunks"] = hunks  # the parts of this cell a line comment or suggestion can go on
            result["in_diff"] = bool(hunks)
        return result


    def before(self, path: str, start: int, end: int, digest: str | None = None) -> dict:
        """What a cell's lines (merged lines from its marker) were before the pull request, for "put it back as it
        was": {"lines": [...]} (with "new" if the PR added them all, so there is nothing to put back),
        {"unchanged": True} if the PR doesn't change them, or {"reason": "..."} if it can't be told."""
        where = self.locate(path, start, end, digest)
        if not where["anchored"]:
            return {"reason": "main has changed these lines since the pull request was last updated"}
        changed = self.files().get(path)
        if changed is None:
            return {"unchanged": True}
        if changed.get("status") == "added":
            return {"lines": [], "new": True}
        if not changed.get("patch"):
            return {"reason": "the change to this file is too large for GitHub to describe"}
        head = self.sources(path)[1]
        first, last = where["head_start"], where["head_end"]
        lines, why = before_the_pr(head, changed["patch"], first, last)
        if lines is None:
            return {"reason": why}
        if lines == head[first - 1 : last]:
            return {"unchanged": True}
        return {"lines": lines, "new": not lines}


# ----------------------------------------------------------------------------------------- the comments on the PR


def existing_comments(context: ReviewContext) -> dict:
    """The PR's review comments on the preview's master files, as threads placed on merged lines."""
    comments = _github_get(
        f"/repos/{repo()}/pulls/{context.pr}/comments?per_page=100", accept="application/vnd.github.full+json",
        paginate=True,
    )
    roots: dict[int, dict] = {}
    replies: list[dict] = []
    outdated = 0
    for c in comments:
        entry = {
            "id": c["id"],
            "user": (c.get("user") or {}).get("login", "ghost"),
            "avatar_url": (c.get("user") or {}).get("avatar_url", ""),
            "html": c.get("body_html", ""),  # GitHub's own sanitised rendering of the comment
            "url": c.get("html_url", ""),
            "created_at": c.get("created_at", ""),
        }
        if c.get("in_reply_to_id"):
            replies.append({**entry, "parent": c["in_reply_to_id"]})
            continue
        path = c.get("path")
        if path not in context.masters:
            continue
        head_line = c.get("line")
        if c.get("subject_type") == "file":  # GitHub says line 1. One this tool posted names its lines, in its own commit
            tag = LINES_TAG_RE.search(c.get("body") or "")
            head_line = int(tag.group(2)) if tag and c.get("original_commit_id") == context.head_sha else None
        if head_line is None:
            outdated += 1
            continue
        merged_line = context.sources(path)[2].to_merged.get(head_line)
        if merged_line is None:
            outdated += 1
            continue
        roots[c["id"]] = {**entry, "path": path, "merged_line": merged_line, "head_line": head_line, "replies": []}
    for reply in sorted(replies, key=lambda r: r["created_at"]):
        if reply["parent"] in roots:
            roots[reply["parent"]]["replies"].append(reply)
    return {"threads": list(roots.values()), "outdated": outdated}


# ------------------------------------------------------------------------------------------- building the review


def _fence(text: str, info: str) -> str:
    longest = max((len(m) for m in re.findall(r"`{3,}", text)), default=2)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{info}\n{text}\n{fence}"


def new_lines(item: dict) -> list[str]:
    """The lines an edit puts in place of its block's lines: none, if its text is empty (the edit removes them)."""
    return item["replacement"].split("\n") if item["replacement"] else []


def _suggestion(lines: list[str]) -> str:
    """A suggestion block. With nothing in it, GitHub removes the lines it is on."""
    return _fence("\n".join(lines), "suggestion") if lines else "```suggestion\n```"


def _quote(text: str) -> str:
    return "\n".join("> " + line for line in text.strip().splitlines())


def build_comment(item: dict, where: dict) -> dict:
    """One draft item, placed by ReviewContext.locate, as what to post.

    GitHub only takes line comments, and so suggestions, on lines in the PR's diff, while a master cell is usually
    much longer than a diff hunk. So the comment goes on as few lines as it's about: a suggestion on the lines its
    edit changes, a comment with a quote on the quoted lines, any other comment on the part of the cell in the diff.
    If those lines are in the diff it's a line comment there; if not, a file-level comment that says which lines."""
    lines = where["lines"]
    hunks = where.get("hunks") or []
    parts = []
    if item.get("quote"):
        # (code as code: as text, __init__ is bold on GitHub, and @t.no_grad() calls the person named t)
        parts.append(_quote(_fence(item["quote"], "python") if where.get("cell_type") == "code" else item["quote"]))
    if item.get("body"):
        parts.append(item["body"].strip())

    new = new_lines(item) if item.get("replacement") is not None else None
    is_suggestion = item["kind"] == "suggestion" and new is not None and new != lines
    if is_suggestion:
        a, b, c, d = changed_span(lines, new)
        span = (a, b - 1)
    elif item.get("quote") and (found := quote_lines(lines, item["quote"], item.get("line", ""))):
        span = found
    elif hunks and where["anchored"]:
        span = (hunks[0][0] - where["head_start"], hunks[0][1] - where["head_start"])
    else:
        span = (0, len(lines) - 1)

    base = where["head_start"] if where["anchored"] else where["merged_start"]
    first, last = base + span[0], base + span[1]
    if where["anchored"] and in_one_hunk(hunks, first, last):
        if is_suggestion:
            parts.append(_suggestion(new[c:d]))
        comment = {"path": where["path"], "line": last, "side": "RIGHT", "body": "\n\n".join(parts)}
        if first != last:
            comment.update(start_line=first, start_side="RIGHT")
        return {"mode": "line", "comment": comment, "is_suggestion": is_suggestion, "where": where,
                "lines": (first, last), "span": span}

    header = f"**Lines {first}–{last}**" if first != last else f"**Line {first}**"
    if is_suggestion:
        diff = "\n".join(list(difflib.unified_diff(lines, new, n=2, lineterm=""))[2:])  # (without its two header lines)
        parts.append("Suggested change (outside this PR's diff, so it can't be a one-click suggestion):\n\n"
                     + _fence(diff, "diff"))
    note = "" if where["anchored"] else " (main has changed these lines since; numbers are from the preview)"
    # (for existing_comments, which takes the numbers for the PR head's)
    tag = f"\n\n<!-- arena-preview: L{first}-L{last} -->" if where["anchored"] else ""
    body = f"{header}{note}\n\n" + "\n\n".join(parts) + tag
    return {
        "mode": "file",
        "comment": {"path": where["path"], "subject_type": "file", "body": body},
        "is_suggestion": is_suggestion,
        "where": where,
        "lines": (first, last),
        "span": span,
    }


# Characters that change how text reads without showing: the ones that reorder it (a line can then show one thing
# and say another), the ones a browser draws nothing for, and control characters. Shown by name on the confirmation
# pages. (Not the zero-width joiner, nor the two variation selectors that emoji such as 1️⃣ are made with.)
_HIDDEN_RE = re.compile(
    "[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b\u200c\u200e\u200f"
    "\u2028-\u202e\u2060-\u206f\u2800\u3164\ufe00-\ufe0d\ufeff\uffa0\ufff0-\ufffc\U0001d159\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)


def reveal(text: str) -> str:
    """Text with its invisible characters written out, like ⟦U+202E RIGHT-TO-LEFT OVERRIDE⟧."""

    def name(match: re.Match) -> str:
        char = match.group(0)
        return f"⟦U+{ord(char):04X} {unicodedata.name(char, 'CONTROL CHARACTER')}⟧"

    return _HIDDEN_RE.sub(name, text)


MAX_REPORT = 400_000


def report_of(raw: str) -> str:
    """What a preview page sent, as text for the box on a page that says it couldn't be posted: to copy into a
    report of a fault. A draft that is JSON is laid out, with the characters that wouldn't show (and any that
    can't be sent) written as \\u escapes, so it is still the same JSON; anything else is shown as it came, with
    those characters named. Cut at a length."""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    try:
        text = json.dumps(json.loads(raw), ensure_ascii=False, indent=1)
    except (ValueError, RecursionError):
        text = reveal(raw[: 2 * MAX_REPORT]).encode("utf-8", "replace").decode("utf-8")
    else:
        def escaped(match: re.Match) -> str:
            code = ord(match.group(0))
            if code < 0x10000:
                return f"\\u{code:04x}"
            code -= 0x10000
            return f"\\u{0xD800 + (code >> 10):04x}\\u{0xDC00 + (code & 0x3FF):04x}"

        text = re.sub("[\ud800-\udfff]", escaped, _HIDDEN_RE.sub(escaped, text))
    if len(text) > MAX_REPORT:
        text = text[:MAX_REPORT] + f"\n… ({len(text) - MAX_REPORT} more characters, not shown)"
    return text


GONE = ("This preview is gone, or no longer has a file you wrote about: its pull request was merged or closed, or "
        "conflicts with main now.")


def _refused(request, pr: int, error: str, status: int = 400):
    """The page that says nothing was posted (or committed) and why, with the way back to the preview, and what the
    preview sent in a box to copy."""
    return render(request, "previews/review_result.html", {
        "error": error, "pr": pr, "back_url": "" if error == GONE else _safe_back_url(request, request.POST.get("back", "")),
        "report": report_of(request.POST.get("draft", "")),
    }, status=status)


def display_maths(lines: list[str]) -> list[tuple[int, int]]:
    """(first, last) line of each $$ ... $$ in `lines` that takes more than one line."""
    blocks, opened = [], None
    for i, line in enumerate(lines):
        if line.count("$$") % 2:  # it opens one or closes one (a line with both, $$x$$, is a formula by itself)
            if opened is None:
                opened = i
            else:
                blocks.append((opened, i))
                opened = None
    return blocks


def _formula(lines: list[str]) -> str:
    """What is between the $$ of a block of display maths (in a blockquote, without the quote marks)."""
    if all(line.lstrip().startswith(">") for line in lines):
        lines = [re.sub(r"^\s*>\s?", "", line) for line in lines]
    return "\n".join(lines).split("$$", 1)[1].rsplit("$$", 1)[0].strip("\n")


def display(item: dict, planned: dict) -> dict:
    """How the confirmation page shows one comment: its lines, what it says, and the change it suggests.

    `diff` is the change as lines of text: (sign, line). `rows` is the same for the page, which draws maths
    (static/previews/js/maths.js) unless asked for it as typed. A line with its own $...$ is drawn where it is. A
    change inside display maths that takes several lines ($$ on a line of its own, usually) can't be: the changed
    line has no $ on it. For those, `rows` also has the whole formula as it was and as it will be ("formula"), and
    marks the lines of text they stand for ("block"). Only for prose: a $ in a code cell isn't maths."""
    where = planned["where"]
    lines = planned["lines"]
    diff, rows = [], []
    if planned["is_suggestion"]:
        old, new = where["lines"], new_lines(item)
        a, b, c, d = changed_span(old, new)
        diff = ([(" ", l) for l in old[max(0, a - 1) : a]] + [("-", l) for l in old[a:b]]
                + [("+", l) for l in new[c:d]] + [(" ", l) for l in old[b : b + 1]])
        prose = where.get("cell_type") == "markdown"
        was, now = (display_maths(old), display_maths(new)) if prose else ([], [])
        # The formulas the change touches: where it removes or changes lines, and where it adds them (or, if it
        # only removes lines, the one they went from)
        was = [(s, e) for s, e in was if s < b and a <= e]
        now = [(s, e) for s, e in now if (s < d and c <= e if c < d else s < c <= e)]

        def formula(sign: str, side: str, source: list[str], blocks: list, k: int) -> None:
            s, e = blocks[k]
            rows.append({"sign": sign, "text": "$$" + reveal(_formula(source[s : e + 1])) + "$$", "block": f"{side}{k}",
                         "formula": True})

        def text(sign: str, side: str, source: list[str], blocks: list, first: int, last: int) -> None:
            """Lines first..last-1 of `source`, each formula after the last of the lines shown that are in it."""
            where_in = lambda i: next((k for k, (s, e) in enumerate(blocks) if s <= i <= e), None)
            for i in range(first, last):
                k = where_in(i)
                rows.append({"sign": sign, "text": reveal(source[i]), "block": "" if k is None else f"{side}{k}"})
                if sign != " " and k is not None and (i == last - 1 or where_in(i + 1) != k):
                    formula(sign, side, source, blocks, k)

        text(" ", "o", old, was, max(0, a - 1), a)
        text("-", "o", old, was, a, b)
        text("+", "n", new, now, c, d)
        if c == d:
            for k in range(len(now)):
                formula("+", "n", new, now, k)
        text(" ", "o", old, was, b, min(b + 1, len(old)))
    return {
        "file": where["path"].rsplit("/", 1)[-1],
        "path": where["path"],
        "lines": lines,
        "mode": planned["mode"],
        "is_suggestion": planned["is_suggestion"],
        "quote": reveal(item.get("quote", "").strip()),
        "body": reveal(item.get("body", "").strip()),
        "diff": [(sign, reveal(line)) for sign, line in diff],
        "rows": rows,
        "prose": planned["is_suggestion"] and where.get("cell_type") == "markdown",
    }


def _text(value, limit: int, what: str) -> str:
    """A string of the draft, checked: not too long, and text that can be sent (JSON can hold half of a surrogate
    pair, which can't be written as UTF-8)."""
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"bad {what}")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"bad {what}") from None
    return value.replace("\r\n", "\n")


def parse_draft(raw: str) -> dict:
    """The draft the preview page sends, checked field by field (it comes from a page that renders PR content)."""
    try:
        draft = json.loads(raw)
    except RecursionError:  # thousands of nested brackets
        raise ValueError("too deeply nested") from None
    if not isinstance(draft, dict) or not isinstance(draft.get("items"), list):
        raise ValueError("draft must be an object with an items list")
    summary = _text(draft.get("summary", ""), MAX_TEXT, "summary")
    items = []
    for item in draft["items"][: MAX_ITEMS + 1]:
        if not isinstance(item, dict) or item.get("kind") not in ("comment", "suggestion"):
            raise ValueError("bad item")
        path = item.get("path")
        start, end = item.get("start"), item.get("end")
        if not (isinstance(path, str) and MASTER_PATH_RE.match(path)):
            raise ValueError("bad path")
        if not (isinstance(start, int) and isinstance(end, int) and 1 <= start <= end):
            raise ValueError("bad lines")
        clean = {"kind": item["kind"], "path": path, "start": start, "end": end}
        if isinstance(item.get("id"), str) and re.fullmatch(r"[a-z0-9]{1,24}", item["id"]):
            clean["id"] = item["id"]  # the preview's own id for it, handed back once it's posted
        for key in ("body", "quote", "line", "under", "replacement", "original"):
            if item.get(key) is not None:
                clean[key] = _text(item[key], MAX_EDIT if key in ("replacement", "original") else MAX_TEXT, key)
        if isinstance(item.get("hash"), str) and re.fullmatch(r"[0-9a-f]{8,40}", item["hash"]):
            clean["hash"] = item["hash"]  # of the block's lines, from the page's marker: see ReviewContext.anchor
        if clean["kind"] == "comment" and not clean.get("body", "").strip():
            raise ValueError("a comment needs some text")
        if clean["kind"] == "suggestion" and clean.get("replacement") is None and not clean.get("body", "").strip():
            raise ValueError("an edit needs a change")
        items.append(clean)
    if not items and not summary.strip():
        raise ValueError("nothing to post")
    if len(items) > MAX_ITEMS:
        raise ValueError(f"at most {MAX_ITEMS} comments in one review")
    if len(summary) + sum(len(i.get(k, "")) for i in items for k in ("body", "quote", "replacement", "original")) > MAX_DRAFT:
        raise ValueError("too much text for one review: submit it in two parts")
    return {"items": items, "summary": summary.strip()}


# ------------------------------------------------------------------------------------------- committing edits


_FENCE_RE = re.compile(r"^\s*(```|~~~)")


def structure_problem(old: list[str], new: list[str]) -> str | None:
    """Why replacing old with new would break the page's structure (a code block or dropdown left open), if it
    would. Catches edits whose text doesn't cover the whole block, like ones saved before blocks claimed their
    opening ``` and <details> lines."""
    fences = lambda ls: sum(1 for l in ls if _FENCE_RE.match(l))
    if (fences(old) - fences(new)) % 2:
        return "it would leave a code block (```) open or closed by mistake"
    details = lambda ls: sum(l.count("<details") - l.count("</details>") for l in ls)
    if details(old) != details(new):
        return "it would leave a dropdown (<details>) open or closed by mistake"
    return None


CONTEXT_MOST = 200  # lines an edit is found by, at most: its own and the unchanged ones around them


def plan_edit(item: dict, where: dict, sources: tuple | None = None) -> dict:
    """A suggested edit as a text replacement that can be found again in a later version of the file: the lines it
    changes, with up to two unchanged lines either side to tell it apart from other copies of the same text. Given
    the file's `sources` (ReviewContext.sources), it takes as many more as that needs: two exercises' difficulty
    boxes are the same six lines, and an edit to one is told from the other by the heading above. The lines are the
    pull request's; for an edit of lines that main wrote they are the page's, so it is found nowhere in the pull
    request's file, rather than on a copy there."""
    old = where["lines"]
    new = new_lines(item)
    a, b, c, d = changed_span(old, new)
    base = where["head_start"] if where["anchored"] else where["merged_start"]
    before, after = old[max(0, a - 2) : a], old[b : b + 2]
    if sources is not None:
        merged, head, line_map = sources
        there = line_map.head_range(where["merged_start"] + a, where["merged_start"] + b - 1)
        lines, first = (head, there[0] - 1) if there else (merged, where["merged_start"] - 1 + a)
        before, after = _told_apart(lines, first, first + b - a, new[c:d], len(before), len(after))
    return {
        "id": item.get("id"),
        "path": where["path"],
        "old": old[a:b],
        "new": new[c:d],
        "before": before,
        "after": after,
        "hint": base + a,  # where it was, to say so if it can't be found
    }


def _told_apart(lines: list[str], first: int, last: int, new: list[str], above: int, below: int) -> tuple[list[str], list[str]]:
    """The lines above and below lines[first:last] to find it by: `above` and `below` of them, and then a line more
    on each side for as long as the same lines are somewhere else in the file too, or it looks somewhere as if `new`
    were in their place already (one more of several equal lines, or one fewer)."""
    lo, hi = first - above, last + below
    done = lines[lo:first] + new + lines[last:hi]
    others = [(i, i + hi - lo) for i in _find(lines, lines[lo:hi]) if i != lo] + [(i, i + len(done)) for i in _find(lines, done)]
    while others and (lo > 0 or hi < len(lines)) and hi - lo < CONTEXT_MOST:
        up, down = lo > 0, hi < len(lines)
        # A copy is still one if the line above it (and the one below) is the same as here
        others = [(i - up, j + down) for i, j in others
                  if (not up or (i > 0 and lines[i - 1] == lines[lo - 1]))
                  and (not down or (j < len(lines) and lines[j] == lines[hi]))]
        lo, hi = lo - up, hi + down
    return lines[lo:first], lines[last:hi]


def _find(lines: list[str], block: list[str]) -> list[int]:
    n = len(block)
    if not n:
        return list(range(len(lines) + 1))  # (no lines: they are everywhere)
    start = block[0]
    return [i for i in range(len(lines) - n + 1) if lines[i] == start and lines[i : i + n] == block]


def apply_edits(text: str, edits: list[dict]) -> tuple[str, list[str]]:
    """Apply planned edits to a file's text by finding each one's lines (with their context) in it. Returns the new
    text and a reason for each edit that couldn't be placed: then nothing should be committed."""
    lines = text.split("\n")
    spans, problems = [], []
    for edit in edits:
        hits = [i + len(edit["before"]) for i in _find(lines, edit["before"] + edit["old"] + edit["after"])]
        # (asked first: its old lines can still be found then, at the end of a file, where lines repeat, or put there by
        # another edit)
        if edit["new"] != edit["old"] and _find(lines, edit["before"] + edit["new"] + edit["after"]):
            problems.append(f"{edit['path']} line {edit['hint']}: the pull request's file has this edit already")
        elif len(hits) == 1:
            spans.append((hits[0], hits[0] + len(edit["old"]), edit))
        elif not hits:
            problems.append(f"{edit['path']} line {edit['hint']}: the text you edited isn't in the pull request's file "
                            "here (main wrote it, or it has changed since)")
        else:
            problems.append(f"{edit['path']} line {edit['hint']}: the text you edited appears more than once")
    spans.sort(key=lambda s: s[0])
    for (a1, b1, _), (a2, _b2, e2) in zip(spans, spans[1:]):
        if a2 < b1:
            problems.append(f"{e2['path']} line {e2['hint']}: overlaps another of your edits")
    if problems:
        return text, problems
    for a, b, edit in reversed(spans):
        lines[a:b] = edit["new"]
    return "\n".join(lines), []


def file_diff(path: str, old: str, new: str) -> list[tuple[str, str]]:
    """A unified diff of one file, as (sign, line) rows for the confirm page."""
    rows = []
    for line in list(difflib.unified_diff(old.split("\n"), new.split("\n"), lineterm="", n=2))[2:]:  # (no header lines)
        rows.append(("@", line) if line.startswith("@@") else (line[:1] or " ", line[1:]))
    return rows


def git_patch(path: str, old: str, new: str) -> str:
    """The change from `old` to `new` in one file as `git apply` takes it (a unified diff, three lines of context)."""
    lines = difflib.unified_diff(old.split("\n"), new.split("\n"), fromfile=f"a/{path}", tofile=f"b/{path}", lineterm="", n=3)
    return f"diff --git a/{path} b/{path}\n" + "\n".join(lines) + "\n"


# --------------------------------------------------------------------------------------------- the preview's API


def _site():
    from .. import views  # pages/views.py imports this module, so it is imported late here

    return views


def _context_for(pr: int) -> ReviewContext:
    from . import audit  # (audit.py builds on this module)

    preview = previews.get_preview(pr)
    audited = audit.audit_for(pr)
    if audited:  # a preview built on this machine: its files and the PR's diff are read here, not from GitHub
        return audit.Context(preview, audited)
    return ReviewContext(preview, lambda path: previews.fetch_text(pr, path))


def _static_url(path: str) -> str:
    """The URL of one of the site's static files, or "" if it isn't among the collected ones (what needs it is then
    off, rather than every preview page failing)."""
    try:
        return static(path)
    except ValueError:
        return ""


def page_config(preview: dict, request) -> dict:
    """What a preview page tells review.js (as JSON in the page): where to send a review, and what is switched on."""
    from . import audit

    main = main_site_url(request) if request else ""
    return {
        "pr": preview["pr"],
        "enabled": bool(preview["masters"]),
        "startUrl": f"{main}/review/pr-{preview['pr']}/start/" if request else "",
        # Where edits can be committed, if they can be: on the same page
        "commitUrl": f"{main}/review/pr-{preview['pr']}/start/" if request and commits_enabled() else "",
        "patchUrl": f"{main}/review/pr-{preview['pr']}/patch/" if request else "",
        "prUrl": preview["pr_url"],
        # To show an edit to a code cell as the website will: the converter's files, and the worker that runs them
        "converterUrl": f"/pr-preview/pr-{preview['pr']}/api/review/converter/" if request else "",
        "converterWorker": _static_url("previews/js/convert-worker.js") if request else "",
        # An audit on this machine (audit.py): edits are the checkout's files, not a draft in the browser
        "audit": audit.page_config(preview) if request else None,
    }


def _json_api(view):
    """A view the preview's script calls: whatever goes wrong, the answer is JSON it can read ({"error": ...}), not
    the site's "not found" or error page."""

    @functools.wraps(view)
    def answered(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except Http404 as e:
            return JsonResponse({"error": str(e) or "Not found"}, status=404)
        except Exception:  # noqa: BLE001 (it is logged; the page gets something it can show)
            logger.exception("review API %s", request.path)
            return JsonResponse({"error": "The site hit an error answering this"}, status=500)

    return answered


@require_GET
@_json_api
def source_api(request, pr: int):
    """GET .../api/review/source/?path=&start=&end= : a cell's lines in the PR's head, and whether it's in the diff."""
    context = _context_for(pr)
    try:
        start, end = int(request.GET.get("start", "")), int(request.GET.get("end", ""))
    except ValueError:
        return HttpResponseBadRequest("start and end must be line numbers")
    try:
        where = context.locate(request.GET.get("path", ""), start, end, request.GET.get("hash") or None)
    except Stale:
        return JsonResponse({"error": Stale.message, "stale": True}, status=409)
    except requests.RequestException as e:
        logger.warning("review source for PR #%s: %s", pr, e)
        return JsonResponse({"error": "Couldn't read the pull request from GitHub"}, status=502)
    return JsonResponse(where)


@require_GET
@_json_api
def before_api(request, pr: int):
    """GET .../api/review/before/?path=&start=&end= : a cell's lines as they were before the pull request (see
    ReviewContext.before), for the editor's "Put back as it was"."""
    context = _context_for(pr)
    try:
        start, end = int(request.GET.get("start", "")), int(request.GET.get("end", ""))
    except ValueError:
        return HttpResponseBadRequest("start and end must be line numbers")
    try:
        return JsonResponse(context.before(request.GET.get("path", ""), start, end, request.GET.get("hash") or None))
    except Stale:
        return JsonResponse({"error": Stale.message, "stale": True}, status=409)
    except requests.RequestException as e:
        logger.warning("review before for PR #%s: %s", pr, e)
        return JsonResponse({"error": "Couldn't read the pull request from GitHub"}, status=502)


@require_GET
@_json_api
def master_api(request, pr: int):
    """GET .../api/review/master/?path= : one of the preview's master files (as merged into main), so the page can
    work out which lines each of its blocks came from."""
    context = _context_for(pr)
    path = request.GET.get("path", "")
    context.check_path(path)
    try:
        merged = context.sources(path)[0]
    except requests.RequestException as e:
        logger.warning("review master for PR #%s: %s", pr, e)
        return JsonResponse({"error": "Couldn't read the pull request from GitHub"}, status=502)
    return JsonResponse({"path": path, "lines": merged})


@csrf_exempt  # it only looks something up; a POST because a block's text can be longer than an address may be
@require_http_methods(["GET", "POST"])
@_json_api
def where_api(request, pr: int):
    """POST .../api/review/where/ {"path", "start", "hash", "original", "under"} : the page and the block of this preview that
    an edit or comment of the review belongs to (see preview.page_of), which the page in the browser can't tell by
    itself when it isn't one of its own. Also GET ?path=&start= , by the line alone."""
    context = _context_for(pr)
    try:
        asked = _json_body(request) if request.method == "POST" else request.GET.dict()
        line = int(asked.get("start", ""))
    except (ValueError, TypeError):
        return JsonResponse({"error": "start must be a line number"}, status=400)
    path, digest = asked.get("path", ""), asked.get("hash") or None
    original, under = asked.get("original"), asked.get("under")
    if not (isinstance(path, str) and isinstance(digest, str | None) and isinstance(original, str | None) and isinstance(under, str | None)
            and len(original or "") <= MAX_EDIT):
        return JsonResponse({"error": "expected a path, and the block's hash and text"}, status=400)
    context.check_path(path)
    try:
        found = previews.page_of(context.preview, path, line, digest, original, under)
    except (Http404, requests.RequestException) as e:
        logger.warning("review where for PR #%s: %s", pr, e)
        return JsonResponse({"error": "Couldn't read the preview from GitHub"}, status=502)
    if found is None:
        return JsonResponse({"error": "No page of this preview is built from that file"}, status=404)
    return JsonResponse(found)


CONVERTER_DIR = "infrastructure/core/conversion"
# What the converter reads besides its own modules (config.yaml is the preview's own, if it has one)
CONVERTER_FILES = ("infrastructure/core/main.py", "infrastructure/core/system_requirements.yaml")
# Read only by a converter that still writes the old Streamlit pages: sent as long as main has it
STREAMLIT_TEMPLATE = "infrastructure/core/templates/streamlit_template.py"
_MODULE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.py")


def _converter_modules() -> list[str]:
    """The content repo's converter, as the paths of its modules on main (or in a local checkout)."""
    for base in _site().LOCAL_ARENA_PATHS:
        folder = base / CONVERTER_DIR
        if folder.is_dir():
            return sorted(f"{CONVERTER_DIR}/{f.name}" for f in folder.glob("*.py") if _MODULE_RE.fullmatch(f.name))
    branch = os.environ.get("GH_BRANCH", "main")
    listed = _github_get(f"/repos/{repo()}/contents/{CONVERTER_DIR}?ref={quote(branch, safe='')}", keep=300)
    return sorted(
        f"{CONVERTER_DIR}/{entry['name']}"
        for entry in listed
        if isinstance(entry, dict) and entry.get("type") == "file" and _MODULE_RE.fullmatch(str(entry.get("name", "")))
    )


@require_GET
@_json_api
def converter_api(request, pr: int):
    """GET .../api/review/converter/ : the content repo's converter and what it reads, {"files": {path: text}}.

    The page runs it in the reader's browser (convert-worker.js) to show an edit to a code cell as the website
    will show it. It is main's converter, read as the site reads a page of main: nothing of it runs here."""
    preview = previews.get_preview(pr)
    site = _site()
    try:
        names = _converter_modules() + list(CONVERTER_FILES)
        files = {name: site._fetch_content(name) for name in names}
        with contextlib.suppress(Http404):
            files[STREAMLIT_TEMPLATE] = site._fetch_content(STREAMLIT_TEMPLATE)
        config = previews.CONFIG_PATH
        files[config] = previews.fetch_text(pr, config) if preview.get("config") else site._fetch_content(config)
    except requests.RequestException as e:
        logger.warning("converter for PR #%s: %s", pr, e)
        return JsonResponse({"error": "Couldn't read the converter from GitHub"}, status=502)
    return JsonResponse({"files": files}, headers={"Cache-Control": "public, max-age=300"})  # (a failure isn't kept)


@csrf_exempt  # the preview origin holds no cookies or sign-in; this only renders the text it is sent
@require_POST
def render_api(request, pr: int):
    """POST .../api/review/render/ {"text"} : markdown rendered as the site renders a page, to show an edit in place."""
    try:
        text = _json_body(request).get("text")
    except ValueError:
        return HttpResponseBadRequest("expected a JSON object")
    if not isinstance(text, str) or len(text) > MAX_EDIT:
        return HttpResponseBadRequest(f"text must be a string of at most {MAX_EDIT} characters")
    # Anyone can call this, and some markdown is slow to render (thousands of code blocks): each address gets so
    # many seconds of it a minute
    who = _client(request)
    if _RENDERING.left(who) <= 0:
        return JsonResponse({"error": "Too much to render at once. Try again in a minute."}, status=429)
    began = time.monotonic()
    try:
        html = _site()._render_markdown(text)
    finally:
        _RENDERING.spend(who, time.monotonic() - began)
    return JsonResponse({"html": html})


def _json_body(request) -> dict:
    try:
        data = json.loads(request.body or b"{}")
    except RecursionError:  # thousands of nested brackets
        raise ValueError("too deeply nested") from None
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


@require_GET
@_json_api
def comments_api(request, pr: int):
    """GET .../api/review/comments/ : the PR's review comments, placed on the preview's master-file lines."""
    context = _context_for(pr)
    try:
        return JsonResponse(existing_comments(context))
    except requests.RequestException as e:
        logger.warning("review comments for PR #%s: %s", pr, e)
        return JsonResponse({"threads": [], "outdated": 0, "error": "Couldn't read the comments from GitHub"})


# --------------------------------------------------------------------------- the main site: confirm, sign in, post


def _cookie_name(request, review_id: str) -> str:
    # One for each review, so that starting a second doesn't lock the first out. __Host- cookies must be Secure;
    # plain http (development) gets the bare name
    return ("__Host-" if request.is_secure() else "") + f"arena-review-{review_id}"


def _pending_key(review_id: str) -> str:
    return f"arena-review:{review_id}"


def _named(item: dict) -> str:
    """A draft item in a few words."""
    said = (item.get("body") or item.get("replacement") or "").strip().split("\n")[0][:60]
    what = "edit" if item["kind"] == "suggestion" else "comment"
    return f"the {what} on {item['path'].rsplit('/', 1)[-1]} near line {item['start']}" + (f" (“{said}”)" if said else "")


def _moved(context: ReviewContext, items: list[dict]) -> list[str]:
    """Put each draft item on the lines its block has now (ReviewContext.anchor), in place. Returns a description
    of each item whose block is gone: nothing should be posted then."""
    gone = []
    for item in items:
        try:
            item["start"], item["end"] = context.anchor(item)
        except Moved:
            gone.append(_named(item))
    return gone


def _moved_page(request, pr: int, gone: list[str]):
    return _refused(
        request, pr,
        "The pull request has changed the text under " + ("one of your comments" if len(gone) == 1 else
        f"{len(gone)} of your comments") + ", so nothing was posted. Open the preview again: it shows "
        "them in red, to redo or delete. It was " + "; ".join(reveal(g) for g in gone) + ".", status=409)


def _too_many_starts(request, pr: int):
    """A response that says so, if this address has started more reviews than one person would (see _Budget)."""
    who = _client(request)
    if _STARTS.left(who) <= 0:
        return render(request, "previews/review_result.html", {
            "error": "Too many reviews were started from your network in the last few minutes. Wait a little, then "
                     "submit yours again from the preview.", "pr": pr}, status=429)
    _STARTS.spend(who)
    return None


def _cant_commit(pull: dict) -> str:
    """Why nothing can be committed to this pull request's branch (`pull`: GitHub's answer about it), or ""."""
    branch, main = pull["head"]["ref"], pull["base"]["repo"]["default_branch"]
    if pull["state"] != "open":
        return "This pull request has been merged or closed."
    if (pull["head"]["repo"] or {}).get("full_name") != pull["base"]["repo"]["full_name"]:
        return "This pull request comes from a fork (someone's own copy of the repo), and the site can't commit to one."
    if branch == main or ".." in branch:  # (git allows no ".." in a name: in an address it would lead to another branch)
        return f"This pull request's branch is {reveal(branch)}, the repo's own, and nothing is committed straight to that."
    return ""


def _plan_commit(context: ReviewContext, items: list[dict], planned: list[dict]) -> dict:
    """What committing a review's edits would do to the pull request's branch as it is now: {"edits", "branch",
    "message"}, for _commit, and for the page the change to each of the "files" and the pull request's "author". Or
    {"why_not"}, a sentence, if they can't be committed."""
    try:
        pull = _github_get(f"/repos/{repo()}/pulls/{context.pr}", keep=0)
        if (why_not := _cant_commit(pull)):
            return {"why_not": why_not}
        edits, files, problems, why = [], [], [], []
        for item, p in zip(items, planned):
            if p["is_suggestion"]:
                edits.append(plan_edit(item, p["where"], context.sources(item["path"])))
                if item.get("body", "").strip():
                    why.append(f"{item['path'].rsplit('/', 1)[-1]} line {edits[-1]['hint']}: {item['body'].strip()}")
        for path in sorted({e["path"] for e in edits}):
            old = _github_get(f"/repos/{repo()}/contents/{path}?ref={pull['head']['sha']}", accept="application/vnd.github.raw",
                              keep=3600)
            new, bad = apply_edits(old, [e for e in edits if e["path"] == path])
            problems += bad
            files.append({"path": path, "diff": [(sign, reveal(line)) for sign, line in file_diff(path, old, new)]})
    except (requests.RequestException, KeyError, TypeError, ValueError) as e:
        logger.warning("commit to PR #%s: %s", context.pr, e)
        return {"why_not": "The pull request's branch couldn't be read from GitHub just now."}
    if problems:
        return {"why_not": "; ".join(p.rsplit("/", 1)[-1] for p in problems) + "."}
    # (the reasons typed with the edits aren't posted anywhere else)
    names = ", ".join(f["path"].rsplit("/", 1)[-1] for f in files)
    message = f"Edit {names} from the website preview" + "".join("\n\n" + w for w in why)
    return {"edits": edits, "branch": pull["head"]["ref"], "message": reveal(message), "files": files,
            "author": pull["user"]["login"]}


@csrf_exempt  # the preview is another origin, by design; nothing happens here until "Post" on the page it returns
@require_POST
@never_cache
def start(request, pr: int):
    """The preview's "Submit review": resolve the draft against the PR, and show what would be posted."""
    if (busy := _too_many_starts(request, pr)) is not None:
        return busy
    try:
        draft = parse_draft(request.POST.get("draft", ""))
    except (ValueError, json.JSONDecodeError) as e:
        return _refused(request, pr, f"That review couldn't be read: {e}")
    try:
        context = _context_for(pr)
        if (moved := _moved(context, draft["items"])):
            return _moved_page(request, pr, moved)
        planned = [build_comment(item, context.locate(item["path"], item["start"], item["end"])) for item in draft["items"]]
        if (others := {i["path"].rsplit("/", 1)[-1] for i in draft["items"] if i["path"] not in context.files()}):
            return _refused(request, pr, f"The pull request doesn't change {', '.join(sorted(others))}, and GitHub takes review "
                            "comments only on files a pull request changes. Put those in a comment on the pull request itself.")
    except Http404:
        return _refused(request, pr, GONE)
    except requests.RequestException as e:
        logger.warning("review start for PR #%s: %s", pr, e)
        return _refused(request, pr, "Couldn't read the pull request from GitHub. Try again in a minute.", status=502)
    broken = [
        f"{p['where']['path'].rsplit('/', 1)[-1]} line {p['where']['head_start'] or p['where']['merged_start']}: {why}"
        for item, p in zip(draft["items"], planned)
        if item["kind"] == "suggestion" and item.get("replacement") is not None
        and (why := structure_problem(p["where"]["lines"], new_lines(item)))
    ]
    if broken:
        return _refused(request, pr, "Some edits would break the page, so nothing was posted. Open each one in the "
                        "preview and redo it (Edit), or delete it: " + "; ".join(broken))
    # An edit that changes nothing and says nothing would be an empty comment; one that changes a very long block
    # all over can be more than GitHub takes in one comment
    for item, p in zip(draft["items"], planned):
        where = f"{p['where']['path'].rsplit('/', 1)[-1]} line {p['lines'][0]}"
        if item["kind"] == "suggestion" and not p["is_suggestion"] and not item.get("body", "").strip():
            return _refused(request, pr, f"The edit at {where} doesn't change anything. Delete it in the preview, or "
                            "change the text.")
        if len(p["comment"]["body"]) > MAX_COMMENT:
            return _refused(request, pr, f"The edit at {where} changes too much to post as one comment. Make it as "
                            "two or more smaller edits.")
    n_edits = sum(p["is_suggestion"] for p in planned)
    commit = _plan_commit(context, draft["items"], planned) if n_edits and commits_enabled() else {}
    review_id = secrets.token_urlsafe(16)
    nonce = secrets.token_urlsafe(24)
    cache.set(_pending_key(review_id), {
        "pr": pr, "head_sha": context.head_sha, "summary": draft["summary"],
        "comments": [{"mode": p["mode"], "comment": p["comment"], "is_edit": p["is_suggestion"], "id": item.get("id", ""),
                      "named": reveal(_named(item))} for item, p in zip(draft["items"], planned)], "nonce": nonce,
        "ids": [i["id"] for i in draft["items"] if i.get("id")], "commit": commit,
        "back": _safe_back_url(request, request.POST.get("back", "")), "report": report_of(request.POST.get("draft", "")),
    }, REVIEW_TTL)
    response = render(request, "previews/review_confirm.html", {
        "pr": pr,
        "pr_url": f"{web_url()}/{repo()}/pull/{pr}",
        "head_sha": context.head_sha,
        "review_id": review_id,
        "summary": reveal(draft["summary"]),
        "hidden_characters": any(
            _HIDDEN_RE.search(text) for item in draft["items"] + [{"body": draft["summary"]}]
            for text in (item.get("body", ""), item.get("quote", ""), item.get("replacement") or "")
        ),
        "planned": (shown := [display(item, p) for item, p in zip(draft["items"], planned)]),
        # (drawn on the page, by maths.js, which is loaded only if there is some)
        "maths": any("$" in row["text"] for item in shown if item["prose"] for row in item["rows"]),
        "n_suggestions": sum(p["is_suggestion"] and p["mode"] == "line" for p in planned),
        "n_edits": n_edits,  # what "Download as .patch" would hold
        "commit": commit, "branch": reveal(commit.get("branch", "")), "n_comments": len(planned) - n_edits,
        "posting_enabled": posting_enabled(),
        "back_url": _safe_back_url(request, request.POST.get("back", "")),
        "report": report_of(request.POST.get("draft", "")),  # for "Copy my edits"
    })
    # (as long as the site can keep the review: that counts anew at "Sign in", and again for the page that says how it went)
    response.set_cookie(_cookie_name(request, review_id), nonce, max_age=3 * REVIEW_TTL, secure=request.is_secure(),
                        httponly=True, samesite="Lax", path="/")
    return response


@csrf_exempt  # as start(): it only works out the change the draft it is sent would make, and writes nothing
@require_POST
@never_cache
def patch(request, pr: int):
    """"Download as .patch": the draft's edits as a patch file against the pull request's head, to apply on its
    branch with `git apply`. A review's comments have no place in one."""
    if (busy := _too_many_starts(request, pr)) is not None:
        return busy
    try:
        draft = parse_draft(request.POST.get("draft", ""))
    except (ValueError, json.JSONDecodeError) as e:
        return _refused(request, pr, f"Those edits couldn't be read: {e}")
    items = [i for i in draft["items"] if i["kind"] == "suggestion" and i.get("replacement") is not None]
    if not items:
        return _refused(request, pr, "There are no edits to put in a patch (a comment isn't a change to a file).")
    parts, problems = [], []
    try:
        context = _context_for(pr)
        if (moved := _moved(context, items)):
            return _moved_page(request, pr, moved)
        edits = [plan_edit(i, context.locate(i["path"], i["start"], i["end"]), context.sources(i["path"])) for i in items]
        for path in sorted({e["path"] for e in edits}):
            old = "\n".join(context.sources(path)[1])
            new, bad = apply_edits(old, [e for e in edits if e["path"] == path])
            problems += bad
            if new != old:
                parts.append(git_patch(path, old, new))
    except Http404:
        return _refused(request, pr, GONE)
    except requests.RequestException as e:
        logger.warning("review patch for PR #%s: %s", pr, e)
        return _refused(request, pr, "Couldn't read the pull request from GitHub. Try again in a minute.", status=502)
    if problems:
        return _refused(request, pr, "Some edits couldn't be placed in the pull request's files, so there is no patch: "
                        + "; ".join(reveal(p) for p in problems))
    if not parts:
        return _refused(request, pr, "Those edits don't change anything, so there is nothing to put in a patch.")
    # (git takes what comes before the first "diff --git" as a note, and leaves it out)
    left_out = len(draft["items"]) - len(items)
    note = [f"Edits from the website preview of {repo()}#{pr}, against commit {context.head_sha}.",
            "Apply them on the pull request's branch with:  git apply <this file>"]
    if left_out:
        note.append(f"({left_out} comment{'s' if left_out != 1 else ''} of the review {'are' if left_out != 1 else 'is'} not in it.)")
    response = HttpResponse("\n".join(note) + "\n\n" + "".join(parts), content_type="text/x-patch; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="pr-{pr}-edits.patch"'
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _safe_back_url(request, url: str) -> str:
    """The preview page the review came from, if it is one (the value comes from that page)."""
    preview = os.environ.get("PREVIEW_SITE_URL", "").rstrip("/") or request.build_absolute_uri("/").rstrip("/")
    if preview and url.startswith(preview + "/pr-preview/"):
        return url
    if url.startswith("/pr-preview/") and not url.startswith("//"):
        return url
    return ""


def _pending(request, review_id: str) -> dict | None:
    pending = cache.get(_pending_key(review_id))
    if not pending or not secrets.compare_digest(pending["nonce"], request.COOKIES.get(_cookie_name(request, review_id), "")):
        return None
    return {**pending, "id": review_id}


@require_POST
@never_cache
def authorize(request, review_id: str):
    """"Sign in with GitHub and post": off to GitHub's consent screen, with this review's state and a PKCE challenge."""
    if not posting_enabled():
        return HttpResponseForbidden("Posting isn't set up on this site (no GitHub App credentials).")
    pending = _pending(request, review_id)
    if pending is None:
        return _refused(request, 0, "This review has expired, or was started in another browser. Your comments and "
                        "edits are still in the browser you made them in: submit them again from the preview.")
    # Only this page's own form says whether to commit, and what is committed is what start() worked out
    pending["committing"] = request.POST.get("how") == "commit"
    if pending["committing"]:
        if not commits_enabled() or not pending["commit"].get("edits"):
            return _refused(request, pending["pr"], "These edits can't be committed from here. Submit them again from the preview.")
        # (a browser sends the ends of a text box's lines as CRLF. An emptied box shows the first line, which is used then)
        message = request.POST.get("message", "").replace("\r\n", "\n").strip()
        pending["message"] = message or pending["commit"]["message"].split("\n", 1)[0]
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    pending.update(state=state, verifier=verifier)
    cache.set(_pending_key(review_id), pending, REVIEW_TTL)
    cache.set(f"arena-review-state:{state}", review_id, REVIEW_TTL)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = urlencode({
        "client_id": os.environ["GITHUB_APP_CLIENT_ID"],
        "redirect_uri": f"{main_site_url(request)}/review/github/callback/",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "allow_signup": "false",
        # (a page of GitHub's own before every commit, also if an earlier authorization couldn't be taken back: see _revoke)
        **({"prompt": "select_account"} if pending["committing"] else {}),
    })
    return redirect(f"{web_url()}/login/oauth/authorize?{query}")


def _post_review(token: str, pending: dict, until: float | None = None) -> dict:
    """Post the review with the reviewer's token, by `until` (on time.monotonic's clock). Returns {"url", "posted",
    "errors"}, and
      "there"       those of its comments that are known to be on the pull request now ("summary" for the overall one)
      "already"     how many of its comments the pull request had already, and so were not posted again
      "summary"     the overall comment was posted
      "unsure"      GitHub gave no answer or a server error, and not all of the review is on the pull request
      "unfinished"  the reviewer has a review on GitHub that they haven't submitted (see _has_one_unfinished)
    """
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
               "X-GitHub-Api-Version": "2022-11-28"}
    base = f"{api_url()}/repos/{repo()}/pulls/{pending['pr']}"
    line_comments = [c["comment"] for c in pending["comments"] if c["mode"] == "line"]
    file_comments = [c["comment"] for c in pending["comments"] if c["mode"] == "file"]
    head_sha, summary = pending["head_sha"], pending["summary"] or ""
    started, give_up = time.time(), until or time.monotonic() + POSTING_FOR
    patience = lambda: max(2, min(GITHUB_GIVES, give_up - 2 - time.monotonic()))  # (two more: to look what came of it)
    result = {"url": None, "posted": 0, "errors": [], "unfinished": False, "already": 0, "unsure": False, "summary": False,
              "there": []}
    if give_up - time.monotonic() < 8:  # (after a slow commit: a review begun now might not be reported in time)
        result["errors"].append("GitHub took so long that there was no time left to post anything.")
        return result
    read_by = min(time.monotonic() + LOOK_FOR, give_up - 6)

    # What the pull request already has of this review is not posted again: a second submit (after an error that
    # wasn't one, or a click too many) adds nothing
    try:
        there = _on_the_pr(headers, base, head_sha, started - LOOKED_BACK, read_by)
    except (requests.RequestException, ValueError, TypeError, AttributeError) as e:
        logger.warning("review of PR #%s: its comments couldn't be read first (%s)", pending["pr"], type(e).__name__)
        there = {}
    new_lines = [c for c in line_comments if _sent_key(c) not in there]
    new_files = [c for c in file_comments if _sent_key(c) not in there]
    result["there"] = [c for c in line_comments + file_comments if _sent_key(c) in there]
    result["already"] = len(result["there"])
    if (earlier := next((there[key] for c in line_comments + file_comments if there.get(key := _sent_key(c))), None)):
        result["url"] = f"{web_url()}/{repo()}/pull/{pending['pr']}#pullrequestreview-{earlier}"

    if summary and result["already"]:  # was it posted with them?
        resp = _answer(lambda: requests.get(f"{base}/reviews", headers=headers, params={"per_page": 100},
                                            timeout=max(2, read_by - time.monotonic())))
        if resp is not None and resp.ok and any(
                r["commit_id"] == head_sha and (r["body"] or "").replace("\r\n", "\n").strip() == summary for r in resp.json()):
            summary = ""
            result["there"].append("summary")
    if new_lines or summary:
        resp = _answer(lambda: requests.post(f"{base}/reviews", headers=headers, timeout=patience(), json={
            "commit_id": head_sha, "event": "COMMENT", "body": summary, "comments": new_lines,
        }))
        if resp is not None and resp.ok:
            result["url"] = resp.json().get("html_url")
            result["posted"] += len(new_lines)
            result["there"] += new_lines
            result["summary"] = bool(summary)
        elif resp is None or resp.status_code >= 500:
            _see_what_was_posted(result, resp, "the review", headers, base, head_sha, new_lines, started, give_up)
        else:
            result["unfinished"] = _has_one_unfinished(resp)
            result["errors"].append(f"The review was refused by GitHub ({resp.status_code}): {_github_message(resp)}")
        if not result["errors"]:
            result["there"].append("summary")
    for n, comment in enumerate(new_files):
        if result["unfinished"]:
            break  # GitHub refuses each of these for the same reason
        if time.monotonic() > give_up:
            left = len(new_files) - n
            result["errors"].append(f"There was no time left to post {left} comment{'s' if left != 1 else ''} on whole files.")
            break
        resp = _answer(lambda: requests.post(f"{base}/comments", headers=headers, timeout=patience(),
                                             json={"commit_id": head_sha, **comment}))
        if resp is not None and resp.ok:
            result["posted"] += 1
            result["there"].append(comment)
            result["url"] = result["url"] or resp.json().get("html_url")
        elif resp is None or resp.status_code >= 500:
            _see_what_was_posted(result, resp, f"a comment on {comment['path']}", headers, base, head_sha, [comment],
                                 started, min(give_up, time.monotonic() + 2 * CHECKED_EVERY))
        else:
            result["unfinished"] = _has_one_unfinished(resp)
            result["errors"].append(f"A comment on {comment['path']} was refused ({resp.status_code}): "
                                    f"{_github_message(resp)}")
    return result


POSTING_FOR = 22  # seconds a commit and a review may take, with the sign-in and the checks: Heroku gives the request 30
GITHUB_GIVES = 15  # seconds to wait for GitHub's answer to one write (it ends its own work on a request after 10)
CHECKED_EVERY = 2.5  # seconds between two looks at the pull request for what GitHub didn't confirm
LOOKED_BACK = 30 * 24 * 3600  # seconds back within which the same comment on the same lines is this review, posted before
LOOK_PAGES = 5  # pages of a hundred comments read for that, newest first
LOOK_FOR = 5  # seconds given to reading them before a review is posted


def _answer(send):
    """GitHub's answer to a request that writes, or None if none came (it timed out, or the connection broke). Then,
    as when the answer is a server error, what GitHub did with the request is not known."""
    try:
        return send()
    except requests.RequestException as e:
        logger.warning("posting a review: no answer from GitHub (%s)", type(e).__name__)
        return None


def _sent_key(comment: dict) -> tuple:
    """A comment as the site sends it, to find among those the pull request has (see _on_the_pr)."""
    whole_file = comment.get("subject_type") == "file"
    return _comment_key(comment["path"], None if whole_file else comment.get("start_line"),
                        None if whole_file else comment.get("line"), comment.get("body"))


def _comment_key(path, first, last, body) -> tuple:
    return (path, first, last, (body or "").replace("\r\n", "\n").strip())


def _on_the_pr(headers: dict, base: str, head_sha: str, since: float, until: float) -> dict:
    """The review comments that are on this commit of the pull request, made since that time: {key: the id of its
    review}, where the key is the comment's file, lines and text (GitHub keeps a comment's text as it was sent). Reads
    the newest first, and stops at `until` (on time.monotonic's clock) with what it has."""
    found = {}
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since))
    for page in range(1, LOOK_PAGES + 1):
        if page > 1 and time.monotonic() > until:
            break
        resp = requests.get(f"{base}/comments", headers=headers, timeout=max(2, min(10, until - time.monotonic())), params={
            "per_page": 100, "page": page, "sort": "created", "direction": "desc", "since": stamp})
        resp.raise_for_status()
        rows = resp.json()
        for c in rows:
            if c.get("subject_type") == "file":  # (stays on the commit it was made on; its text says its lines)
                lines = [(None, None)]
            else:  # where it was made, and where a push has moved it
                lines = [(c.get(f"{was}start_line"), c.get(f"{was}line")) for was in ("original_", "")
                         if c.get(f"{was}commit_id") == head_sha and c.get(f"{was}line")]
            for first, last in lines:
                found.setdefault(_comment_key(c.get("path"), first, last, c.get("body")), c.get("pull_request_review_id"))
        if len(rows) < 100:
            break
    return found


def _see_what_was_posted(result: dict, resp, what: str, headers: dict, base: str, head_sha: str, comments: list,
                         started: float, give_up: float) -> None:
    """After a server error from GitHub, or no answer: look at the pull request for what was sent, and say what is
    there.

    GitHub ends a request it has worked on for ten seconds with 502 "Server Error", and that is not a refusal: a
    review of many comments on a long diff takes it longer, and is posted all the same. Taken at its word, a review
    that was posted is reported as not posted, and the reviewer posts it again.
    """
    said = f"a server error ({resp.status_code})" if resp is not None else "no answer"
    wanted = [_sent_key(c) for c in comments]
    found = {}
    while wanted:
        try:
            there = _on_the_pr(headers, base, head_sha, started - 120, max(give_up, time.monotonic() + 2))
        except (requests.RequestException, ValueError, TypeError, AttributeError) as e:
            logger.warning("posting a review: the pull request couldn't be read after %s (%s)", said, type(e).__name__)
            found = None
            break
        found = {key: there[key] for key in wanted if key in there}
        if len(found) == len(set(wanted)) or time.monotonic() + CHECKED_EVERY > give_up:
            break
        time.sleep(CHECKED_EVERY)
    if found and len(found) == len(set(wanted)):
        review_id = next((i for i in found.values() if i), None)
        state, url = _review_state(headers, base, review_id, give_up)
        if state == "PENDING":  # written, and not published: only the reviewer can finish it, on GitHub
            logger.warning("posting a review: GitHub gave %s, and left the review unpublished", said)
            result["unfinished"] = True
            result["errors"].append(f"GitHub gave {said} while posting {what}, and left it unfinished on the pull request.")
            return
        logger.warning("posting a review: GitHub gave %s, and posted it", said)
        result["posted"] += len(comments)
        result["there"] += comments
        result["url"] = result["url"] or url
        return
    result["unsure"] = True
    logger.warning("posting a review: GitHub gave %s, and %s of %s comments are on the pull request", said,
                   "?" if found is None else sum(1 for key in wanted if key in found), len(wanted))
    if found is None or not wanted:
        result["errors"].append(f"GitHub gave {said} while posting {what}, and it couldn't be seen whether it was posted.")
    else:
        n = sum(1 for key in wanted if key in found)
        result["posted"] += n
        result["there"] += [c for c, key in zip(comments, wanted) if key in found]
        waited = max(1, round(time.time() - started))
        result["errors"].append(f"GitHub gave {said} while posting {what}: {waited} seconds on, {n} of its "
                                f"{len(wanted)} comment{'s are' if len(wanted) != 1 else ' is'} on the pull request.")


def _review_state(headers: dict, base: str, review_id, give_up: float) -> tuple[str | None, str | None]:
    """(state, address) of a review on the pull request, or (None, None) if it can't be read."""
    if not review_id:
        return None, None
    try:
        resp = requests.get(f"{base}/reviews/{review_id}", headers=headers, timeout=max(2, min(4, give_up + 2 - time.monotonic())))
        resp.raise_for_status()
        data = resp.json()
        return data.get("state"), data.get("html_url")
    except (requests.RequestException, ValueError, AttributeError):
        return None, None


def _has_one_unfinished(resp) -> bool:
    """Whether GitHub refused because the reviewer has a review on the pull request that they started on GitHub
    ("Start a review") and haven't submitted. It keeps one for each person, and takes nothing else from them on
    that pull request until it is submitted or discarded: "User can only have one pending review per pull request".
    Only they can do either, on GitHub, so the result page sends them there."""
    return resp.status_code == 422 and "pending review" in _github_message(resp).lower()


def _commit(token: str, pending: dict, until: float) -> dict:
    """Commit the edits to the PR's branch with the user's token, as one commit on its current head, by `until` (on
    time.monotonic's clock). Returns {"sha", "url", "errors", "unsure"}. Without a sha nothing was committed; unless it
    is "unsure": then GitHub didn't say."""
    plan, api = pending["commit"], f"{api_url()}/repos/{repo()}"
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
               "X-GitHub-Api-Version": "2022-11-28"}

    def refused(*errors: str, unsure: bool = False) -> dict:
        return {"sha": None, "url": None, "errors": list(errors), "unsure": unsure}

    def patience() -> float:
        """Seconds to wait for GitHub's next answer. The last five of the time there is are for looking at the branch."""
        if (left := until - 5 - time.monotonic()) < 1:
            raise requests.Timeout("no time left")
        return min(left, 10)

    def get(path: str, accept: str = "application/vnd.github+json", wait: float | None = None):
        resp = requests.get(api + path, headers={**headers, "Accept": accept}, timeout=wait or patience())
        resp.raise_for_status()
        return resp

    def post(path: str, body: dict) -> str:
        resp = requests.post(api + path, headers=headers, timeout=patience(), json=body)
        resp.raise_for_status()
        return resp.json()["sha"]

    def look(sha: str, parent: str, unknown: bool) -> str:
        """Where the branch is, when GitHub's answer to the last step was a no, or ("unknown") an error or none at all:
        "there" (this commit is on it), "moved" (this one isn't, somebody else's is), "still" where it was, or "" if
        that can't be read."""
        seen = ""
        while True:
            try:
                at = get(f"/git/ref/{ref}", wait=2).json()["object"]["sha"]
                # (somebody can have pushed on top of it by now)
                if at == sha or unknown and at != parent and \
                        get(f"/compare/{sha}...{at}?per_page=1", wait=2).json()["status"] == "ahead":
                    return "there"
                if at != parent:
                    return "moved"
                seen = "still"
            except (requests.RequestException, KeyError, TypeError, ValueError) as e:
                logger.warning("committing: the branch couldn't be read (%s)", type(e).__name__)
            if not unknown or time.monotonic() + CHECKED_EVERY > until - 2:
                return seen
            time.sleep(CHECKED_EVERY)

    try:
        if (get("").json().get("permissions") or {}).get("push") is False:
            return refused("You don't have permission to push to this pull request's branch.")
        pull = get(f"/pulls/{pending['pr']}").json()
        if (why_not := _cant_commit(pull)):
            return refused(why_not)
        if pull["head"]["ref"] != plan["branch"]:
            return refused("This pull request has another branch now.")
        # The branch's name is the PR author's choice, and git allows "#" and "%" in one: unquoted, "main#x" in a URL
        # would name the branch "main"
        ref = f"heads/{quote(plan['branch'], safe='/')}"
        for again in (True, False):
            parent = get(f"/git/ref/{ref}").json()["object"]["sha"]
            files, problems = [], []
            for path in sorted({e["path"] for e in plan["edits"]}):
                old = get(f"/contents/{path}?ref={parent}", accept="application/vnd.github.raw").content.decode("utf-8")
                new, why = apply_edits(old, [e for e in plan["edits"] if e["path"] == path])
                problems += why
                files.append({"path": path, "mode": "100644", "type": "blob", "content": new})
            if problems:
                return refused("The branch has changed since you opened the page, and this doesn't fit any more:",
                               *(p.rsplit("/", 1)[-1] for p in problems))
            tree = post("/git/trees", {"base_tree": get(f"/git/commits/{parent}").json()["tree"]["sha"], "tree": files})
            sha = post("/git/commits", {"message": pending["message"], "tree": tree, "parents": [parent]})
            # Only this makes it part of the branch. Not forced: if someone pushed in the meantime, it fails rather than
            # dropping their commit
            wait = patience()
            resp = _answer(lambda: requests.patch(f"{api}/git/refs/{ref}", headers=headers, timeout=wait,
                                                  json={"sha": sha, "force": False}))
            unknown = resp is None or resp.status_code >= 500
            seen = "there" if not unknown and resp.ok else look(sha, parent, unknown)
            if seen == "there":
                return {"sha": sha, "url": f"{web_url()}/{repo()}/pull/{pending['pr']}/commits/{sha}", "errors": [], "unsure": False}
            if seen == "moved":
                if again:
                    continue
                return refused("Others are pushing to this branch right now. Wait until they're done, then submit again.")
            if unknown:
                said = "no answer" if resp is None else f"a server error ({resp.status_code})"
                logger.warning("committing to PR #%s: GitHub gave %s to the last step", pending["pr"], said)
                return refused(f"GitHub gave {said} to the last step of the commit, and after that " + (
                    "the commit wasn't on the branch yet." if seen else "the branch couldn't be read."), unsure=True)
            return refused(f"GitHub didn't take the commit ({resp.status_code}): {_github_message(resp)}")
    except requests.HTTPError as e:
        return refused(f"GitHub didn't take the commit ({e.response.status_code}): {_github_message(e.response)}")
    except (requests.RequestException, KeyError, TypeError, ValueError) as e:
        logger.warning("committing to PR #%s: %s", pending["pr"], type(e).__name__)
        return refused("GitHub didn't answer. Try again in a minute.")


def _github_message(resp) -> str:
    try:
        data = resp.json()
        return "; ".join([data.get("message", "")] + [str(e) for e in data.get("errors", [])])[:500]
    except ValueError:
        return resp.text[:200]


def _forget_comments(pr: int) -> None:
    """Drop this process's cached copy of the PR's comments, so the preview shows the new ones straight away."""
    with _api_lock:
        for key in [k for k in _api_cache if f"/pulls/{pr}/comments" in k]:
            del _api_cache[key]


def _revoke(token: str, until: float) -> None:
    """Take back what the reviewer gave for this one review: their authorization of the App, which revokes this
    token and any other the App holds for them. GitHub then asks them again for the next review, so a review can
    never be posted in their name by a page that sends their browser here without their seeing GitHub's own
    screen. If the authorization can't be removed, the token alone is revoked. `until`: when the review had to be
    posted by, on time.monotonic's clock. These two tries end within eight seconds of that."""
    client_id = os.environ["GITHUB_APP_CLIENT_ID"]
    for what in ("grant", "token"):
        try:
            resp = requests.delete(
                f"{api_url()}/applications/{client_id}/{what}",
                auth=(client_id, os.environ["GITHUB_APP_CLIENT_SECRET"]),
                headers={"Accept": "application/vnd.github+json"}, json={"access_token": token},
                timeout=max(1, min(10, (until + 6 - time.monotonic()) / 2)),
            )
            if resp.status_code == 204:
                return
            logger.warning("revoking a review %s: GitHub answered %s", what, resp.status_code)
        except requests.RequestException as e:
            logger.warning("revoking a review %s failed: %s", what, type(e).__name__)
    logger.warning("a review token could not be revoked (it expires by itself in 8 hours)")


@require_GET
@never_cache
def github_callback(request):
    """GitHub's redirect after consent: exchange the code, commit the edits if that was chosen, post the review, revoke
    the token, say how it went."""
    until = time.monotonic() + POSTING_FOR
    state = request.GET.get("state", "")
    review_id = cache.get(f"arena-review-state:{state}") if state else None
    pending = _pending(request, review_id) if review_id else None
    if pending is None or not secrets.compare_digest(pending.get("state", ""), state):
        return render(request, "previews/review_result.html",
                      {"check": True, "error": "This sign-in was used already, or has expired. If your review isn't on the "
                       "pull request, submit it again from the preview."},
                      status=400)
    # One use only, whatever happens next
    cache.delete(f"arena-review-state:{state}")
    cache.delete(_pending_key(review_id))
    pr_url = f"{web_url()}/{repo()}/pull/{pending['pr']}"
    committing = pending.get("committing")
    nothing = "nothing was committed or posted" if committing else "nothing was posted"
    if request.GET.get("error") or not request.GET.get("code"):
        return render(request, "previews/review_result.html",
                      {"error": f"GitHub sign-in was cancelled, so {nothing}.", "pr": pending["pr"], "pr_url": pr_url,
                       "back_url": pending.get("back", ""), "report": pending.get("report", "")})
    try:
        resp = requests.post(f"{web_url()}/login/oauth/access_token", headers={"Accept": "application/json"}, timeout=10,
                             data={
                                 "client_id": os.environ["GITHUB_APP_CLIENT_ID"],
                                 "client_secret": os.environ["GITHUB_APP_CLIENT_SECRET"],
                                 "code": request.GET["code"],
                                 "redirect_uri": f"{main_site_url(request)}/review/github/callback/",
                                 "code_verifier": pending["verifier"],
                             })
        token = resp.json().get("access_token") if resp.ok else None
    except (requests.RequestException, ValueError):
        token = None
    if not token:
        return render(request, "previews/review_result.html",
                      {"error": f"GitHub didn't accept the sign-in, so {nothing}.", "pr": pending["pr"], "pr_url": pr_url,
                       "back_url": pending.get("back", ""), "report": pending.get("report", "")})
    commit, result = None, {"url": None, "posted": 0, "errors": [], "there": []}
    try:
        if committing:
            commit = _commit(token, pending, until)
            # The edits are in the commit: only the comments are left to post. Nothing is, if it was refused
            pending["comments"] = [c for c in pending["comments"] if not c["is_edit"]]
        if not commit or commit["sha"] and (pending["comments"] or pending["summary"]):
            result = _post_review(token, pending, until)
    except requests.RequestException:
        result["errors"] = ["Couldn't reach GitHub to post the review."]
    finally:
        _revoke(token, until)
        del token
    _forget_comments(pending["pr"])
    back, errors, not_posted = pending.get("back", ""), result["errors"], []
    # The preview drops what was posted, or committed, from its draft when it sees this
    if commit and commit["sha"]:
        comments = pending["comments"]
        if pending["summary"]:
            comments.append({"comment": "summary", "id": "summary", "named": "your overall comment"})
        posted = [c for c in comments if not errors or c["comment"] in result["there"]]
        not_posted = [c["named"] for c in comments if c not in posted]
        ids = [i["id"] for i in pending["commit"]["edits"] + posted if i["id"]]
        back = back and back.split("#", 1)[0] + "#rv-committed=" + ".".join(ids) + "-" + commit["sha"][:7]
    elif back and not commit and not errors:
        back = back.split("#", 1)[0] + "#rv-posted=" + ".".join(pending.get("ids", []))
    if commit:
        errors = commit["errors"] + errors
    return _show_result(pending, {
        "pr": pending["pr"], "pr_url": pr_url, "review_url": result["url"], "posted": result["posted"],
        "errors": errors, "total": len(pending["comments"]), "done": True,
        "unfinished": result.get("unfinished", False), "already": result.get("already", 0),
        "unsure": result.get("unsure", False), "summary": result.get("summary", False),
        "commit": commit, "n_edits": len(pending["commit"]["edits"]) if commit else 0, "not_posted": not_posted,
        "back_url": back, "report": pending.get("report", "") if errors else "",
    })


def _show_result(pending: dict, context: dict):
    """Send the browser on to a page that says how it went. GitHub's redirect has its one-time code in the address;
    this page's doesn't, and reloading it shows the same thing rather than "this sign-in doesn't match"."""
    cache.set(f"arena-review-result:{pending['id']}", {"nonce": pending["nonce"], "context": context}, REVIEW_TTL)
    return redirect(f"/review/done/{pending['id']}/")


@require_GET
@never_cache
def result(request, result_id: str):
    """How a review or a commit went, for the browser that made it."""
    stored = cache.get(f"arena-review-result:{result_id}")
    if not stored or not secrets.compare_digest(stored["nonce"], request.COOKIES.get(_cookie_name(request, result_id), "")):
        return render(request, "previews/review_result.html",
                      {"check": True, "error": "This page has expired. Your review is on the pull request if it was posted."},
                      status=404)
    page = "review_commit_result.html" if stored["context"].get("commit") else "review_result.html"
    return render(request, f"previews/{page}", stored["context"])
