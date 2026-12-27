"""
Site search with SQLite's FTS5: one row per heading of the course's pages and the site's own (setup, FAQ, ...).

The index is in memory. A background thread builds it when the site starts, then checks for changes every ten minutes.
Only changed pages are rendered again. If a page can't be fetched, its old rows stay (unless it's gone: a 404).

Building takes a while, so bin/post_compile saves an index (STARTER) to use until then. Search works without it, only later.
"""

import hashlib
import html
import logging
import re
import sqlite3
import textwrap
import threading
import time
from pathlib import Path

from django.http import Http404, JsonResponse
from django.views.decorators.http import require_safe

from . import views
from .chapters import get_all_chapters

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 600
RETRY_SECONDS = 60  # after a failed refresh
STARTER = Path(__file__).parent.parent / "search_index.db"

# Address, name, file in pages/content/ (the planner's page is all JavaScript)
SITE_PAGES = [
    ("/setup/", "Setup", "setup_instructions.md"),
    ("/faq/", "FAQ", "faq.md"),
    ("/system-requirements/", "System requirements", "system_requirements.md"),
    ("/dev/", "Contribute", "contribute.md"),
    ("/planner/", "Planner", None),
]
PLANNER_TEXT = "# Planner\n\nPlan a week-by-week schedule for studying the course, full-time or part-time."

# Part of every page's hash, so that a change to this file or to rendering replaces all rows
_VERSION = hashlib.sha256(Path(__file__).read_bytes() + views._RENDER_VERSION.encode()).hexdigest()

# "porter" matches other forms of a word (cache, caching). `_` separates words, so "compute returns" finds
# compute_returns. `titles` is for misspelt words: it matches by three-letter pieces.
_SCHEMA = """
CREATE TABLE pages(page PRIMARY KEY, hash);
CREATE VIRTUAL TABLE sections USING fts5(
    title, place, body, code, url UNINDEXED, kind UNINDEXED, page UNINDEXED, tokenize='porter unicode61');
CREATE VIRTUAL TABLE titles USING fts5(title, tokenize='trigram');
"""
_WEIGHTS = "10, 5, 1, 0.5"  # title, place, body, code

_STOP_WORDS = frozenset(
    "a an and are as at be by can do does for from how i if in is it me my of on or should so that the there this to use "
    "using was we what when where which who why will with work you your".split()
)

_index: sqlite3.Connection | None = None
_index_lock = threading.Lock()  # one query at a time on the connection
_status: dict = {"built": None, "checked": None, "entries": 0, "failed": [], "broken": False}
_thread: threading.Thread | None = None
_thread_lock = threading.Lock()


# --- Pages to rows -------------------------------------------------------------------------------------------------

_HEADING = re.compile(r'<h([1-4])[^>]*id="([^"]*)"[^>]*>(.+?)</h\1>', re.DOTALL)  # keep in step with views._extract_headers_from_html
_INLINE_TAG = re.compile(r"</?(?:a|b|code|em|i|span|strong)\b[^>]*>")  # these don't separate words
_PRE = re.compile(r"<pre\b[^>]*>(.*?)</pre>", re.DOTALL)
_NOT_TEXT = re.compile(r"<(style|script)\b.*?</\1>|<!--.*?-->|\$\$.*?\$\$|<h5[^>]*>Learning Objectives</h5>", re.DOTALL)
_INLINE_MATH = re.compile(r"\$[^$\n]+\$")
_MATH_MARKUP = re.compile(r"\\(?:boldsymbol|mathbb|mathbf|mathcal|mathrm|text)\b|[$\\{}]")
_ID = re.compile(r'\bid="([^"]*)"')
_DROPDOWN = re.compile(r"<h[1-4]([^>]*)>|<details([^>]*)>\s*<summary[^>]*>(.*?)</summary>(.*?)</details>", re.DOTALL)  # or a heading


def _text(rendered: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", _INLINE_TAG.sub("", rendered))).split())


def _body_and_code(rendered: str) -> tuple[str, str]:
    rendered = _NOT_TEXT.sub(" ", rendered)
    code = " ".join(_text(block) for block in _PRE.findall(rendered))
    # Before unescaping, while the $ of a price is still &#36; and can't be taken for a formula's
    body = _text(_INLINE_MATH.sub(lambda m: _MATH_MARKUP.sub("", m[0]), _PRE.sub(" ", rendered)))
    return body, code


def _render_without_dropdowns(markdown_text: str) -> str:
    """
    Keeps solutions out of the index: they are in dropdowns, which are cut before rendering.

    Formulas are set aside first, as in views._render_markdown, because one may contain "</details>".
    """
    text, formulas = views._protect_latex(markdown_text.replace("\r\n", "\n"))
    for start, end in reversed(views._top_level_details_spans(text)):
        text = text[:start] + "\n\n" + text[end:]
    return views._restore_latex(views._render_markdown(text), formulas)


def _headings(markdown_text: str):
    """(anchor, title, body, code) of each heading. The anchors match the page's, since dropdowns get none."""
    rendered = _render_without_dropdowns(markdown_text.strip())
    found = list(_HEADING.finditer(rendered))
    for heading, following in zip(found, [*found[1:], None]):
        body, code = _body_and_code(rendered[heading.end() : following.start() if following else None])
        yield heading[2], _text(heading[3]).rstrip("*"), body, code


def _course_rows(address: str, day: str, text: str):
    """(title, place, body, code, url, kind) of each heading of a day's page."""
    parts = [part.strip() for part in text.split(views.SUBSECTION_DELIMITER)]
    titles = [views._extract_title_from_markdown(part) for part in parts]
    for index, part in enumerate(parts):
        if not part:
            continue
        url = f"{address}{views._subsection_id(index, titles[index])}/"
        place = f"{day} › {titles[index]}" if index else day
        for number, (anchor, heading, body, code) in enumerate(_headings(part)):
            if number:
                if index == 0 and _plain(heading) in map(_plain, titles[1:]):
                    continue  # the introduction repeats the title and objectives of each part
                kind = "exercise" if heading.lower().startswith("exercise") else "section"
                yield heading, place, body, code, f"{url}#{anchor}", kind
            elif index:  # the part's own title
                yield heading, place, body, code, url, "section"
            else:  # the day itself; its text is the same on every day with exercises, so it's left out
                yield day, place, "" if len(parts) > 1 else body, code, address, "day"


def _site_rows(address: str, name: str, text: str):
    for number, (anchor, heading, body, code) in enumerate(_headings(text)):
        yield heading if number else name, name, body, code, f"{address}#{anchor}" if number else address, "page"


def _site_rows_and_dropdowns(address: str, name: str, text: str):
    """
    Only for SITE_PAGES, whose dropdowns are guides (macOS, RunPod, ...) and not solutions. Each is a result of its own.

    It links to the dropdown's id, which search.js opens, or else to the heading above it.
    """
    yield from _site_rows(address, name, text)
    above = ""
    for heading, dropdown, summary, inside in _DROPDOWN.findall(views._render_markdown(text)):
        anchor = _ID.search(heading or dropdown)
        if summary:
            yield _text(summary), name, *_body_and_code(inside), f"{address}#{anchor[1] if anchor else above}", "page"
        elif anchor:
            above = anchor[1]


def _day_text(section: dict) -> str:
    if section.get("local_path"):
        return views._read_local_content(section["local_path"])
    if not section.get("path"):
        raise Http404("no page_file in config.yaml")
    return views._fetch_content(section["path"])


def _pages():
    """(address, name, function to read the text, function to make the rows) of every page."""
    for chapter in get_all_chapters():
        about = f"# {chapter['title']}\n\n{chapter['description']}"
        yield f"/{chapter['id']}/", chapter["title"], lambda about=about: about, _site_rows
        for section in chapter["sections"]:
            number = section.get("number")
            title = section.get("title") or section["id"]
            name = f"[{number}] {title}" if number else title
            yield f"/{chapter['id']}/{section['id']}/", name, lambda section=section: _day_text(section), _course_rows
    for address, name, file in SITE_PAGES:
        yield address, name, lambda file=file: views._read_local_content(file) if file else PLANNER_TEXT, _site_rows_and_dropdowns


# --- The index -----------------------------------------------------------------------------------------------------


def _build(old: sqlite3.Connection | None) -> tuple[sqlite3.Connection, list[str], list[str]]:
    """(index, pages that failed, days without a page). The index is `old` itself if nothing has changed."""
    new = sqlite3.connect(":memory:", check_same_thread=False)
    new.executescript(_SCHEMA)  # first, so that it fails before any work if there is no FTS5
    # No lock needed: nothing ever writes to `old`
    known = dict(old.execute("SELECT page, hash FROM pages")) if old else {}
    pages, failed, missing = {}, [], []
    for address, name, read, make_rows in _pages():
        try:
            text = read()
            digest = hashlib.sha256("\0".join((_VERSION, name, text)).encode()).hexdigest()
            pages[address] = digest, None if known.get(address) == digest else list(make_rows(address, name, text))
        except Http404:
            missing.append(address)  # not a failure: the site shows it as not yet available
        except Exception:  # one page must not stop the rest
            logger.exception("Search: %s can't be read", address)
            failed.append(address)
            if address in known:
                pages[address] = known[address], None
    if old and known == {address: digest for address, (digest, _) in pages.items()}:
        return old, failed, missing

    for address, (digest, rows) in pages.items():
        new.execute("INSERT INTO pages VALUES (?, ?)", (address, digest))
        if rows is None:
            rows = old.execute("SELECT title, place, body, code, url, kind FROM sections WHERE page = ?", (address,))
        new.executemany("INSERT INTO sections VALUES (?, ?, ?, ?, ?, ?, ?)", ((*row, address) for row in rows))
    new.execute("INSERT INTO titles(rowid, title) SELECT rowid, title FROM sections")
    new.commit()
    return new, failed, missing


def _use(index: sqlite3.Connection, built: float) -> None:
    global _index
    entries = index.execute("SELECT count(*) FROM sections").fetchone()[0]
    with _index_lock:
        _index = index
    _status.update(built=built, entries=entries)


def refresh() -> bool:
    """Bring the index up to date. False if a page failed."""
    started = time.monotonic()
    index, failed, missing = _build(_index)
    if index is not _index:
        _use(index, time.time())
        logger.info("Search: indexed %d entries in %.1f s, %d pages failed, %d missing", _status["entries"], time.monotonic() - started, len(failed), len(missing))
    _status.update(checked=time.time(), failed=failed + missing, broken=False)
    return not failed


def save_starter() -> None:
    """Called by bin/post_compile."""
    refresh()
    STARTER.write_bytes(_index.serialize())


def _load_starter() -> None:
    try:
        index = sqlite3.connect(":memory:", check_same_thread=False)
        index.deserialize(STARTER.read_bytes())
        index.execute("SELECT title, place, body, code, url, kind, sections.page, hash FROM sections, pages LIMIT 1")
        if index.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise sqlite3.DatabaseError("quick_check failed")
        _use(index, STARTER.stat().st_mtime)
        logger.info("Search: %d entries from the release, until the pages are read", _status["entries"])
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.warning("Search: the release's index can't be used (%s): building one", e)


def _keep_fresh() -> None:
    if _index is None:
        _load_starter()
    while True:
        try:
            complete = refresh()
        except Exception:  # config.yaml unreachable, no FTS5, ...
            logger.exception("Search: refresh failed, trying again in %d s", RETRY_SECONDS)
            _status["broken"] = True
            complete = False
        time.sleep(REFRESH_SECONDS if complete else RETRY_SECONDS)


def start() -> None:
    """Start the background thread, unless it runs. Also called by every search, in case it died."""
    global _thread
    with _thread_lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_keep_fresh, name="search-index", daemon=True)
            _thread.start()


def status() -> dict:
    """For /version/."""
    now = time.time()
    ago = {key: None if _status[key] is None else round(now - _status[key]) for key in ("built", "checked")}
    return {"entries": _status["entries"], "built_seconds_ago": ago["built"], "checked_seconds_ago": ago["checked"], "failed_pages": _status["failed"], "refresh_crashed": _status["broken"]}


# --- Searching -----------------------------------------------------------------------------------------------------


def _plain(text: str) -> str:
    """For comparing titles and queries: "Exercise - implement `compute_returns`" becomes "compute returns", and "[2.3] PPO" "ppo"."""
    text = re.sub(r"^\[[\d.]+\] |^exercise\b.*? - ", "", text.lower()).replace("implement ", "")
    return " ".join(re.findall(r"[^\W_]+", text))


def _similar_titles(index, words: list[str]) -> list[int]:
    """Rows whose title has at least half of the words' three-letter pieces, for misspelt words."""
    pieces = {w[i : i + 3] for w in (word.lower() for word in words) if len(w) > 3 for i in range(len(w) - 2)}
    if not pieces:
        return []
    match = " OR ".join(f'"{piece}"' for piece in pieces)
    found = index.execute("SELECT rowid, title FROM titles WHERE titles MATCH ? ORDER BY rank LIMIT 40", (match,))
    return [row for row, title in found if sum(piece in title.lower() for piece in pieces) * 2 >= len(pieces)]


def search(query: str, limit: int = 20) -> dict | None:
    """
    The sections that match `query`, best first, or None while there is no index.

    {"results": [{title, place, url, kind, text, snippet, title_marked}], "match": "all", "some" or "similar", "full": n}.
    In `snippet` and `title_marked`, matching words are between \\x02 and \\x03. `match` is "all" if the first `full` results
    have every word, "some" if none does, and "similar" if there are only titles spelt like the query, or nothing.
    """
    start()
    # _ranked quotes these, so a query can't contain FTS5 syntax
    words = [w for w in re.findall(r"\w+(?:[._-]\w+)*", query[:200]) if re.search(r"[^\W_]", w)][:12]
    words = [w for w in words if w.lower() not in _STOP_WORDS] or words
    with _index_lock:
        if (index := _index) is None:
            return None
        if not words:
            return {"results": [], "match": "all", "full": 0}
        try:
            return _ranked(index, query, words, limit)
        except sqlite3.Error:
            logger.exception("Search: query failed")
            return {"results": [], "match": "all", "full": 0}


def _ranked(index, query: str, words: list[str], limit: int) -> dict:
    terms = [f'"{w}"' for w in words]
    if len(words[-1]) >= 3:
        terms[-1] += "*"  # the last word may still be being typed

    def matches(expression: str) -> list[tuple[int, str, str, str]]:
        ranked = f"SELECT rowid, title, url, kind FROM sections WHERE sections MATCH ? ORDER BY bm25(sections, {_WEIGHTS}) LIMIT 40"
        return index.execute(ranked, (expression,)).fetchall()

    found = matches(" AND ".join(terms))
    full = len(found)
    if len(found) < 3 and len(terms) > 1:  # add those with only some of the words
        found += matches(" OR ".join(terms))

    name = _plain(query)
    named = [(url, kind) for _, title, url, kind in found if _plain(title) == name]
    # If a day or a part is about what the query names, a small section of that name may be a side note: the day or part
    # comes first, unless the section's page has the exercise of that name too
    main = {url for _, title, url, _ in found if named and "#" not in url and f" {name} " in f" {_plain(title)} "}
    exercise_pages = {url.partition("#")[0] for url, kind in named if kind == "exercise"}
    first = {url for url, _ in named if "#" not in url or not main or url.partition("#")[0] in exercise_pages}

    # Full matches first, and within each group what the query names
    order = sorted(range(len(found)), key=lambda i: (i >= full, found[i][2] not in first, found[i][2] not in main))
    rows = [found[i][0] for i in order]

    def is_known(word: str) -> bool:
        return index.execute("SELECT 1 FROM sections WHERE sections MATCH ? LIMIT 1", (f'"{word}"*',)).fetchone() is not None

    similar = [] if all(len(w) < 4 or is_known(w) for w in words) else _similar_titles(index, words)
    rows = list(dict.fromkeys(similar + rows))[:limit]

    fields = "title, place, url, kind, body, highlight(sections, 0, char(2), char(3)), " + ", ".join(
        f"snippet(sections, {column}, char(2), char(3), '…', 24)" for column in (2, 3)
    )
    shown = {}
    if rows:
        marks = ",".join("?" * len(rows))
        wanted = f"SELECT rowid, {fields} FROM sections WHERE sections MATCH ? AND rowid IN ({marks})"
        shown = {row: rest for row, *rest in index.execute(wanted, (" OR ".join(terms), *rows))}
    results = []
    for row in rows:
        if row not in shown:  # from _similar_titles: no word matches as typed
            plain = index.execute("SELECT title, place, url, kind, body FROM sections WHERE rowid = ?", (row,)).fetchone()
            shown[row] = [*plain, plain[0], textwrap.shorten(plain[4], 160, placeholder="…"), ""]
        title, place, url, kind, text, marked, in_text, in_code = shown[row]
        snippet = in_code if "\x02" in in_code and "\x02" not in in_text else in_text
        place = "" if place == title else place.removesuffix(f" › {title}")  # don't repeat the title
        results.append(dict(title=title, place=place, url=url, kind=kind, text=text, snippet=snippet, title_marked=marked))
    return {"results": results, "match": "all" if full else "some" if found else "similar", "full": full}


@require_safe
def search_api(request):
    """/api/search/?q=... Without an index: 503 while it is being built, 500 if that failed."""
    found = search(request.GET.get("q", ""))
    if found is None:
        return JsonResponse({"error": "No index"}, status=500 if _status["broken"] else 503, headers={"Cache-Control": "no-store"})
    for result in found["results"]:
        del result["text"], result["title"]
    return JsonResponse(found, headers={"Cache-Control": "public, max-age=60"})
