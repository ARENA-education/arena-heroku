"""
Reading a pull request's preview: the pages it regenerated, as the content repo's pr-preview workflow published them.

Previews live on the content repo's `pr-preview` branch, one `pr-<N>/` directory per open PR, written only by that
repo's pr-preview workflow (which gates on the PR's author). The site serves them at /pr-preview/pr-<N>/...: the same
chapter pages as the live site (pages/views.py renders both), with the pages the PR changed taken from here.
See README.md in this folder.
"""

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import unquote

import requests
import yaml
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_safe

from .. import github_cache

logger = logging.getLogger(__name__)

# A source-map marker in a preview page: `<!-- arena-src: <master path>#L<start>-L<end> h=<hash> -->` before a block
# that came from those master-file lines, `<!-- arena-src: generated -->` before one the converter made (review.py)
MARKER_RE = re.compile(r"<!-- arena-src: [^<>]*? -->")
# ...and what one says, for the block it is before
MARKER_PARTS_RE = re.compile(
    r"<!-- arena-src: (?P<path>infrastructure/chapters/[A-Za-z0-9_./-]+\.py)#L(?P<start>\d+)-L(?P<end>\d+)"
    r"(?: h=(?P<hash>[0-9a-f]+))? -->"
)


def _site():
    from .. import views  # pages/views.py renders previews with this module, so it is imported late here

    return views


def raw_url(pr: int, path: str) -> str:
    """
    The raw URL of a file in a PR preview.

    Never read a PR's own ref here: that would render markdown from anyone who opens a PR, on this site's origin.
    """
    base = os.environ.get("PR_PREVIEW_RAW_BASE")
    if not base:
        owner = os.environ.get("GH_OWNER", "ARENA-education")
        repo = os.environ.get("GH_REPO", "ARENA_materials")
        branch = os.environ.get("PR_PREVIEW_BRANCH", "pr-preview")
        ref, there = _published(branch)
        if there is not None and f"pr-{pr}" not in there:
            raise Http404(f"No preview for PR #{pr}")
        base = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}"
    return f"{base.rstrip('/')}/pr-{pr}/{path}"


_ASK_EVERY = 20  # seconds between two questions to GitHub about where the previews' branch is
_branch: tuple[float, str, set[str] | None] = (0.0, "", None)  # when it was asked, and what it said (see _published)
_branch_lock = threading.Lock()


def _published(branch: str) -> tuple[str, set[str] | None]:
    """
    The commit the previews' branch is at, and the names of the previews in it.

    GitHub's file server keeps each file of a branch for five minutes, each file by itself, so read by the branch's
    name a new preview.json can come with a page as it was before. A commit's files never change. Without a token (60
    questions an hour), or if GitHub doesn't say: the branch's name, and None.
    """
    global _branch
    from . import review

    # (while one request asks, the others go on with what was true 20 seconds ago)
    if time.time() - _branch[0] >= _ASK_EVERY and _branch_lock.acquire(blocking=not _branch[1]):
        try:
            asked, was, names = _branch
            if time.time() - asked >= _ASK_EVERY:
                ref, repo = f"refs/heads/{branch}", f"/repos/{review.repo()}"
                there = None
                if os.environ.get("GH_TOKEN"):
                    try:
                        commit = review._github_get(f"{repo}/git/ref/heads/{branch}")["object"]["sha"]
                        there = names if commit == was else {e["path"] for e in review._github_get(f"{repo}/git/trees/{commit}")["tree"]}
                        ref = commit
                    except (requests.RequestException, KeyError, TypeError) as e:
                        logger.warning("Previews: GitHub didn't say where %s is: %s", branch, e)
                if was and ref != was:  # (or the files of every build would stay in memory)
                    for url in [u for u in list(github_cache._cache) if f"/{was}/pr-" in u]:
                        github_cache.invalidate_cache(url)
                _branch = (time.time(), ref, there)
        finally:
            _branch_lock.release()
    return _branch[1:]


def fetch_text(pr: int, path: str) -> str:
    """
    A file of a PR preview. With PR_PREVIEW_DIR set, previews are read from that directory on this machine instead
    (laid out as the `pr-preview` branch is, pr-<N>/...): a preview built here, for an audit (audit.py).
    """
    local = os.environ.get("PR_PREVIEW_DIR")
    if not local:
        return _site()._fetch_text(raw_url(pr, path))
    base = Path(local).resolve() / f"pr-{pr}"
    file = (base / path).resolve()
    if not file.is_relative_to(base) or not file.is_file():
        raise Http404(f"Not in the preview of PR #{pr}: {path}")
    return file.read_text(encoding="utf-8")


def get_preview(pr: int) -> dict:
    """
    Load a PR preview's manifest (pr-<N>/preview.json) and return the template
    context describing it. Raises Http404 if there is no preview for this PR.
    """
    try:
        manifest = json.loads(fetch_text(pr, "preview.json"))
    except (requests.RequestException, ValueError) as exc:
        raise Http404(f"No preview for PR #{pr}") from exc
    if not isinstance(manifest, dict):
        raise Http404(f"Malformed preview manifest for PR #{pr}")

    def str_list(key: str) -> list[str]:
        value = manifest.get(key)
        return [str(p) for p in value] if isinstance(value, list) else []

    owner = os.environ.get("GH_OWNER", "ARENA-education")
    repo = os.environ.get("GH_REPO", "ARENA_materials")
    return {
        "pr": pr,
        "title": str(manifest.get("title", "")),
        "head_sha": str(manifest.get("head_sha", "")),
        "pages": str_list("pages"),
        "notebooks": str_list("notebooks"),
        # For comments and suggested edits (review.py): the pages published again with source-map markers
        # (<page>.srcmap.md, see parse_subsections), and the master files the markers point into
        "source_maps": str_list("source_maps"),
        "masters": str_list("masters"),
        # Whether the PR changes config.yaml (a new day, a new chapter...): then the preview's list of chapters and
        # days is the PR's (see chapters)
        "config": manifest.get("config") is True,
        "base_path": f"/pr-preview/pr-{pr}",
        "pr_url": f"https://github.com/{owner}/{repo}/pull/{pr}",
    }


CONFIG_PATH = "infrastructure/core/config.yaml"
_MAX_CONFIG_CHARS = 1_000_000
_configs: dict[str, dict | None] = {}  # sha256 of a preview's config.yaml -> its chapters (None: unusable)
_configs_lock = threading.Lock()


def chapters(preview: dict) -> dict | None:
    """
    The chapters and days of a preview whose PR changes config.yaml: {chapter_id: chapter}, as pages/chapters.py
    builds them from main's. None for a PR that leaves config.yaml alone, and for a config that can't be used (the
    preview then has main's list, as the live site does).

    The site's list of days is main's, so without this a day that a PR adds has no page in its preview: the page is
    published, but nothing leads to it.
    """
    if not preview.get("config"):
        return None
    from .. import chapters as site_chapters

    try:
        text = fetch_text(preview["pr"], CONFIG_PATH)
    except (Http404, requests.RequestException) as e:
        logger.warning("Preview: PR #%s lists a config.yaml that can't be read: %s", preview["pr"], e)
        return None
    key = hashlib.sha256(text.encode()).hexdigest()
    with _configs_lock:
        if key in _configs:
            return _configs[key]
    try:
        if len(text) > _MAX_CONFIG_CHARS:
            raise ValueError("too long")
        built = site_chapters.chapters_from_config(yaml.safe_load(text))
        # It is a PR author's file: check what the pages rely on, rather than find out while rendering one
        for chapter in built.values():
            for section in chapter["sections"]:
                if not isinstance(section.get("id"), str):
                    raise ValueError("a section without an id")
    except Exception as e:  # noqa: BLE001 (anything a malformed file can raise)
        logger.warning("Preview: PR #%s has a config.yaml that can't be used (%s); showing main's list", preview["pr"], e)
        built = None
    with _configs_lock:
        _configs[key] = built
        while len(_configs) > 50:
            del _configs[next(iter(_configs))]
    return built


def all_chapters(preview: dict) -> list[dict]:
    """As pages.chapters.get_all_chapters, for a preview."""
    from .. import chapters as site_chapters

    own = chapters(preview)
    return _site().get_all_chapters() if own is None else site_chapters.chapter_list(own)


def get_chapter(preview: dict, chapter_id: str) -> dict | None:
    """As pages.chapters.get_chapter, for a preview."""
    own = chapters(preview)
    if own is None:
        return _site().get_chapter(chapter_id)
    chapter = own.get(chapter_id)
    return None if chapter is None else {**chapter, "sections": [dict(s) for s in chapter["sections"]]}


def get_section(preview: dict, chapter_id: str, section_id: str) -> dict | None:
    """As pages.chapters.get_section, for a preview."""
    own = chapters(preview)
    if own is None:
        return _site().get_section(chapter_id, section_id)
    chapter = get_chapter(preview, chapter_id)
    return next((s for s in chapter["sections"] if s["id"] == section_id), None) if chapter else None


# A link that opens one of the content repo's notebooks in Colab:
# .../github/<owner>/<repo>/blob/<branch>/<path>.ipynb, with an optional ?t=
# cache-buster. Group 1 is the notebook's path in the repo.
_COLAB_LINK_RE = re.compile(
    r"https://colab\.research\.google\.com/github/[^/\s]+/[^/\s]+/blob/[^/\s]+/"
    r"([^\s()?#\"'<>]+\.ipynb)(?:\?t=\w+)?"
)


def colab_links(text: str, preview: dict) -> str:
    """
    Point a page's Colab links at the PR's copy of each notebook the PR
    regenerated (the manifest's `notebooks`), which lives next to the pages on
    the `pr-preview` branch. Links to any other notebook are left alone.
    """
    if not preview["notebooks"]:
        return text
    owner = os.environ.get("GH_OWNER", "ARENA-education")
    repo = os.environ.get("GH_REPO", "ARENA_materials")
    branch = os.environ.get("PR_PREVIEW_BRANCH", "pr-preview")
    # Colab caches notebooks by URL; the PR's head commit makes each push a new one.
    suffix = f"?t={preview['head_sha'][:7]}" if re.fullmatch(r"[0-9a-f]{7,40}", preview["head_sha"]) else ""

    def repoint(match: re.Match) -> str:
        if unquote(match.group(1)) not in preview["notebooks"]:
            return match.group(0)
        return (
            f"https://colab.research.google.com/github/{owner}/{repo}/blob/{branch}"
            f"/pr-{preview['pr']}/{match.group(1)}{suffix}"
        )

    return _COLAB_LINK_RE.sub(repoint, text)


def fetch_content(md_path: str, preview: dict) -> str:
    """
    A page's markdown in a PR preview: the preview's copy if the PR regenerated the page; every other page is the
    same as on main. Either way, Colab links to notebooks the PR regenerated open the PR's copy.
    """
    site = _site()
    if md_path in preview["pages"]:
        text = fetch_text(preview["pr"], md_path)
    else:
        text = site._fetch_content(md_path)
    return colab_links(text, preview)


def mark_changed_subsections(subsections: list[dict], section: dict, preview: dict | None) -> list[dict]:
    """
    In a PR preview, flag each subsection whose rendered HTML differs from
    main's (`changed`), so the sidebar can tint it, and keep the links to the
    course's other pages in the preview. Main's text gets the same Colab-link
    rewrite and requirements card first, so only the PR's own edits count. A
    section the PR did not regenerate is unchanged throughout; a subsection
    main lacks is changed, and a part only main has is listed at the end, with
    a note instead of its text. Returns copies: `subsections` may be the render
    cache's own list.
    """
    if preview is None:
        return subsections

    def shown(s: dict, **more) -> dict:
        # (in the HTML: with other Markdown than main's, a page the PR leaves alone would be rendered again for each preview)
        live, here = 'href="https://learn.arena.education/chapter', f'href="{preview["base_path"]}/chapter'
        return {**s, **more, "html": s["html"].replace(live, here)}

    if section.get("path") not in preview["pages"]:
        return [shown(s) for s in subsections]
    site = _site()
    try:
        text = colab_links(site._fetch_content(section["path"]), preview)
        main = site._parse_subsections(site._inject_requirements(text, section.get("number")))
    except (Http404, requests.RequestException) as e:
        logger.warning("Preview: could not load main's '%s' to compare: %s", section["path"], e)
        main = []
    main_html = {s["id"]: comparable(s["html"]) for s in main}
    # Nothing else in a preview would say that a part is gone, and "diff vs main" can show it only if it is listed
    ids = {s["id"] for s in subsections}
    note = ("<p>Main has this part and this pull request doesn't: it was taken out, or its title was changed. "
            "(<strong>diff vs main</strong> shows it.)</p>")
    gone = [{**s, "title": f"{s['title']} (only on main)", "html": note, "headers": [], "changed": True}
            for s in main if s["id"] not in ids]
    return [shown(s, changed=main_html.get(s["id"]) != comparable(s["html"])) for s in subsections] + gone


def strip_source_markers(html_text: str) -> str:
    return re.sub(r"\n*" + MARKER_RE.pattern + r"\n*", "\n", html_text)


def comparable(html_text: str) -> str:
    """A subsection's HTML as compared with main's: without the preview's source-map markers (MARKER_RE), and with
    runs of whitespace as one space, since taking a marker out can leave a different number of newlines."""
    return re.sub(r"\s+", " ", strip_source_markers(html_text)).strip()


_checked: dict[str, list[dict]] = {}  # sha256 of a page and its marked copy -> subsections (see parse_subsections)
_checked_lock = threading.Lock()


def parse_subsections(text: str, section: dict, preview: dict, prepare=lambda text: text) -> list[dict]:
    """
    A preview page's subsections, rendered: with source-map markers in them wherever that changes nothing.

    `text` is the page as the PR makes it, and that is what a preview shows. For comments and edits (review.py) the
    content repo also publishes the page with a marker before each block, as <page>.srcmap.md. Its converter keeps
    markers out of places where an HTML comment would change the rendering, but it reads markdown with another
    parser than this site's, so its word isn't taken for it: each subsection of the marked copy is used only if it
    renders exactly as the page's own does, markers aside. One that doesn't is shown as the page has it, and just
    has nothing to comment on. `prepare` is what the site does to a page's text before rendering it.
    """
    site = _site()
    plain = site._parse_subsections(text)
    path = section.get("path") or ""
    if path not in preview.get("source_maps", []) or not path.endswith(".md"):
        return plain
    try:
        marked_text = prepare(colab_links(fetch_text(preview["pr"], path[:-3] + ".srcmap.md"), preview))
    except (Http404, requests.RequestException) as e:
        logger.warning("Preview: no source map for '%s': %s", path, e)
        return plain
    key = hashlib.sha256("\0".join((site._RENDER_VERSION, text, marked_text)).encode()).hexdigest()
    with _checked_lock:
        if key in _checked:
            return _checked[key]
    marked = {s["id"]: s for s in site._parse_subsections(marked_text)}
    checked = []
    for subsection in plain:
        twin = marked.get(subsection["id"])
        if twin is not None and comparable(twin["html"]) == comparable(subsection["html"]):
            checked.append({**subsection, "html": twin["html"]})
        else:
            logger.warning("Preview: the source map of '%s' renders '%s' differently; shown without it", path, subsection["id"])
            checked.append(subsection)
    with _checked_lock:
        _checked[key] = checked
        while len(_checked) > 50:
            del _checked[next(iter(_checked))]
    return checked


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]+", text.lower()))


ALIKE = 0.3  # the share of words two blocks must have in common for one to be taken for what the other became


def heading_above(lines: list[str], start: int) -> str:
    """The heading that line `start` is under. Two exercises' difficulty boxes are the same text: it tells them apart."""
    return next((l for l in reversed(lines[: start - 1]) if l.startswith("##")), "")


def page_of(preview: dict, master: str, line: int, digest: str | None = None, original: str | None = None,
            under: str | None = None) -> dict | None:
    """
    Where in a preview an edit or comment of a review belongs: {"url", "title", "exact", "start", "end", "by",
    "score"}, or None if no page of the preview is built from that master file. A page of a day is one of its
    subsections, and a page in the browser holds only its own blocks, so this is what can tell that an edit is on
    another page, or which of two parts that look alike is the edit's.

    `line` is where its block started when it was made, `digest` that block's hash and `original` its text (what
    review.js keeps in a draft). The pull request can have been pushed to since, so the block is looked for by what
    it was, and by its line only when that fails; if it is one of several copies, under the heading it was `under`,
    unless that is gone. `by` says how it was found:
      same  the block is there, unchanged: on that line, or once elsewhere ("exact" is then true)
      like  it was changed, or there are several copies of it: the block that shares most words with it ("score"),
            the nearest one if several do equally
      near  nothing is like it (or it isn't known what it was): the block on that line, or the nearest to it
    "exact" is also true for "near" when the block holds the line.

    Read from the pages' source maps each time (a preview can be rebuilt, on a newer main, for the same commit of the
    pull request). If one can't be read and the block isn't in the others, that is the error raised: not "no page".
    """
    site = _site()
    blocks, unread = [], None
    for chapter in all_chapters(preview):
        for section in chapter["sections"]:
            page = section.get("path") or ""
            if page not in preview.get("source_maps", []) or not page.endswith(".md"):
                continue
            try:
                marked = fetch_text(preview["pr"], page[:-3] + ".srcmap.md")
            except (Http404, requests.RequestException) as e:
                logger.warning("Preview: no source map for '%s': %s", page, e)
                unread = e
                continue
            if master not in marked:
                continue
            for index, part in enumerate(marked.split(site.SUBSECTION_DELIMITER)):
                part = part.strip()
                if not part:
                    continue
                title = site._extract_title_from_markdown(part)
                where = {
                    "url": f"{preview['base_path']}/{chapter['id']}/{section['id']}/{site._subsection_id(index, title)}/",
                    "title": f"{section.get('title', section['id'])}: {'Introduction' if index == 0 else title}",
                }
                blocks += [(int(m["start"]), int(m["end"]), m["hash"], where)
                           for m in MARKER_PARTS_RE.finditer(part) if m["path"] == master]

    def distance(block) -> int:
        return 0 if block[0] <= line <= block[1] else min(abs(line - block[0]), abs(line - block[1]))

    def found(block, by: str, score: float) -> dict:
        exact = by == "same" or (by == "near" and distance(block) == 0)
        return {**block[3], "exact": exact, "start": block[0], "end": block[1], "by": by, "score": round(score, 3)}

    lines = fetch_text(preview["pr"], master).splitlines() if under else []
    if under in lines:
        blocks = [b for b in blocks if heading_above(lines, b[0]) == under]
    same = [b for b in blocks if digest and b[2] == digest]
    here = next((b for b in same if b[0] == line), None)
    if here or len(same) == 1:
        return found(here or same[0], "same", 1)
    if unread is not None and (digest or original is not None or not blocks):
        raise unread
    if not blocks:
        return None
    if same:
        return found(min(same, key=distance), "like", 1)
    if original is not None and original.strip():
        lines, text = fetch_text(preview["pr"], master).splitlines(), original.split("\n")
        at = [i + 1 for i in range(len(lines) - len(text) + 1) if lines[i] == text[0] and lines[i : i + len(text)] == text]
        holding = [b for i in at for b in blocks if b[0] <= i <= b[1]]
        if len(at) == 1 and holding:
            return found(holding[0], "same", 1)
        if holding:
            return found(min(holding, key=distance), "like", 1)
        was = _words(original)
        if was:
            scored = []
            for block in blocks:
                now = _words("\n".join(lines[block[0] - 1 : block[1]]))
                scored.append((len(was & now) / len(was | now), -distance(block), block))
            score, _, block = max(scored, key=lambda s: s[:2])
            if score > ALIKE:
                return found(block, "like", score)
    return found(min(blocks, key=distance), "near", 0)


@require_safe
@cache_control(public=True, max_age=300)
def preview_index(request, pr: int):
    """Landing page of a PR preview: links to the pages the PR changes."""
    site = _site()
    preview = get_preview(pr)
    changed = []
    for chapter in all_chapters(preview):
        for section in chapter["sections"]:
            if section.get("path") in preview["pages"]:
                changed.append({"chapter": chapter, "section": section})
    context = site._get_context_base(preview, request)
    context["changed_sections"] = changed
    placed = {c["section"]["path"] for c in changed}
    context["unplaced"] = [page.rsplit("/", 1)[-1] for page in preview["pages"] if page not in placed]
    return render(request, "previews/preview_index.html", context)
