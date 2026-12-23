"""
Auditing a pull request on your own machine: the preview's edits are the working tree's.

`tools/audit-preview` (which `git audit-pr <N>` runs, see README.md in this folder) builds the preview of a pull
request's head commit from a checkout of the content repo, and serves it from this site on 127.0.0.1. In that
preview an edit is not kept in the browser: an edit *is* a difference between a master file in the checkout and the
same file at the PR's head.
  - Change a master file in your editor: the page shows the change as a pending edit on the block it is in.
  - Edit a block on the page: the master file in the checkout is changed (an unstaged change, as git sees it).
Comments are kept in the browser, as on the site: a file has nowhere to put one.

How a file's changes become edits. The file at the PR's head and the file in the checkout are compared line by line
(`opcodes`). The preview's source maps say which lines of the head's file each block of a page came from
(`blocks_of`). A change inside one block's lines is that block's edit: what the page shows there is those lines as
they are in the checkout. Blank lines around a block count as its own, so a paragraph added after one, or removed
with the blank line under it, is an edit of that block too. A change to anything else (a cell's header lines, two
blocks rewritten in one go, a new cell) is shown as it is, as a diff of the file's lines, next to the nearest block
(a "raw" edit): the page can take it back but not rewrite it.

What the page can do to the checkout: write the master files the preview is of, and nothing else (`_write`). It is
asked with a token that only this preview's pages are given, by a request addressed to this machine by name
(`_guard`): a page of another site open in the same browser can do neither. A preview does run the pull request's
own HTML, with that token: an audit is of a branch you have checked out, whose files it has already written.

Environment (set by tools/audit-preview; never on the live site, where `audit_for` answers None whatever is set):
  ARENA_AUDIT      a JSON file: {"pr", "worktree", "head", "base", "token"}
  PR_PREVIEW_DIR   the built preview (preview.py reads previews from it)
"""

import bisect
import difflib
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from django.http import Http404, HttpResponse, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.http.request import split_domain_port
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import preview as previews
from . import review

logger = logging.getLogger(__name__)

LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
CONTEXT = 3  # unchanged lines shown either side of a raw edit
CELL_HEADER = "# ! CELL TYPE:"  # the first line of a cell, in a master file
MAX_FILE = 5_000_000  # characters of a master file (the course's longest is 400,000)


# ----------------------------------------------------------------------------------------------------- the audit


@dataclass(frozen=True)
class Audit:
    """One pull request being audited in a checkout of the content repo."""

    pr: int
    worktree: Path
    head: str  # the commit the preview was built from: edits are measured against it
    base: str  # where the pull request branched off main: its own changes are head's since then
    token: str

    def file(self, path: str) -> Path:
        """A master file of the preview, in the checkout. Never a file outside it, whatever the path or a link says."""
        if not review.MASTER_PATH_RE.match(path):
            raise Http404("Not a master file")
        file = self.worktree / path
        if file.parent.resolve() != (self.worktree.resolve() / path).parent or file.is_symlink():
            raise Http404("Not a file of this checkout")
        return file

    def git(self, *args: str) -> str:
        """The output of a git command in the checkout. It takes no lock there: a git command of yours, run at the
        same moment, must not find the index locked by this."""
        env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
        done = subprocess.run(
            ["git", "-C", str(self.worktree), "-c", "core.quotepath=false", *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=30,
        )
        if done.returncode:
            raise RuntimeError(done.stderr.strip() or f"git {args[0]} failed")
        return done.stdout


class _QuietPolls(logging.Filter):
    """The page asks for the checkout's edits every second: those requests stay out of the site's log."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not ("/api/audit/edits/" in record.getMessage() and str(getattr(record, "status_code", "")).startswith(("2", "3")))


if os.environ.get("ARENA_AUDIT"):
    logging.getLogger("django.server").addFilter(_QuietPolls())

_audit: tuple[str, float, Audit | None] | None = None  # (file, its mtime, what it said)


def audit_for(pr: int) -> Audit | None:
    """The audit this site is serving, if it is of this pull request."""
    global _audit
    name = os.environ.get("ARENA_AUDIT")
    if not name or "DYNO" in os.environ:  # (Heroku sets DYNO: the live site writes to no checkout)
        return None
    try:
        mtime = os.stat(name).st_mtime
        if _audit is None or _audit[:2] != (name, mtime):
            said = json.loads(Path(name).read_text(encoding="utf-8"))
            audit = Audit(
                pr=int(said["pr"]), worktree=Path(said["worktree"]), head=str(said["head"]), base=str(said["base"]),
                token=str(said["token"]),
            )
            if not (audit.worktree.is_dir() and len(audit.token) >= 16 and re.fullmatch(r"[0-9a-f]{40}", audit.head)):
                raise ValueError("not a checkout, or no token, or no commit")
            _audit = (name, mtime, audit)
    except (OSError, ValueError, KeyError, TypeError) as e:
        logger.warning("ARENA_AUDIT can't be used: %s", e)
        _audit = (name, 0.0, None)
    return _audit[2] if _audit[2] and _audit[2].pr == pr else None


class Context(review.ReviewContext):
    """A preview built from the PR's head in a checkout: its master files are the head's, line for line, and what
    the pull request changes is read from git there, not asked of GitHub."""

    _diffs: dict[tuple, dict] = {}

    def __init__(self, preview: dict, audit: Audit):
        super().__init__(preview, lambda path: previews.fetch_text(audit.pr, path))
        self.audit = audit

    def files(self) -> dict[str, dict]:
        key = (self.audit.worktree, self.audit.base, self.audit.head)
        if key not in Context._diffs:
            out = self.audit.git(
                "diff", "--no-color", "--no-ext-diff", "--no-renames", "-U3", self.audit.base, self.audit.head, "--",
                "infrastructure/chapters",
            )
            Context._diffs = {key: _files_of(out)}
        return Context._diffs[key]

    def sources(self, path: str):
        self.check_path(path)
        if path not in self._maps:
            lines = self._fetch_preview_text(path).splitlines()
            self._maps[path] = (lines, lines, review._LineMap(lines, lines))
        return self._maps[path]


def _files_of(diff: str) -> dict[str, dict]:
    """`git diff`'s output as GitHub's API lists a pull request's files: {path: {"filename", "status", "patch"}},
    a patch being the file's hunks."""
    files = {}
    for part in re.split(r"^diff --git ", diff, flags=re.MULTILINE)[1:]:
        head, at, hunks = part.partition("\n@@")
        name = re.search(r"^\+\+\+ b/(.*)$", head, re.MULTILINE) or re.search(r"^--- a/(.*)$", head, re.MULTILINE)
        if not name:
            continue
        status = "added" if "\nnew file mode" in head else "removed" if "\ndeleted file mode" in head else "modified"
        files[name.group(1)] = {"filename": name.group(1), "status": status, "patch": ("@@" + hunks).rstrip("\n") if at else ""}
    return files


# ------------------------------------------------------------------------------------- a file's changes, as edits


@dataclass(frozen=True)
class Block:
    """A block of a page, by the lines of the head's master file it came from (1-indexed, inclusive)."""

    start: int  # as the page's marker gives them
    end: int
    hash: str
    first: int  # its content: without a cell's r''' line or blank lines at either end
    last: int
    lo: int  # 0-indexed [lo, hi): its content and the blank lines around it, up to the next block's content
    hi: int


def blocks_of(head: list[str], markers) -> list[Block]:
    """The blocks of a master file, in order, from its pages' markers: (start, end, hash) each."""
    found = []
    for start, end, digest in sorted(set(markers)):
        content = review.cell_content_range(head, start, end)
        if content and (not found or content[0] > found[-1][3]):  # (blocks don't overlap; one that did is left out)
            found.append((start, end, digest, content[0], content[1]))
    blocks = []
    for k, (start, end, digest, first, last) in enumerate(found):
        lo, floor = first - 1, found[k - 1][4] if k else 0
        while lo > floor and not head[lo - 1].strip():
            lo -= 1
        hi, ceiling = last, found[k + 1][3] - 1 if k + 1 < len(found) else len(head)
        while hi < ceiling and not head[hi].strip():
            hi += 1
        blocks.append(Block(start, end, digest, first, last, lo, hi))
    return blocks


def opcodes(old: list[str], new: list[str]) -> list[tuple[str, int, int, int, int]]:
    """How `old` becomes `new`, as difflib gives opcodes: runs of equal lines, with one change between each two.

    difflib alone takes a second over a long master file with a change near each end: it weighs every blank line
    against every other. So the two are first lined up where that is certain, and difflib only sees what is left:
    the lines they start and end with alike are paired off (in an audit that is nearly all of the file), then the
    lines found once in each, wherever those come in the same order in both (a "patience" diff)."""
    n, m = len(old), len(new)
    p = 0
    while p < n and p < m and old[p] == new[p]:
        p += 1
    s = 0
    while s < n - p and s < m - p and old[n - 1 - s] == new[m - 1 - s]:
        s += 1
    pairs = [(k, k) for k in range(p)]  # (line of old, the line of new it is), in order
    at_i, at_j = p, p
    for i, j in _anchors(old, new, p, n - s, p, m - s) + [(n - s, m - s)]:
        if old[at_i:i] == new[at_j:j]:
            pairs.extend((at_i + k, at_j + k) for k in range(i - at_i))
        elif i > at_i and j > at_j:
            between = difflib.SequenceMatcher(None, old[at_i:i], new[at_j:j], autojunk=False)
            for a, b, size in between.get_matching_blocks():
                pairs.extend((at_i + a + k, at_j + b + k) for k in range(size))
        if i < n - s:
            pairs.append((i, j))
        at_i, at_j = i + 1, j + 1
    pairs.extend((n - s + k, m - s + k) for k in range(s))
    ops, i, j, k = [], 0, 0, 0
    while k < len(pairs):
        a, b = pairs[k]
        if (a, b) != (i, j):
            ops.append(("replace" if a > i and b > j else "delete" if a > i else "insert", i, a, j, b))
        run = k
        while run + 1 < len(pairs) and pairs[run + 1] == (pairs[run][0] + 1, pairs[run][1] + 1):
            run += 1
        i, j = pairs[run][0] + 1, pairs[run][1] + 1
        ops.append(("equal", a, i, b, j))
        k = run + 1
    if (i, j) != (n, m):
        ops.append(("replace" if n > i and m > j else "delete" if n > i else "insert", i, n, j, m))
    return _slid_up(ops, new)


def _anchors(old: list[str], new: list[str], i1: int, i2: int, j1: int, j2: int) -> list[tuple[int, int]]:
    """The lines found once in old[i1:i2] and once in new[j1:j2], as (line of old, line of new): the longest run of
    them that comes in the same order in both."""
    seen_old: dict[str, int] = {}
    for i in range(i1, i2):
        seen_old[old[i]] = -1 if old[i] in seen_old else i
    seen_new: dict[str, int] = {}
    for j in range(j1, j2):
        seen_new[new[j]] = -1 if new[j] in seen_new else j
    both = sorted((i, seen_new[line]) for line, i in seen_old.items() if i >= 0 and seen_new.get(line, -1) >= 0)
    # the longest increasing run of new's lines, by patience sorting: tails[k] ends the best run of length k + 1
    tails: list[int] = []
    tail_at: list[int] = []
    back = [-1] * len(both)
    for k, (_, j) in enumerate(both):
        pile = bisect.bisect_left(tails, j)
        if pile == len(tails):
            tails.append(j)
            tail_at.append(k)
        else:
            tails[pile] = j
            tail_at[pile] = k
        back[k] = tail_at[pile - 1] if pile else -1
    found = []
    k = tail_at[-1] if tail_at else -1
    while k >= 0:
        found.append(both[k])
        k = back[k]
    return found[::-1]


def _slid_up(ops: list, new: list[str]) -> list:
    """New lines that could as well go in one line higher (the line above them is the same as the last of them: a
    paragraph added between two others is "blank line, paragraph" as much as "paragraph, blank line") do. Then
    what is added under a block is added to that block, and not to the top of the next one."""
    ops = [list(op) for op in ops]
    for t, op in enumerate(ops):
        if op[0] != "insert" or not t:
            continue
        above = ops[t - 1]
        while above[2] - above[1] > 1 and new[op[3] - 1] == new[op[4] - 1]:
            above[2] -= 1
            above[4] -= 1
            op[1] -= 1
            op[2] -= 1
            op[3] -= 1
            op[4] -= 1
            if t + 1 < len(ops):
                ops[t + 1][1] -= 1
                ops[t + 1][3] -= 1
            else:
                ops.append(["equal", op[2], op[2] + 1, op[4], op[4] + 1])
    return [tuple(op) for op in ops]


def _owner(blocks: list[Block], firsts: list[int], i1: int, i2: int) -> Block | None:
    """The block a change to head lines [i1, i2) is an edit of, if it is one block's."""
    k = bisect.bisect_right(firsts, i1 + 1) - 1  # the last block whose content starts at or before line i1 + 1
    near = [blocks[j] for j in (k - 1, k, k + 1) if 0 <= j < len(blocks)]
    if i1 == i2:  # new lines, going in before head line i1 + 1
        rules = [
            lambda b: b.first - 1 < i1 < b.last,  # between two of its lines
            lambda b: i1 == b.last,  # right after its last line
            lambda b: i1 == b.first - 1,  # right before its first
            lambda b: b.last < i1 <= b.hi,  # among the blank lines under it
            lambda b: b.lo <= i1 < b.first - 1,  # among the blank lines above it
        ]
        return next((b for rule in rules for b in near if rule(b)), None)
    inside = [b for b in near if b.lo <= i1 and i2 <= b.hi]
    # (the blank lines between two blocks are in both's reach: such lines alone go with the block above)
    return next((b for b in inside if i1 < b.last and i2 > b.first - 1), inside[0] if inside else None)


def _span(ops: list, block: Block, mine: list) -> tuple[int, int, int, int] | None:
    """Where a block is in both files: head lines [hs, he), its content with whatever its changes take in of the
    blank lines around it, and the checkout's lines [ws, we) that those are now. None if a change that isn't this
    block's own reaches into it: then the block's lines aren't any lines of the checkout's file."""
    hs = min([block.first - 1] + [op[1] for op in mine])
    he = max([block.last] + [op[2] for op in mine])
    ws = we = None
    for op in ops:
        tag, i1, i2, j1, j2 = op
        if i1 > he:
            break
        if op in mine:
            a, b = j1, j2
        elif tag == "equal":
            if min(i2, he) <= max(i1, hs):
                continue
            a, b = j1 + max(i1, hs) - i1, j1 + min(i2, he) - i1
        elif (i1 < he and i2 > hs) or (i1 == i2 and hs < i1 < he):
            return None
        else:
            continue
        ws = a if ws is None else ws
        we = b
    return None if ws is None else (hs, he, ws, we)


def _trim(lines: list[str]) -> str:
    """Lines as an edit's text: without blank lines at either end."""
    a, b = 0, len(lines)
    while a < b and not lines[a].strip():
        a += 1
    while b > a and not lines[b - 1].strip():
        b -= 1
    return "\n".join(lines[a:b]).rstrip()


def _id(*parts) -> str:
    return "w" + hashlib.sha1(":".join(str(p) for p in parts).encode()).hexdigest()[:14]


class Changes:
    """The differences between a master file at the PR's head and the same file in the checkout, by block."""

    def __init__(self, path: str, head: list[str], now: list[str], blocks: list[Block]):
        self.path, self.head, self.now, self.blocks = path, head, now, blocks
        self._items: list[dict] | None = None
        self.ops = opcodes(head, now)
        firsts = [b.first for b in blocks]
        self.mine: dict[Block, list] = {}  # each block's own changes
        self.raw: list = []  # the changes that are no one block's
        for op in self.ops:
            if op[0] == "equal":
                continue
            # (lines that start a cell are no block's text: a cell added under a code cell isn't more code)
            starts_a_cell = any(line.startswith(CELL_HEADER) for line in head[op[1] : op[2]] + now[op[3] : op[4]])
            block = None if starts_a_cell else _owner(blocks, firsts, op[1], op[2])
            if block is None:
                self.raw.append(op)
            else:
                self.mine.setdefault(block, []).append(op)
        # A block whose changes leave its text as it was (a blank line more or less beside it): nothing to show as
        # an edit of the block, so the lines themselves are shown
        for block in list(self.mine):
            span = _span(self.ops, block, self.mine[block])
            if span is None or _trim(now[span[2] : span[3]]) == _trim(head[block.first - 1 : block.last]):
                self.raw.extend(self.mine.pop(block))
        self.raw.sort(key=lambda op: (op[1], op[3]))

    def block(self, start: int, end: int) -> Block | None:
        return next((b for b in self.blocks if b.start == start and b.end == end), None)

    def text(self, block: Block) -> str | None:
        """A block's text as the checkout has it (None: a change that isn't its own reaches into it)."""
        span = _span(self.ops, block, self.mine.get(block, []))
        return None if span is None else _trim(self.now[span[2] : span[3]])

    def items(self) -> list[dict]:
        """The changes as the page's draft has edits: one for each changed block, then the raw ones."""
        if self._items is None:
            self._items = self._list()
        return self._items

    def _list(self) -> list[dict]:
        items = []
        for block in sorted(self.mine, key=lambda b: b.start):
            items.append({
                "id": _id(self.path, block.start),
                "kind": "suggestion",
                "path": self.path,
                "start": block.start,
                "end": block.end,
                "hash": block.hash,
                "original": "\n".join(self.head[block.first - 1 : block.last]),
                "replacement": self.text(block),
                "cellType": review.cell_type_at(self.head, block.first),
            })
        for tag, i1, i2, j1, j2 in self.raw:
            # ...with the unchanged lines either side, as far as the next change
            before = next((op for op in self.ops if op[0] == "equal" and op[2] == i1), None)
            after = next((op for op in self.ops if op[0] == "equal" and op[1] == i2), None)
            a = min(CONTEXT, before[2] - before[1]) if before else 0
            b = min(CONTEXT, after[2] - after[1]) if after else 0
            near = [blk for blk in self.blocks if blk.first - 1 <= i1] or self.blocks[:1]
            item = {
                "id": _id(self.path, "raw", i1, i2, j1, j2),
                "kind": "suggestion",
                "raw": True,
                "path": self.path,
                "start": near[-1].start if near else i1 + 1,
                "end": near[-1].end if near else max(i2, i1 + 1),
                "original": "\n".join(self.head[i1 - a : i2 + b]),
                "replacement": "\n".join(self.now[j1 - a : j2 + b]),
                "cellType": "code",
                "firstLine": i1 - a + 1,
                "op": [i1, i2, j1, j2],
                "what": _what(self.head[i1:i2], self.now[j1:j2]),
            }
            if near:
                item["hash"] = near[-1].hash
            items.append(item)
        return items

    def with_block(self, block: Block, text: str) -> list[str] | None:
        """The checkout's lines with a block's text set to `text` (empty: the block is removed). Whatever else the
        block's own changes did to the blank lines around it is put back as the head has it. None: see `_span`."""
        span = _span(self.ops, block, self.mine.get(block, []))
        if span is None:
            return None
        hs, he, ws, we = span
        new = text.split("\n") if text else []
        return self.now[:ws] + self.head[hs : block.first - 1] + new + self.head[block.last : he] + self.now[we:]

    def without_raw(self, op: list[int]) -> list[str] | None:
        """The checkout's lines with one raw change taken back."""
        found = next((r for r in self.raw if list(r[1:]) == list(op)), None)
        if found is None:
            return None
        _, i1, i2, j1, j2 = found
        return self.now[:j1] + self.head[i1:i2] + self.now[j2:]


def _what(old: list[str], new: list[str]) -> str:
    """A raw change in a few words."""
    count = lambda n: f"{n} line{'' if n == 1 else 's'}"
    if not any(l.strip() for l in old + new):
        return f"{count(len(new))} of blank added" if not old else f"{count(len(old))} of blank removed" if not new else "blank lines changed"
    if not old:
        return f"{count(len(new))} added"
    if not new:
        return f"{count(len(old))} removed"
    return f"{count(len(old))} changed"


# ------------------------------------------------------------------------------------------- the checkout's files


def _read(file: Path) -> tuple[list[str], str]:
    """A file's lines, and how its lines end."""
    with open(file, encoding="utf-8", newline="") as f:
        text = f.read(MAX_FILE + 1)
    if len(text) > MAX_FILE:
        raise ValueError("it is too long")
    eol = "\r\n" if "\r\n" in text else "\n"
    return text.replace("\r\n", "\n").split("\n"), eol


def _write(file: Path, lines: list[str], eol: str) -> None:
    with open(file, "w", encoding="utf-8", newline="") as f:
        f.write(eol.join(lines))


_lock = threading.Lock()  # one reading or writing of the checkout at a time
_markers: dict[tuple, dict[str, list]] = {}  # a preview's blocks, by master file: fixed once it is built
_seen: dict[tuple, tuple] = {}  # (checkout, path) -> (the file's mtime and size, its Changes or why there are none)
_others: dict[Path, tuple[float, list[str]]] = {}  # checkout -> (when asked, the other files that differ from head)


def _preview_markers(audit: Audit, preview: dict) -> dict[str, list]:
    key = (audit.worktree, audit.head)
    if key not in _markers:
        found: dict[str, list] = {}
        for page in preview["source_maps"]:
            try:
                marked = previews.fetch_text(audit.pr, page[:-3] + ".srcmap.md")
            except Http404:
                continue
            for m in previews.MARKER_PARTS_RE.finditer(marked):
                if m.group("path"):
                    found.setdefault(m.group("path"), []).append((int(m.group("start")), int(m.group("end")), m.group("hash") or ""))
        _markers.clear()
        _markers[key] = found
    return _markers[key]


def changes(audit: Audit, preview: dict, path: str) -> Changes:
    """A master file's changes in the checkout. Raises ValueError (with why) if the file can't be compared."""
    if path not in preview["masters"]:
        raise Http404("Not a master file of this preview")
    file = audit.file(path)
    try:
        stat = file.stat()
    except OSError:
        raise ValueError("it isn't in your checkout any more") from None
    stamp = (stat.st_mtime_ns, stat.st_size)
    seen = _seen.get((audit.worktree, audit.head, path))
    if seen is None or seen[0] != stamp:
        try:
            now, _ = _read(file)
            head = previews.fetch_text(audit.pr, path).replace("\r\n", "\n").split("\n")
            found = Changes(path, head, now, blocks_of(head, _preview_markers(audit, preview).get(path, [])))
        except (OSError, UnicodeDecodeError, ValueError) as e:
            found = ValueError(str(e) if isinstance(e, ValueError) else "it can't be read as text")
        seen = _seen[(audit.worktree, audit.head, path)] = (stamp, found)
    if isinstance(seen[1], ValueError):
        raise seen[1]
    return seen[1]


def other_files(audit: Audit) -> list[str]:
    """Files that differ from the PR's head in the checkout, other than the preview's master files: the page has no
    way to show them, but can say they are there. Asked of git at most every few seconds."""
    asked = _others.get(audit.worktree)
    if asked is None or time.monotonic() - asked[0] > 5:
        try:
            names = audit.git("diff", "--name-only", "--no-renames", audit.head, "--").splitlines()
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            logger.warning("audit: git diff in %s: %s", audit.worktree, e)
            names = asked[1] if asked else []
        asked = _others[audit.worktree] = (time.monotonic(), names)
    return asked[1]


def state(audit: Audit, preview: dict) -> dict:
    """Everything the page shows of the checkout: its edits, and what it can't show."""
    items, problems = [], []
    for path in preview["masters"]:
        try:
            items.extend(changes(audit, preview, path).items())
        except ValueError as e:
            problems.append(f"{path}: {e}")
    others = [name for name in other_files(audit) if name not in preview["masters"]]
    said = {"items": items, "problems": problems, "others": others}
    said["version"] = hashlib.sha1(json.dumps(said, sort_keys=True).encode()).hexdigest()[:16]
    return said


# ------------------------------------------------------------------------------------------------------ the API


def _guard(request, pr: int, writing: bool) -> Audit:
    audit = audit_for(pr)
    if audit is None:
        raise Http404("No audit of this pull request here")
    # Addressed to this machine by name: a page elsewhere that has pointed a name of its own at 127.0.0.1 isn't
    if split_domain_port(request.get_host())[0] not in LOCAL_HOSTS:
        raise PermissionError("an audit is only served to this machine")
    if writing and request.headers.get("X-Audit-Token") != audit.token:
        raise PermissionError("that isn't this audit's page")
    return audit


def page_config(preview: dict) -> dict | None:
    """What an audited preview's pages tell review.js (see review.page_config)."""
    audit = audit_for(preview["pr"])
    if audit is None:
        return None
    return {
        "url": f"{preview['base_path']}/api/audit/edits/",
        "patchUrl": f"{preview['base_path']}/api/audit/patch/",
        "token": audit.token,
        "worktree": str(audit.worktree),
        "head": audit.head[:7],
    }


@csrf_exempt  # (no cookie is involved: a write is let in by the audit's token, see _guard)
@never_cache
@require_http_methods(["GET", "POST"])
def edits_api(request, pr: int):
    """GET .../api/audit/edits/?v=<version> : the checkout's edits ({"same": true} if they are still that version).
    POST {"action": "set", "path", "start", "end", "replacement", "was"} : set a block's text in the checkout's file
    (`was`: what the page took the block's text to be; the file is left alone if it has changed since).
    POST {"action": "revert", "path", "start", "end"} : put a block back as the PR's head has it.
    POST {"action": "revert", "path", "op"} : take a raw change back.
    Each answers with the edits as they are afterwards."""
    try:
        audit = _guard(request, pr, writing=request.method == "POST")
    except PermissionError as e:
        return HttpResponseForbidden(str(e))
    preview = previews.get_preview(pr)
    with _lock:
        if request.method == "POST":
            try:
                problem = _act(audit, preview, review._json_body(request))
            except ValueError as e:
                return HttpResponseBadRequest(str(e))
            if problem:
                return JsonResponse({"error": problem, **state(audit, preview)}, status=409)
        said = state(audit, preview)
    if request.method == "GET" and request.GET.get("v") == said["version"]:
        return JsonResponse({"same": True, "version": said["version"]})
    return JsonResponse(said)


def _act(audit: Audit, preview: dict, body: dict) -> str | None:
    """Do what the page asks to a master file. Returns why not, if the file isn't as the page took it to be."""
    action, path = body.get("action"), body.get("path")
    if action not in ("set", "revert") or not isinstance(path, str):
        raise ValueError("expected an action and a path")
    try:
        found = changes(audit, preview, path)
    except ValueError as e:
        return f"{path}: {e}"
    file = audit.file(path)
    _, eol = _read(file)
    if isinstance(body.get("op"), list):
        if action != "revert" or not all(isinstance(n, int) for n in body["op"]):
            raise ValueError("expected a change to take back")
        lines = found.without_raw(body["op"])
        if lines is None:
            return "The file has changed since: that change isn't in it as it was."
    else:
        if not (isinstance(body.get("start"), int) and isinstance(body.get("end"), int)):
            raise ValueError("expected the block's lines")
        block = found.block(body["start"], body["end"])
        # (an edit pasted from a draft made on the live preview has that preview's line numbers: its block is found
        # by what the block's text was)
        digest = body.get("hash")
        if isinstance(digest, str) and digest and (block is None or block.hash != digest):
            same = [b for b in found.blocks if b.hash == digest]
            block = same[0] if len(same) == 1 else None
        if block is None:
            return "That part isn't in this preview as it was when the edit was made."
        original = "\n".join(found.head[block.first - 1 : block.last])
        if action == "revert":
            text = original
        else:
            text = body.get("replacement")
            if not isinstance(text, str) or len(text) > review.MAX_EDIT:
                raise ValueError(f"an edit is text of at most {review.MAX_EDIT} characters")
            text = _trim(text.replace("\r\n", "\n").split("\n"))
            current = found.text(block)
            was = body.get("was")
            if current is not None and isinstance(was, str) and _trim(was.split("\n")) != current:
                return "This part has changed in your checkout since you opened it here (in your editor?). Your text is still in the box: copy it, cancel, and edit the part again."
        lines = found.with_block(block, text)
        if lines is None:
            return ("In your checkout this part was changed together with what is next to it, so it can't be set on its "
                    "own from here: edit it in the file, or take that change back first (it is shown beside this part).")
    if lines != found.now:
        _write(file, lines, eol)
    return None


@never_cache
@require_http_methods(["GET"])
def patch(request, pr: int):
    """.../api/audit/patch/ : everything the checkout changes since the PR's head, as a patch file (`git diff`)."""
    try:
        audit = _guard(request, pr, writing=False)
    except PermissionError as e:
        return HttpResponseForbidden(str(e))
    try:
        text = audit.git("diff", "--no-color", "--no-ext-diff", "--binary", audit.head, "--")
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        return HttpResponse(f"git couldn't make the patch: {e}", status=500, content_type="text/plain; charset=utf-8")
    note = (
        f"Changes in a checkout of pull request #{pr}, since its commit {audit.head}.\n"
        f"Apply on that commit with: git apply pr-{pr}-edits.patch\n\n"
    )
    response = HttpResponse(note + text, content_type="text/x-patch; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="pr-{pr}-edits.patch"'
    return response
