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
from urllib.parse import unquote

import requests
import yaml
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_safe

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
        base = f"https://raw.githubusercontent.com/{owner}/{repo}/refs/heads/{branch}"
    return f"{base.rstrip('/')}/pr-{pr}/{path}"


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
    main's (`changed`), so the sidebar can tint it. Main's text gets the same
    Colab-link rewrite first, so only the PR's own edits count. A section the
    PR did not regenerate is unchanged throughout; a subsection main lacks is
    changed. Returns copies: `subsections` may be the render cache's own list.
    """
    if preview is None or section.get("path") not in preview["pages"]:
        return subsections
    site = _site()
    try:
        main = site._parse_subsections(colab_links(site._fetch_content(section["path"]), preview))
    except (Http404, requests.RequestException) as e:
        logger.warning("Preview: could not load main's '%s' to compare: %s", section["path"], e)
        main = []
    main_html = {s["id"]: comparable(s["html"]) for s in main}
    return [{**s, "changed": main_html.get(s["id"]) != comparable(s["html"])} for s in subsections]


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


_pages_of: dict[tuple, list] = {}  # (pr, head, master) -> the blocks of that master the preview's pages show
_pages_lock = threading.Lock()


def page_of(preview: dict, master: str, line: int) -> dict | None:
    """
    The page of a preview that shows a line of one of its master files: {"url", "title", "exact"}, or None if no
    page of the preview is built from that file. For "go to this edit" from another page of the preview: a review
    is of the whole pull request, and its edits are listed on every page.

    Read from the pages' source maps (<page>.srcmap.md: a marker before each block, saying which lines of which
    master it came from). A page is its subsections, each with an address of its own, so the answer is the
    subsection with the block that holds the line; or, for a line no block holds (the pull request has moved on
    since the edit was made), the nearest block of that file, and "exact" is false.
    """
    site = _site()
    key = (preview["pr"], preview.get("head_sha"), master)
    with _pages_lock:
        blocks = _pages_of.get(key)
    if blocks is None:
        blocks = []
        for chapter in all_chapters(preview):
            for section in chapter["sections"]:
                page = section.get("path") or ""
                if page not in preview.get("source_maps", []) or not page.endswith(".md"):
                    continue
                try:
                    marked = fetch_text(preview["pr"], page[:-3] + ".srcmap.md")
                except (Http404, requests.RequestException) as e:
                    logger.warning("Preview: no source map for '%s': %s", page, e)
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
                    blocks += [(int(m["start"]), int(m["end"]), where) for m in MARKER_PARTS_RE.finditer(part) if m["path"] == master]
        with _pages_lock:
            _pages_of[key] = blocks
            while len(_pages_of) > 200:
                del _pages_of[next(iter(_pages_of))]
    if not blocks:
        return None
    start, end, where = min(blocks, key=lambda b: 0 if b[0] <= line <= b[1] else min(abs(line - b[0]), abs(line - b[1])))
    return {**where, "exact": start <= line <= end}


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
    return render(request, "previews/preview_index.html", context)
