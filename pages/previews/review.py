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
content repo only), and the review is posted as them. The token is used for one request and revoked straight
after; nothing stores it. The page that collects the comments is the preview, which renders a PR author's HTML, so
everything that touches GitHub sign-in happens on the main site instead (PREVIEW_SITE_URL / MAIN_SITE_URL), behind
a confirmation page that shows exactly what will be posted.

Environment:
  GITHUB_APP_CLIENT_ID, GITHUB_APP_CLIENT_SECRET   the GitHub App's OAuth credentials (posting is off without them)
  MAIN_SITE_URL, PREVIEW_SITE_URL                  the two origins (unset: one origin serves both, for development)
  REVIEW_COMMITS                                   "1" adds "Commit" (push a reviewer's edits to the PR's branch);
                                                   off by default, which needs only "Pull requests" on the App
  GH_TOKEN                                         (already used) reads the PR's diff and comments
  GITHUB_API_URL, GITHUB_WEB_URL                   only to point at a stand-in GitHub, in development and tests
"""

import base64
import difflib
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from urllib.parse import urlencode

import requests
from django.core.cache import cache
from django.http import Http404, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import preview as previews

logger = logging.getLogger(__name__)

MASTER_PATH_RE = re.compile(r"^infrastructure/chapters/([A-Za-z0-9_.-]+/)*master_[A-Za-z0-9_.-]+\.py$")
# The edges of a master cell that aren't its content: a markdown cell's r''' ... ''' and blank lines.
_WRAPPER_LINES = {"r'''", "'''", 'r"""', '"""'}
# Hidden in the bodies of the comments this posts, so the preview can place a file-level one (which GitHub doesn't
# tie to a line) next to its lines.
LINES_TAG_RE = re.compile(r"<!-- arena-preview: L(\d+)-L(\d+) -->")

MAX_ITEMS = 50
MAX_TEXT = 20_000
REVIEW_TTL = 15 * 60  # seconds from "Submit" to "Post"
_API_CACHE_SECONDS = 15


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
    the PR's author applies on GitHub, and the GitHub App needs no "Contents" permission."""
    return os.environ.get("REVIEW_COMMITS", "") == "1"


def _read_headers() -> dict:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token := os.environ.get("GH_TOKEN"):
        headers["Authorization"] = f"token {token}"
    return headers


_api_cache: dict[str, tuple[float, object]] = {}
_api_lock = threading.Lock()


def _github_get(path: str, accept: str | None = None, paginate: bool = False):
    """GET from the GitHub API with the site's own read token, cached for a few seconds."""
    key = f"{accept}:{path}"
    with _api_lock:
        hit = _api_cache.get(key)
    if hit and time.time() - hit[0] < _API_CACHE_SECONDS:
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
    with _api_lock:
        _api_cache[key] = (time.time(), result)
        if len(_api_cache) > 500:
            _api_cache.pop(next(iter(_api_cache)))
    return result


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
            matcher = difflib.SequenceMatcher(None, merged, head, autojunk=False)
            for tag, i1, i2, j1, _ in matcher.get_opcodes():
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


def quote_lines(lines: list[str], quote: str) -> tuple[int, int] | None:
    """The (0-indexed, inclusive) source lines a quote of the rendered page came from, if it can be found."""
    quoted = [_normalise(l) for l in quote.splitlines() if _normalise(l)]
    if not quoted:
        return None
    first, last = quoted[0][:40], quoted[-1][-40:]
    norm = [_normalise(l) for l in lines]
    for i, line in enumerate(norm):
        if first and first in line:
            for j in range(i, len(norm)):
                if last in norm[j]:
                    return i, j
            return i, i
    return None


# ------------------------------------------------------------------------------------------------ the PR's sources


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
        if self._files is None:
            files = _github_get(f"/repos/{repo()}/pulls/{self.pr}/files?per_page=100", paginate=True)
            self._files = {f["filename"]: f for f in files}
        return self._files

    def sources(self, path: str) -> tuple[list[str], list[str], _LineMap]:
        """(merged lines, head lines, map between them) for one of the preview's master files."""
        self.check_path(path)
        if path not in self._maps:
            merged = self._fetch_preview_text(path).splitlines()
            if re.fullmatch(r"[0-9a-f]{40}", self.head_sha):
                head = _github_get(
                    f"/repos/{repo()}/contents/{path}?ref={self.head_sha}", accept="application/vnd.github.raw"
                ).splitlines()
            else:
                head = merged
            self._maps[path] = (merged, head, _LineMap(merged, head))
        return self._maps[path]

    def locate(self, path: str, start: int, end: int) -> dict:
        """Where a cell (merged lines from its marker) is in the PR's head, and how a comment on it can be posted."""
        merged, head, line_map = self.sources(path)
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
            patch = self.files().get(path, {}).get("patch")
            hunks = [(max(a, head_range[0]), min(b, head_range[1])) for a, b in diff_hunks(patch)
                     if a <= head_range[1] and b >= head_range[0]]
            result["hunks"] = hunks  # the parts of this cell a line comment or suggestion can go on
            result["in_diff"] = bool(hunks)
        return result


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
        if head_line is None and (tag := LINES_TAG_RE.search(c.get("body") or "")):
            head_line = int(tag.group(2))  # a file-level comment this tool posted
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
        parts.append(_quote(item["quote"]))
    if item.get("body"):
        parts.append(item["body"].strip())

    new = item.get("replacement")
    new_lines = new.split("\n") if new is not None else None
    is_suggestion = item["kind"] == "suggestion" and new_lines is not None and new_lines != lines
    if is_suggestion:
        a, b, c, d = changed_span(lines, new_lines)
        span = (a, b - 1)
    elif item.get("quote") and (found := quote_lines(lines, item["quote"])):
        span = found
    elif hunks and where["anchored"]:
        span = (hunks[0][0] - where["head_start"], hunks[0][1] - where["head_start"])
    else:
        span = (0, len(lines) - 1)

    base = where["head_start"] if where["anchored"] else where["merged_start"]
    first, last = base + span[0], base + span[1]
    if where["anchored"] and in_one_hunk(hunks, first, last):
        if is_suggestion:
            parts.append(_fence("\n".join(new_lines[c:d]), "suggestion"))
        comment = {"path": where["path"], "line": last, "side": "RIGHT", "body": "\n\n".join(parts)}
        if first != last:
            comment.update(start_line=first, start_side="RIGHT")
        return {"mode": "line", "comment": comment, "is_suggestion": is_suggestion, "where": where,
                "lines": (first, last), "span": span}

    header = f"**Lines {first}–{last}**" if first != last else f"**Line {first}**"
    if is_suggestion:
        diff = "".join(difflib.unified_diff(
            [l + "\n" for l in lines], [l + "\n" for l in new_lines], n=2, lineterm="\n"
        ))
        diff = "\n".join(l for l in diff.splitlines() if not l.startswith(("---", "+++")))
        parts.append("Suggested change (outside this PR's diff, so it can't be a one-click suggestion):\n\n"
                     + _fence(diff, "diff"))
    note = "" if where["anchored"] else " (main has changed these lines since; numbers are from the preview)"
    body = f"{header}{note}\n\n" + "\n\n".join(parts) + f"\n\n<!-- arena-preview: L{first}-L{last} -->"
    return {
        "mode": "file",
        "comment": {"path": where["path"], "subject_type": "file", "body": body},
        "is_suggestion": is_suggestion,
        "where": where,
        "lines": (first, last),
        "span": span,
    }


def display(item: dict, planned: dict) -> dict:
    """How the confirmation page shows one comment: its lines, what it says, and the change it suggests."""
    where = planned["where"]
    lines = planned["lines"]
    diff = []
    if planned["is_suggestion"]:
        old, new = where["lines"], item["replacement"].split("\n")
        a, b, c, d = changed_span(old, new)
        diff = ([(" ", l) for l in old[max(0, a - 1) : a]] + [("-", l) for l in old[a:b]]
                + [("+", l) for l in new[c:d]] + [(" ", l) for l in old[b : b + 1]])
    return {
        "file": where["path"].rsplit("/", 1)[-1],
        "path": where["path"],
        "lines": lines,
        "mode": planned["mode"],
        "is_suggestion": planned["is_suggestion"],
        "quote": item.get("quote", "").strip(),
        "body": item.get("body", "").strip(),
        "diff": diff,
    }


def parse_draft(raw: str) -> dict:
    """The draft the preview page sends, checked field by field (it comes from a page that renders PR content)."""
    draft = json.loads(raw)
    if not isinstance(draft, dict) or not isinstance(draft.get("items"), list):
        raise ValueError("draft must be an object with an items list")
    summary = draft.get("summary", "")
    if not isinstance(summary, str) or len(summary) > MAX_TEXT:
        raise ValueError("bad summary")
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
            clean["id"] = item["id"]  # the preview's own id for it, handed back once it's committed
        for key in ("body", "quote", "replacement"):
            value = item.get(key)
            if value is None:
                continue
            if not isinstance(value, str) or len(value) > MAX_TEXT:
                raise ValueError(f"bad {key}")
            clean[key] = value.replace("\r\n", "\n")
        if not (clean.get("body", "").strip() or clean["kind"] == "suggestion"):
            raise ValueError("a comment needs some text")
        items.append(clean)
    if not items and not summary.strip():
        raise ValueError("nothing to post")
    if len(items) > MAX_ITEMS:
        raise ValueError(f"at most {MAX_ITEMS} comments in one review")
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


def plan_edit(item: dict, where: dict) -> dict:
    """A suggested edit as a text replacement that can be found again in a later version of the file: the lines it
    changes, with up to two unchanged lines either side to tell it apart from other copies of the same text."""
    old = where["lines"]
    new = item["replacement"].split("\n")
    a, b, c, d = changed_span(old, new)
    base = where["head_start"] if where["anchored"] else where["merged_start"]
    return {
        "id": item.get("id"),
        "path": where["path"],
        "old": old[a:b],
        "new": new[c:d],
        "before": old[max(0, a - 2) : a],
        "after": old[b : b + 2],
        "hint": base + a,  # where it was, to say so if it can't be found
    }


def _find(lines: list[str], block: list[str]) -> list[int]:
    n = len(block)
    return [i for i in range(len(lines) - n + 1) if lines[i : i + n] == block] if n else []


def apply_edits(text: str, edits: list[dict]) -> tuple[str, list[str]]:
    """Apply planned edits to a file's text by finding each one's lines (with their context) in it. Returns the new
    text and a reason for each edit that couldn't be placed: then nothing should be committed."""
    lines = text.split("\n")
    spans, problems = [], []
    for edit in edits:
        hits = [i + len(edit["before"]) for i in _find(lines, edit["before"] + edit["old"] + edit["after"])]
        if len(hits) != 1:
            hits = _find(lines, edit["old"])
        if len(hits) == 1:
            spans.append((hits[0], hits[0] + len(edit["old"]), edit))
        elif not hits:
            problems.append(f"{edit['path']} line {edit['hint']}: the text you edited has changed since")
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
    for line in difflib.unified_diff(old.split("\n"), new.split("\n"), lineterm="", n=2):
        if line.startswith(("---", "+++")):
            continue
        rows.append(("@", line) if line.startswith("@@") else (line[:1] or " ", line[1:]))
    return rows


# --------------------------------------------------------------------------------------------- the preview's API


def _site():
    from .. import views  # pages/views.py imports this module, so it is imported late here

    return views


def _context_for(pr: int) -> ReviewContext:
    preview = previews.get_preview(pr)
    return ReviewContext(preview, lambda path: _site()._fetch_text(previews.raw_url(pr, path)))


def page_config(preview: dict, request) -> dict:
    """What a preview page tells review.js (as JSON in the page): where to send a review, and what is switched on."""
    main = main_site_url(request) if request else ""
    return {
        "pr": preview["pr"],
        "enabled": bool(preview["masters"]),
        "startUrl": f"{main}/review/pr-{preview['pr']}/start/" if request else "",
        "commitUrl": f"{main}/review/pr-{preview['pr']}/commit/" if request and commits_enabled() else "",
        "prUrl": preview["pr_url"],
    }


@require_GET
def source_api(request, pr: int):
    """GET .../api/review/source/?path=&start=&end= : a cell's lines in the PR's head, and whether it's in the diff."""
    context = _context_for(pr)
    try:
        start, end = int(request.GET.get("start", "")), int(request.GET.get("end", ""))
    except ValueError:
        return HttpResponseBadRequest("start and end must be line numbers")
    try:
        where = context.locate(request.GET.get("path", ""), start, end)
    except requests.RequestException as e:
        logger.warning("review source for PR #%s: %s", pr, e)
        return JsonResponse({"error": "Couldn't read the pull request from GitHub"}, status=502)
    return JsonResponse(where)


@require_GET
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


@csrf_exempt  # the preview origin holds no cookies or sign-in; this only renders the text it is sent
@require_POST
def render_api(request, pr: int):
    """POST .../api/review/render/ {"text"} : markdown rendered as the site renders a page, to show an edit in place."""
    try:
        text = _json_body(request).get("text")
    except ValueError:
        return HttpResponseBadRequest("expected a JSON object")
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        return HttpResponseBadRequest("text must be a string of at most 20000 characters")
    return JsonResponse({"html": _site()._render_markdown(text)})


def _json_body(request) -> dict:
    data = json.loads(request.body or b"{}")
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


@require_GET
def comments_api(request, pr: int):
    """GET .../api/review/comments/ : the PR's review comments, placed on the preview's master-file lines."""
    context = _context_for(pr)
    try:
        return JsonResponse(existing_comments(context))
    except requests.RequestException as e:
        logger.warning("review comments for PR #%s: %s", pr, e)
        return JsonResponse({"threads": [], "outdated": 0, "error": "Couldn't read the comments from GitHub"})


# --------------------------------------------------------------------------- the main site: confirm, sign in, post


def _cookie_name(request) -> str:
    # __Host- cookies must be Secure; plain http (development) gets the bare name
    return "__Host-arena-review" if request.is_secure() else "arena-review"


def _pending_key(review_id: str) -> str:
    return f"arena-review:{review_id}"


@csrf_exempt  # the preview is another origin, by design; nothing happens here until "Post" on the page it returns
@require_POST
@never_cache
def start(request, pr: int):
    """The preview's "Submit review": resolve the draft against the PR, and show what would be posted."""
    try:
        draft = parse_draft(request.POST.get("draft", ""))
    except (ValueError, json.JSONDecodeError) as e:
        return render(request, "previews/review_result.html", {"error": f"That review couldn't be read: {e}", "pr": pr}, status=400)
    context = _context_for(pr)
    try:
        planned = [build_comment(item, context.locate(item["path"], item["start"], item["end"])) for item in draft["items"]]
    except Http404:
        return render(request, "previews/review_result.html",
                      {"error": "A comment is on a file this preview doesn't have.", "pr": pr}, status=400)
    except requests.RequestException as e:
        logger.warning("review start for PR #%s: %s", pr, e)
        return render(request, "previews/review_result.html",
                      {"error": "Couldn't read the pull request from GitHub. Try again in a minute.", "pr": pr},
                      status=502)
    broken = [
        f"{p['where']['path'].rsplit('/', 1)[-1]} line {p['where']['head_start'] or p['where']['merged_start']}: {why}"
        for item, p in zip(draft["items"], planned)
        if item["kind"] == "suggestion" and item.get("replacement") is not None
        and (why := structure_problem(p["where"]["lines"], item["replacement"].split("\n")))
    ]
    if broken:
        return render(request, "previews/review_result.html", {
            "error": "Some edits would break the page, so nothing was posted. Open each one in the preview and redo "
                     "it (Edit), or delete it: " + "; ".join(broken), "pr": pr}, status=400)
    review_id = secrets.token_urlsafe(16)
    nonce = secrets.token_urlsafe(24)
    cache.set(_pending_key(review_id), {
        "pr": pr, "head_sha": context.head_sha, "summary": draft["summary"],
        "comments": [{"mode": p["mode"], "comment": p["comment"]} for p in planned], "nonce": nonce,
    }, REVIEW_TTL)
    response = render(request, "previews/review_confirm.html", {
        "pr": pr,
        "pr_url": f"{web_url()}/{repo()}/pull/{pr}",
        "head_sha": context.head_sha,
        "review_id": review_id,
        "summary": draft["summary"],
        "planned": [display(item, p) for item, p in zip(draft["items"], planned)],
        "n_suggestions": sum(p["is_suggestion"] and p["mode"] == "line" for p in planned),
        "posting_enabled": posting_enabled(),
        "back_url": _safe_back_url(request, request.POST.get("back", "")),
    })
    response.set_cookie(_cookie_name(request), nonce, max_age=REVIEW_TTL, secure=request.is_secure(), httponly=True,
                        samesite="Lax", path="/")
    return response


@csrf_exempt  # as start(): nothing is written until "Commit" on the page this returns
@require_POST
@never_cache
def commit_start(request, pr: int):
    """The preview's "Commit": apply the suggested edits to the PR's files, and show the diff that would be committed."""
    if not commits_enabled():
        return render(request, "previews/review_result.html", {
            "error": "Committing from the preview is off on this site. Go back and submit your edits as a review: "
                     "they become suggestions the PR's author can commit on GitHub.", "pr": pr}, status=403)
    try:
        draft = parse_draft(request.POST.get("draft", ""))
    except (ValueError, json.JSONDecodeError) as e:
        return render(request, "previews/review_result.html", {"error": f"Those edits couldn't be read: {e}", "pr": pr}, status=400)
    items = [i for i in draft["items"] if i["kind"] == "suggestion" and i.get("replacement") is not None]
    if not items:
        return render(request, "previews/review_result.html", {"error": "There are no edits to commit.", "pr": pr}, status=400)
    context = _context_for(pr)
    try:
        head = _github_get(f"/repos/{repo()}/pulls/{pr}")["head"]
        located = [(i, context.locate(i["path"], i["start"], i["end"])) for i in items]
        edits = [plan_edit(i, w) for i, w in located]
        broken = [f"{w['path'].rsplit('/', 1)[-1]} line {w['head_start'] or w['merged_start']}: {why} (redo or delete it)"
                  for i, w in located if (why := structure_problem(w["lines"], i["replacement"].split("\n")))]
        files = []
        for path in sorted({e["path"] for e in edits}):
            old = "\n".join(context.sources(path)[1])
            new, problems = apply_edits(old, [e for e in edits if e["path"] == path])
            files.append({"path": path, "file": path.rsplit("/", 1)[-1], "problems": problems,
                          "diff": file_diff(path, old, new)})
    except Http404:
        return render(request, "previews/review_result.html",
                      {"error": "An edit is on a file this preview doesn't have.", "pr": pr}, status=400)
    except (requests.RequestException, KeyError, TypeError) as e:
        logger.warning("commit start for PR #%s: %s", pr, e)
        return render(request, "previews/review_result.html",
                      {"error": "Couldn't read the pull request from GitHub. Try again in a minute.", "pr": pr},
                      status=502)
    problems = broken + [p for f in files for p in f["problems"]]
    names = sorted({f["file"] for f in files})
    message = f"Edit {', '.join(names)} from the website preview"
    review_id = secrets.token_urlsafe(16)
    nonce = secrets.token_urlsafe(24)
    back = _safe_back_url(request, request.POST.get("back", ""))
    if not problems:
        cache.set(_pending_key(review_id), {
            "kind": "commit", "pr": pr, "edits": edits, "message": message, "nonce": nonce, "back": back,
            "head_repo": (head.get("repo") or {}).get("full_name", ""), "head_ref": head.get("ref", ""),
        }, REVIEW_TTL)
    response = render(request, "previews/review_commit_confirm.html", {
        "pr": pr, "pr_url": f"{web_url()}/{repo()}/pull/{pr}", "review_id": review_id, "files": files,
        "problems": problems, "n_edits": len(edits), "message": message, "head_ref": head.get("ref", ""),
        "posting_enabled": posting_enabled(), "back_url": back,
    })
    response.set_cookie(_cookie_name(request), nonce, max_age=REVIEW_TTL, secure=request.is_secure(), httponly=True,
                        samesite="Lax", path="/")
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
    if not pending or not secrets.compare_digest(pending["nonce"], request.COOKIES.get(_cookie_name(request), "")):
        return None
    return pending


@require_POST
@never_cache
def authorize(request, review_id: str):
    """"Sign in with GitHub and post": off to GitHub's consent screen, with this review's state and a PKCE challenge."""
    if not posting_enabled():
        return HttpResponseForbidden("Posting isn't set up on this site (no GitHub App credentials).")
    pending = _pending(request, review_id)
    if pending is None:
        return render(request, "previews/review_result.html",
                      {"error": "This review has expired, or was started in another browser. Submit it again from the preview."},
                      status=400)
    if pending.get("kind") == "commit":
        message = request.POST.get("message", "").strip()
        if message:
            pending["message"] = message[:2000]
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
    })
    return redirect(f"{web_url()}/login/oauth/authorize?{query}")


def _post_review(token: str, pending: dict) -> dict:
    """Post the review with the reviewer's token. Returns {"url", "posted", "errors"}."""
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
               "X-GitHub-Api-Version": "2022-11-28"}
    base = f"{api_url()}/repos/{repo()}/pulls/{pending['pr']}"
    line_comments = [c["comment"] for c in pending["comments"] if c["mode"] == "line"]
    file_comments = [c["comment"] for c in pending["comments"] if c["mode"] == "file"]
    result = {"url": None, "posted": 0, "errors": []}
    if line_comments or pending["summary"]:
        body = pending["summary"] or ""
        resp = requests.post(f"{base}/reviews", headers=headers, timeout=20, json={
            "commit_id": pending["head_sha"], "event": "COMMENT", "body": body, "comments": line_comments,
        })
        if resp.ok:
            result["url"] = resp.json().get("html_url")
            result["posted"] += len(line_comments)
        else:
            result["errors"].append(f"The review was refused by GitHub ({resp.status_code}): {_github_message(resp)}")
    for comment in file_comments:
        resp = requests.post(f"{base}/comments", headers=headers, timeout=20,
                             json={"commit_id": pending["head_sha"], **comment})
        if resp.ok:
            result["posted"] += 1
            result["url"] = result["url"] or resp.json().get("html_url")
        else:
            result["errors"].append(f"A comment on {comment['path']} was refused ({resp.status_code}): "
                                    f"{_github_message(resp)}")
    return result


def _commit(token: str, pending: dict) -> dict:
    """Commit the edits to the PR's branch with the user's token, as one commit on its current head.
    Returns {"sha", "url", "errors"}; with errors, nothing was committed."""
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
               "X-GitHub-Api-Version": "2022-11-28"}
    head_repo, ref = pending["head_repo"], pending["head_ref"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", head_repo) or not ref or ".." in ref:
        return {"sha": None, "url": None, "errors": ["The pull request's branch couldn't be read."]}
    api = f"{api_url()}/repos/{head_repo}"
    no_access = ("You don't have permission to push to this pull request's branch, so nothing was committed. "
                 "Go back to the preview and submit your edits as a review instead.")

    resp = requests.get(f"{api}/git/ref/heads/{ref}", headers=headers, timeout=15)
    if resp.status_code in (403, 404):
        return {"sha": None, "url": None, "errors": [no_access]}
    resp.raise_for_status()
    parent = resp.json()["object"]["sha"]

    tree, problems = [], []
    for path in sorted({e["path"] for e in pending["edits"]}):
        resp = requests.get(f"{api}/contents/{path}?ref={parent}", timeout=15,
                            headers={**headers, "Accept": "application/vnd.github.raw"})
        resp.raise_for_status()
        old = resp.content.decode("utf-8")
        new, why = apply_edits(old, [e for e in pending["edits"] if e["path"] == path])
        problems += why
        if new != old:
            tree.append({"path": path, "mode": "100644", "type": "blob", "content": new})
    if problems:
        return {"sha": None, "url": None, "errors": ["Nothing was committed: the branch has changed since you opened "
                                                       "the preview, and some edits no longer fit.", *problems]}
    if not tree:
        return {"sha": None, "url": None, "errors": ["Your edits are already in the pull request."]}

    base_tree = requests.get(f"{api}/git/commits/{parent}", headers=headers, timeout=15)
    base_tree.raise_for_status()
    resp = requests.post(f"{api}/git/trees", headers=headers, timeout=20,
                         json={"base_tree": base_tree.json()["tree"]["sha"], "tree": tree})
    if resp.status_code in (403, 404):
        return {"sha": None, "url": None, "errors": [no_access]}
    resp.raise_for_status()
    resp = requests.post(f"{api}/git/commits", headers=headers, timeout=20,
                         json={"message": pending["message"], "tree": resp.json()["sha"], "parents": [parent]})
    resp.raise_for_status()
    sha = resp.json()["sha"]
    # Not forced: if someone pushed in the meantime, this fails rather than dropping their commit
    resp = requests.patch(f"{api}/git/refs/heads/{ref}", headers=headers, timeout=15, json={"sha": sha, "force": False})
    if resp.status_code in (403, 404):
        return {"sha": None, "url": None, "errors": [no_access]}
    if resp.status_code == 422:
        return {"sha": None, "url": None, "errors": ["Someone pushed to the branch while you were committing. "
                                                       "Nothing was committed: try again."]}
    resp.raise_for_status()
    return {"sha": sha, "url": f"{web_url()}/{repo()}/pull/{pending['pr']}/commits/{sha}", "errors": []}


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


def _revoke(token: str) -> None:
    """Revoke the reviewer's token: it was for this one review."""
    try:
        resp = requests.delete(
            f"{api_url()}/applications/{os.environ['GITHUB_APP_CLIENT_ID']}/token",
            auth=(os.environ["GITHUB_APP_CLIENT_ID"], os.environ["GITHUB_APP_CLIENT_SECRET"]),
            headers={"Accept": "application/vnd.github+json"}, json={"access_token": token}, timeout=10,
        )
        if resp.status_code not in (204, 404):
            logger.warning("revoking a review token: GitHub answered %s", resp.status_code)
    except requests.RequestException as e:
        logger.warning("revoking a review token failed (it expires by itself in 8 hours): %s", type(e).__name__)


@require_GET
@never_cache
def github_callback(request):
    """GitHub's redirect after consent: exchange the code, post the review, revoke the token, say how it went."""
    state = request.GET.get("state", "")
    review_id = cache.get(f"arena-review-state:{state}") if state else None
    pending = _pending(request, review_id) if review_id else None
    if pending is None or not secrets.compare_digest(pending.get("state", ""), state):
        return render(request, "previews/review_result.html",
                      {"error": "This sign-in doesn't match a review in progress here. Submit it again from the preview."},
                      status=400)
    # One use only, whatever happens next
    cache.delete(f"arena-review-state:{state}")
    cache.delete(_pending_key(review_id))
    pr_url = f"{web_url()}/{repo()}/pull/{pending['pr']}"
    if request.GET.get("error") or not request.GET.get("code"):
        return render(request, "previews/review_result.html",
                      {"error": "GitHub sign-in was cancelled, so nothing was posted.", "pr": pending["pr"], "pr_url": pr_url})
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
                      {"error": "GitHub didn't accept the sign-in, so nothing was posted.", "pr": pending["pr"], "pr_url": pr_url})
    if pending.get("kind") == "commit":
        try:
            result = _commit(token, pending)
        except (requests.RequestException, KeyError, ValueError):
            result = {"sha": None, "url": None, "errors": ["Couldn't reach GitHub, so nothing was committed."]}
        finally:
            _revoke(token)
            del token
        back = pending.get("back", "")
        ids = [e["id"] for e in pending["edits"] if e.get("id")]
        if back and result["sha"]:
            # The preview drops the committed edits from its draft when it sees this
            back = back.split("#", 1)[0] + "#rv-committed=" + ".".join(ids) + "-" + result["sha"][:7]
        return render(request, "previews/review_result.html", {
            "pr": pending["pr"], "pr_url": pr_url, "commit": result, "n_edits": len(pending["edits"]),
            "errors": result["errors"], "back_url": back, "done": True,
        })
    try:
        result = _post_review(token, pending)
    except requests.RequestException:
        result = {"url": None, "posted": 0, "errors": ["Couldn't reach GitHub to post the review."]}
    finally:
        _revoke(token)
        del token
    _forget_comments(pending["pr"])
    return render(request, "previews/review_result.html", {
        "pr": pending["pr"], "pr_url": pr_url, "review_url": result["url"], "posted": result["posted"],
        "errors": result["errors"], "total": len(pending["comments"]), "done": True,
    })
