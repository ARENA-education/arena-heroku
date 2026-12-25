import hashlib
import html
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
import zipfile
from itertools import groupby
from pathlib import Path
from urllib.parse import unquote

import markdown as md
import requests
from django.http import FileResponse, Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import cache_control
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_safe
from markdown.blockprocessors import BlockProcessor
from markdown.extensions import Extension
from markdown.extensions.fenced_code import FencedBlockPreprocessor
from markdown.preprocessors import Preprocessor
from openai import OpenAI

from .build_info import get_build_info
from .chapters import get_all_chapters, get_chapter, get_section
from .github_cache import fetch_github_text
from .previews import preview as previews
from .previews import review

logger = logging.getLogger(__name__)

# Directory for local content files (group overview pages)
CONTENT_DIR = Path(__file__).parent / "content"

# Local ARENA_materials repo paths (for development) - same layout as chapters.py.
# ARENA_MATERIALS_DIR (if set) points at a checkout anywhere on disk and wins;
# otherwise an ARENA_materials/ directory next to this repo is used.
LOCAL_ARENA_PATHS = [
    *([Path(os.environ["ARENA_MATERIALS_DIR"]).expanduser()] if os.environ.get("ARENA_MATERIALS_DIR") else []),
    Path(__file__).parent.parent.parent.parent / "ARENA_materials",
    Path(__file__).parent.parent.parent / "ARENA_materials",
]

# Delimiter for sub-sections within a markdown file
SUBSECTION_DELIMITER = "=== NEW CHAPTER ==="

# Bump this string whenever _render_markdown logic changes so that cached
# entries from a previous code version are automatically invalidated.
_RENDER_VERSION = "2026-12-25-v14-lazy-media-and-what-is-code"

# Render cache: sha256(version + raw_text) -> parsed subsections list. Bounded:
# every edit to a page (and every PR preview) adds a new key, and nothing else
# ever removes the old ones. Oldest-inserted entries are evicted first.
_RENDER_CACHE_MAX_ENTRIES = 100  # ~0.4 MB of HTML each; the live site uses ~45
_render_cache: dict[str, list[dict]] = {}
_render_lock = threading.Lock()
_rendering = threading.Lock()  # one page at a time: threads that all render the same new page only slow each other down


def invalidate_render_cache() -> None:
    """Clear the rendered subsections cache."""
    with _render_lock:
        _render_cache.clear()


def _raw_url(md_path: str) -> str:
    """Construct GitHub raw content URL for a markdown file."""
    owner = os.environ.get("GH_OWNER", "ARENA-education")
    # repo = os.environ.get("GH_REPO", "ARENA_materials")
    repo = os.environ.get("GH_REPO", "ARENA_materials")
    branch = os.environ.get("GH_BRANCH", "main")
    return f"https://raw.githubusercontent.com/{owner}/{repo}/refs/heads/{branch}/{md_path}"


def _try_read_local_arena(md_path: str) -> str | None:
    """Try to read a file from the local ARENA_materials directory (for development)."""
    for base in LOCAL_ARENA_PATHS:
        filepath = base / md_path
        # Never read outside the checkout (md_path can come from /api/raw/<path>)
        if not filepath.resolve().is_relative_to(base.resolve()):
            continue
        if filepath.is_file():
            logger.info("Reading from local ARENA_materials: %s", filepath)
            return filepath.read_text(encoding="utf-8")
    return None


def _fetch_text(url: str) -> str:
    """Fetch text content from a GitHub raw URL (with ETag caching)."""
    if ".." in unquote(url):  # none of our files has such a path
        raise Http404(f"Content not found: {url}")
    try:
        return fetch_github_text(url)
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 404:
            raise Http404(f"Content not found: {url}") from exc
        raise


def _fetch_content(md_path: str, preview: dict | None = None) -> str:
    """
    Fetch content for a file path: local ARENA_materials first, then GitHub. In a PR preview (previews/preview.py),
    the pages the PR regenerated come from the preview.
    """
    if preview is not None:
        return previews.fetch_content(md_path, preview)
    local = _try_read_local_arena(md_path)
    if local is not None:
        return local
    return _fetch_text(_raw_url(md_path))


def _read_local_content(filename: str) -> str:
    """Read markdown content from local content directory.

    `filename` can come from `local_path` in ARENA_materials' config.yaml, so it is not ours: an absolute path, or one
    with `..` in it, would read any file on this server (`Path(dir) / "/etc/passwd"` is `/etc/passwd`). Only a file
    inside the content directory is served.
    """
    content_dir = CONTENT_DIR.resolve()
    filepath = (content_dir / filename).resolve()
    if not filepath.is_relative_to(content_dir) or not filepath.is_file():
        raise Http404(f"Local content not found: {filename}")
    return filepath.read_text(encoding="utf-8")


def _rating_html(circles: str) -> str:
    """
    A rating such as "🔴🔴⚪⚪⚪", labelled for screen readers ("2 of 5"), which
    would otherwise read out each emoji's name.
    """
    marks = circles.replace(" ", "").replace("\ufe0f", "")
    if not marks or set(marks) - {"🔴", "🔵", "⚪"}:
        return f'<span class="exercise-info-value">{circles}</span>'
    filled = len(marks) - marks.count("⚪")
    return f'<span class="exercise-info-value" role="img" aria-label="{filled} of {len(marks)}">{circles}</span>'


def _preprocess_exercise_blocks(text: str) -> str:
    """
    Pre-process markdown text to transform exercise info blocks.

    These blocks look like:
    > ```yaml
    > Difficulty: 🔴🔴⚪⚪⚪
    > Importance: 🔵🔵🔵⚪⚪
    >
    > You should spend up to 10-15 minutes on this exercise.
    > ```

    We convert them to HTML divs that will pass through markdown rendering.
    """
    # Pattern to match the blockquote with yaml code block containing Difficulty/Importance
    # The > prefix on each line makes this a blockquote, and ```yaml...``` is a code block
    pattern = r">\s*```yaml\n((?:>.*\n)*?)>\s*```"

    def replace_block(match):
        content = match.group(1)
        # Remove the > prefix from each line
        lines = [line.lstrip(">").strip() for line in content.split("\n")]

        difficulty = ""
        importance = ""
        description_lines = []

        for line in lines:
            if line.startswith("Difficulty:"):
                difficulty = line.replace("Difficulty:", "").strip()
            elif line.startswith("Importance:"):
                importance = line.replace("Importance:", "").strip()
            elif line:
                description_lines.append(line)

        description = re.sub(r"`([^`]+)`", r"<code>\1</code>", " ".join(description_lines))

        # Return HTML that will pass through markdown
        html = f"""<div class="exercise-info">
<div class="exercise-info-row">
<span class="exercise-info-label">Difficulty:</span>
{_rating_html(difficulty)}
</div>
<div class="exercise-info-row">
<span class="exercise-info-label">Importance:</span>
{_rating_html(importance)}
</div>
{f'<div class="exercise-info-description">{description}</div>' if description else ""}
</div>"""
        return html

    return re.sub(pattern, replace_block, text, flags=re.MULTILINE)


class _ListInterruptsParagraph(BlockProcessor):
    """
    Let a list start on the line straight after a paragraph, as in CommonMark.

    GitHub, Jupyter and VS Code (where the material is written and previewed)
    render "Some notes:\n* first point" as a paragraph then a list. Python-Markdown
    needs a blank line first, and otherwise folds the items into the paragraph as
    literal text. This runs just before the paragraph processor and splits the
    block at the first list line. Fences, raw HTML and LaTeX are already stashed
    by then, and blocks that start with a list item are taken by the list
    processors, so neither needs handling here.
    """

    # CommonMark: any bullet, but only an ordered list starting at 1 may interrupt a paragraph
    RE = re.compile(r"^ {0,3}(?:[*+-]|1\.) +\S", re.MULTILINE)

    def test(self, parent, block):
        m = self.RE.search(block)
        return m is not None and m.start() > 0

    def run(self, parent, blocks):
        block = blocks.pop(0)
        start = self.RE.search(block).start()
        blocks[:0] = [block[:start].rstrip("\n"), block[start:]]


class _CommonMarkListIndent(Preprocessor):
    """
    Nest lists the way CommonMark does, by re-indenting them to 4 spaces per level.

    CommonMark (GitHub, Jupyter, VS Code) nests a line under a list item when it is
    indented to the item's text: 2 spaces under "- a", 3 under "1. a". Python-Markdown
    needs 4 per level, so it flattens such lists and drops an item's indented
    paragraphs out of the list. This moves the nested items, and the blocks that start
    inside an item after a blank line, to 4 spaces per level. An item's own wrapped
    lines, text outside lists, and indented fences (and the rest of their list) are
    left as they are; unindented fences and raw HTML are already stashed when this runs.
    """

    ITEM = re.compile(r"^ *([*+-]|\d+\.)( +|$)")
    FENCE = re.compile(r"^ *(```|~~~)")
    # Headings, thematic breaks and setext underlines end a list
    BREAK = re.compile(r"^ {0,3}(?:#{1,6}(?: |$)|([*_-])(?: *\1){2,} *$|=+ *$|-+ *$)")
    QUOTE = re.compile(r"^( {0,3})> ?")

    def run(self, lines):
        # The lists inside each block quote first (its text is Markdown of its own), then the others
        out = []
        for quoted, group in groupby(lines, key=lambda line: bool(self.QUOTE.match(line))):
            group = list(group)
            if quoted:
                marker = self.QUOTE.match(group[0]).group(1) + "> "
                group = [marker + line for line in self.run([self.QUOTE.sub("", line) for line in group])]
            out += group
        return self._indent_items(out)

    def _indent_items(self, lines):
        out = []
        items = []  # open items, outermost first: (content column, its new content column)
        shift = None  # how far the lines of the current block inside an item move
        chunk_col = None  # where the current blank-line-separated chunk starts, if 4+ spaces in
        in_fence = False
        prev_blank = True

        for line in lines:
            if in_fence or self.FENCE.match(line):
                # An indented fence, which Python-Markdown doesn't parse as code in a list
                # anyway: leave it, and what follows it, as it is
                in_fence = in_fence != bool(self.FENCE.match(line))
                items, shift, chunk_col, prev_blank = [], None, None, False
                out.append(line)
                continue
            if not line.strip():
                shift, prev_blank = None, True
                out.append(line)
                continue
            indent = len(line) - len(line.lstrip(" "))
            item = self.ITEM.match(line)
            if item and indent >= (items[-1][0] if items else 0) + 4:
                item = None  # indented code (or a wrapped line), not a list item
            if self.BREAK.match(line):
                items, shift = [], None
            elif item:
                while items and indent < items[-1][0]:
                    items.pop()
                marker, gap = item.group(1), len(item.group(2))
                width = len(marker) + (gap if 1 <= gap <= 4 else 1)  # 5+ spaces: the text is indented code
                base = items[-1][1] if items else 0
                if items:  # a top-level item may keep its indent: anything under 4 works
                    line = " " * base + line[indent:]
                items.append((indent + width, base + 4))
                shift = None  # the item's wrapped lines need no indent
            elif shift is not None:
                line = " " * max(0, indent + shift) + line[indent:]  # the rest of a block inside an item
            elif not prev_blank:
                pass  # a wrapped line of an item, which needs no indent
            elif items and indent >= items[0][0]:  # a block inside an item, after a blank line
                while indent < items[-1][0]:
                    items.pop()
                shift = items[-1][1] - items[-1][0]
                line = " " * (indent + shift) + line[indent:]
            else:
                items = []  # unindented text after a blank line ends the list
            col = len(line) - len(line.lstrip(" "))
            if item and chunk_col is not None and col < chunk_col:
                # Python-Markdown reads a chunk that starts 4+ spaces in as the previous item's
                # content, so an item less indented than that must start a new chunk
                out.append("")
                prev_blank = True
            if prev_blank:
                chunk_col = col if col >= 4 else None
            out.append(line)
            prev_blank = False
        return out


class _CommonMarkListsExtension(Extension):
    def extendMarkdown(self, md_instance):
        # Priority 11: just above "paragraph" (10), below every other block processor
        md_instance.parser.blockprocessors.register(
            _ListInterruptsParagraph(md_instance.parser), "list_interrupts_paragraph", 11
        )
        # Priority 15: after fenced code (25) and raw HTML (20) are stashed
        md_instance.preprocessors.register(_CommonMarkListIndent(md_instance), "commonmark_list_indent", 15)


def _protect_latex(text: str) -> tuple[str, dict]:
    """
    Protect LaTeX blocks from markdown processing by replacing with placeholders.
    Returns the modified text and a dict mapping placeholders to original LaTeX.

    A placeholder is a hash of its LaTeX, not a random token: one inside a
    heading ends up in that heading's anchor id (the toc extension slugifies
    the text before the LaTeX is restored), so a random one would change the
    id on every render, breaking deep links and making identical pages render
    differently (PR previews compare main's render with the PR's).

    The LaTeX is HTML-escaped when it is put back, so `<`, `>` and `&` reach the
    page as text: unescaped, `x_{<t}` makes the browser start an HTML tag at `<t`,
    which swallows the rest of the formula and the text after it. KaTeX reads the
    page's text, so it still sees the original `<`.
    """
    placeholders = {}

    # Protect display math blocks ($$...$$) - these may span multiple lines
    def replace_display(match):
        placeholder = f"LATEXDISPLAY{hashlib.sha256(match.group(0).encode()).hexdigest()[:32]}ENDLATEX"
        # Wrap in a div with class for proper styling
        content = html.escape(match.group(1), quote=False)
        placeholders[placeholder] = f'<div class="katex-display-wrapper">$${content}$$</div>'
        return placeholder

    text = re.sub(r"\$\$([\s\S]*?)\$\$", replace_display, text)

    # Protect inline math ($...$) - but not $$ which we already handled
    def replace_inline(match):
        placeholder = f"LATEXINLINE{hashlib.sha256(match.group(0).encode()).hexdigest()[:32]}ENDLATEX"
        content = html.escape(match.group(1), quote=False)
        placeholders[placeholder] = f"${content}$"
        return placeholder

    # Match $ ... $ but not $$ and not escaped \$ (a price, see _show_escaped_dollars)
    text = re.sub(r"(?<![\$\\])\$(?!\$)((?:\\.|[^\$\n\\])+?)\$(?!\$)", replace_inline, text)

    return text, placeholders


_LATEX_PLACEHOLDER = re.compile(r"LATEX(?:DISPLAY|INLINE)[0-9a-f]{32}ENDLATEX")
# A <details> placeholder on its own line comes back wrapped in <p>, which is dropped.
_DETAILS_PLACEHOLDER = re.compile(r"<p>(DETAILSBLOCK[0-9a-f]{32}END)</p>|(DETAILSBLOCK[0-9a-f]{32}END)")


def _restore_latex(html_text: str, placeholders: dict) -> str:
    """Restore LaTeX blocks from placeholders (one pass, so linear in the page size)."""
    return _LATEX_PLACEHOLDER.sub(lambda m: placeholders.get(m.group(0), m.group(0)), html_text)


# An escaped \$ in the text of the page (group 2). Code and tags match first, so they are skipped.
_ESCAPED_DOLLAR = re.compile(r"<(pre|code|script|style)\b.*?</\1>|<[^>]*>|(\\\$)", re.DOTALL | re.IGNORECASE)


def _show_escaped_dollars(html_text: str) -> str:
    """
    The course writes a price as \\$5, because a notebook reads two bare $ in one paragraph as maths. Show it as $5.

    KaTeX's auto-render would also read two bare $ in one text node as maths, so each $ gets its own element.
    """
    return _ESCAPED_DOLLAR.sub(lambda m: "<span>&#36;</span>" if m.group(2) else m.group(0), html_text)


def _restore_details(html_text: str, placeholders: dict) -> str:
    """Restore pre-rendered <details> blocks from placeholders (one pass)."""

    def fill(m: re.Match) -> str:
        return placeholders.get(m.group(1) or m.group(2), m.group(0))

    return _DETAILS_PLACEHOLDER.sub(fill, html_text)


_MEDIA_TAG = re.compile(r"""<(img|iframe)\b((?:"[^"]*"|'[^']*'|[^'">])*)>""", re.IGNORECASE)
_HTML_TAG = re.compile(r"<[^>]+>")
_SRC_HOST = re.compile(r"""(?:^|\s)src\s*=\s*["']?https?://(?:www\.)?([^/"'\s>]+)""", re.IGNORECASE)
# An image with less text than this before it is probably on the first screen, so it
# loads eagerly: a lesson opens with its title, the Colab links and a short intro,
# then its header image, about 470 characters in.
_FIRST_SCREEN_TEXT = 600


def _has_attr(attrs: str, name: str) -> bool:
    return re.search(rf"(?:^|\s){name}\s*=", attrs, re.IGNORECASE) is not None


def _lazy_load_media(html_text: str) -> str:
    """
    Let the browser fetch images and iframes only as they near the screen, decode
    images off the main thread, and give each iframe a title for screen readers.
    Attributes the material already sets are kept.
    """
    first_img = re.search(r"<img\b", html_text, re.IGNORECASE)
    eager_at = first_img.start() if first_img else -1
    if first_img and len(_HTML_TAG.sub("", html_text[:eager_at])) >= _FIRST_SCREEN_TEXT:
        eager_at = -1

    def add_attrs(m: re.Match) -> str:
        tag, attrs = m.group(1).lower(), m.group(2).rstrip()
        close = " /" if re.search(r"""(?:^|[\s"'])/$""", attrs) else ""  # not the end of an unquoted URL
        attrs = attrs.removesuffix("/").rstrip() if close else attrs
        if not _has_attr(attrs, "loading") and m.start() != eager_at:
            attrs += ' loading="lazy"'
        if tag == "img" and not _has_attr(attrs, "decoding"):
            attrs += ' decoding="async"'
        if tag == "iframe" and not _has_attr(attrs, "title"):
            host = _SRC_HOST.search(attrs)
            attrs += f' title="Embedded page from {html.escape(host.group(1))}"' if host else ' title="Embedded page"'
        return f"<{m.group(1)}{attrs}{close}>"

    return _MEDIA_TAG.sub(add_attrs, html_text)


_DETAILS_TAG = re.compile(r"<(/?)details\b[^>]*>", re.IGNORECASE)


def _top_level_details_spans(text: str) -> list[tuple[int, int]]:
    """
    (start, end) of each outermost <details>...</details> block in `text`.

    Each </details> is paired with the most recent unpaired <details>, so a
    dropdown inside another dropdown stays part of its parent (a non-greedy
    regex would end the parent at the inner dropdown's </details>). A <details>
    that is never closed runs to the end of `text`, as it would in the browser.
    A stray </details> is ignored.
    """
    text = FencedBlockPreprocessor.FENCED_BLOCK_RE.sub(lambda m: " " * len(m.group(0)), text)  # a tag inside a code block is code
    pairs, open_starts = [], []
    for m in _DETAILS_TAG.finditer(text):
        if not m.group(1):  # <details ...>
            open_starts.append(m.start())
        elif open_starts:  # </details>
            pairs.append((open_starts.pop(), m.end()))
    pairs += [(start, len(text)) for start in open_starts]  # never closed
    spans = []
    for start, end in sorted(pairs):
        if not spans or start >= spans[-1][1]:  # not inside the previous outermost block
            spans.append((start, end))
    return spans


def _preprocess_details_blocks(text: str) -> tuple[str, dict]:
    """
    Pre-render <details> block content before the main markdown call.

    The main md.markdown() call does not process markdown inside raw HTML blocks
    (like <details>). This function extracts each <details> block, renders its
    content using md.markdown() (so code blocks get proper Pygments highlighting
    and no italic/bold is accidentally applied inside code), and replaces the
    block with a placeholder. The rendered HTML is restored after the main call.

    Dropdowns nested inside a dropdown are handled recursively: each block's
    content is pre-processed the same way before it is rendered.

    Returns (modified_text, placeholders_dict).
    """
    placeholders: dict[str, str] = {}

    def render_block(full_match: str) -> str:
        opening_tag = _DETAILS_TAG.match(full_match).group(0)  # e.g. "<details>" or "<details open>"
        summary_match = re.search(r"<summary[^>]*>(.*?)</summary>", full_match, re.DOTALL)
        if not summary_match:
            return full_match

        summary_tag = summary_match.group(0)
        content_start = full_match.find("</summary>") + len("</summary>")
        closed = re.search(r"</details>\s*$", full_match, re.IGNORECASE)
        content_end = closed.start() if closed else len(full_match)  # an unclosed block runs to the end

        content = full_match[content_start:content_end].strip()

        # Handle blockquotes inside details
        content = content.replace("<blockquote>", '<blockquote markdown="1">')

        # Render any dropdowns nested in this one first (they'd be raw HTML to the
        # md.markdown() call below, so the markdown inside them would not render)
        content, nested = _preprocess_details_blocks(content)

        # Render the content with markdown (same extensions minus toc, since
        # headers inside <details> shouldn't appear in the page-level TOC)
        rendered_content = md.markdown(
            content,
            extensions=["codehilite", "fenced_code", "tables", "md_in_html", "sane_lists", _CommonMarkListsExtension()],
            extension_configs={
                "codehilite": {
                    "css_class": "codehilite",
                    "guess_lang": True,
                    "linenums": False,
                    "use_pygments": True,
                },
            },
        )

        rendered_content = _restore_details(rendered_content, nested)

        details_html = f"{opening_tag}\n{summary_tag}\n{rendered_content}\n</details>"
        placeholder = f"DETAILSBLOCK{uuid.uuid4().hex}END"
        placeholders[placeholder] = details_html
        return placeholder

    pieces, last = [], 0
    for start, end in _top_level_details_spans(text):
        pieces += [text[last:start], render_block(text[start:end])]
        last = end
    pieces.append(text[last:])
    return "".join(pieces), placeholders


def _render_markdown(text: str) -> str:
    """Convert markdown text to HTML."""
    # Normalize line endings (some GitHub files use CRLF)
    text = text.replace("\r\n", "\n")

    # Pre-process to handle exercise info blocks
    text = _preprocess_exercise_blocks(text)

    # Enable markdown processing inside HTML blockquotes
    text = text.replace("<blockquote>", '<blockquote markdown="1">')

    # Protect LaTeX blocks from markdown processing
    text, latex_placeholders = _protect_latex(text)

    # Pre-render <details> block content BEFORE the main markdown call.
    # This ensures code blocks inside dropdowns are syntax-highlighted by
    # Pygments (so * operators stay as <span> tags) rather than being passed
    # through the post-hoc italic/bold regex, which could misinterpret them.
    text, details_placeholders = _preprocess_details_blocks(text)

    # Configure markdown with proper syntax highlighting
    # Note: codehilite must come BEFORE fenced_code for proper integration
    rendered = md.markdown(
        text,
        extensions=[
            "codehilite",
            "fenced_code",
            "tables",
            "toc",
            "md_in_html",
            "sane_lists",
            _CommonMarkListsExtension(),
        ],
        extension_configs={
            "codehilite": {
                "css_class": "codehilite",
                "guess_lang": True,
                "linenums": False,
                "use_pygments": True,
            },
        },
    )

    # Restore <details> blocks (before LaTeX so LaTeX inside details is restored too)
    rendered = _restore_details(rendered, details_placeholders)

    # Before the LaTeX is restored: in there, \$ is for KaTeX
    rendered = _show_escaped_dollars(rendered)

    # Restore LaTeX blocks
    rendered = _restore_latex(rendered, latex_placeholders)

    return _lazy_load_media(_mark_output_that_wraps(rendered))


# A box of a cell's output is a <pre> written into the page's markdown (a rich-text export of what the cell printed),
# and nearly every one is styled never to wrap: right for a table, whose columns a wrapped line would break, and
# wrong for a paragraph a model wrote, which then runs off the side of the page on one line. Which it is can be told
# from what is in it.
_PRE_RE = re.compile(r"<pre\b([^>]*)>(.*?)</pre>", re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_DRAWN_RE = re.compile(r"[\u2500-\u259f\u2800-\u28ff]")  # box-drawing and block characters, braille (plots)
_COLUMNS_RE = re.compile(r"\S(?: {3,}|\t)\S")  # text, a gap, more text: a column


def _is_laid_out(text: str) -> bool:
    """Whether a box of output is laid out by its spacing (a table, columns, a drawing), so that a wrapped line
    would spoil it."""
    if _DRAWN_RE.search(text):
        return True
    return sum(1 for line in text.split("\n") if _COLUMNS_RE.search(line)) >= 2


def _mark_output_that_wraps(rendered: str) -> str:
    """Give `class="pre-wraps"` to each box of output whose long lines can wrap (style.css wraps those, unless the
    reader has asked for every box to scroll). Code is left alone: its boxes are Pygments', with a <code> in them."""

    def mark(match: re.Match) -> str:
        attrs, inner = match.group(1), match.group(2)
        if "<code" in inner or "pre-wraps" in attrs or _is_laid_out(html.unescape(_TAG_RE.sub("", inner))):
            return match.group(0)
        with_class = re.sub(r'\bclass="', 'class="pre-wraps ', attrs, count=1) if 'class="' in attrs else attrs + ' class="pre-wraps"'
        return f"<pre{with_class}>{inner}</pre>"

    return _PRE_RE.sub(mark, rendered)


def _extract_title_from_markdown(text: str) -> str:
    """Extract the first h1 title from markdown text."""
    match = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
    if match:
        return match.group(1).replace("`", "").strip()
    return "Untitled"


def _extract_headers_from_html(html_content: str) -> list[dict]:
    """Extract headers from rendered HTML for table of contents."""
    headers = []
    # Match h1-h4 headers with their id attributes
    pattern = r'<h([1-4])[^>]*id="([^"]*)"[^>]*>(.+?)</h\1>'
    for match in re.finditer(pattern, html_content, re.DOTALL):
        level = int(match.group(1))
        header_id = match.group(2)
        # Strip HTML tags from title and decode HTML entities
        title = re.sub(r"<[^>]+>", "", match.group(3)).strip()
        title = html.unescape(title)  # Decode &amp; -> &, etc.
        headers.append(
            {
                "level": level,
                "id": header_id,
                "title": title,
            }
        )
    return headers


def _slugify(text: str) -> str:
    """Create a URL-safe slug from text."""
    # Remove emoji and special characters, lowercase, replace spaces with hyphens
    slug = re.sub(r"[^\w\s-]", "", text.lower())
    slug = re.sub(r"[-\s]+", "-", slug).strip("-")
    return slug


def _subsection_id(index: int, title: str) -> str:
    """The id of a page's subsection, as its address has it: "intro" for the first part of the page, and for the
    others their title as a slug. `index` counts the parts between === NEW CHAPTER === lines, empty ones too."""
    return "intro" if index == 0 else (_slugify(title) or f"section-{index}")


def _parse_subsections(markdown_text: str) -> list[dict]:
    """
    Parse a markdown file into sub-sections based on the === NEW CHAPTER === delimiter.
    Returns a list of dicts with id, title, markdown, and html for each sub-section.

    Results are cached by sha256(markdown_text) since the render pipeline is
    deterministic — identical input always produces identical output.
    """
    cache_key = hashlib.sha256((_RENDER_VERSION + markdown_text).encode()).hexdigest()

    with _render_lock:
        cached = _render_cache.get(cache_key)
    if cached is not None:
        return cached
    with _rendering:
        with _render_lock:
            cached = _render_cache.get(cache_key)  # another thread may just have done it
        return cached if cached is not None else _render_subsections(cache_key, markdown_text)


def _render_subsections(cache_key: str, markdown_text: str) -> list[dict]:
    parts = markdown_text.split(SUBSECTION_DELIMITER)
    subsections = []

    for i, part in enumerate(parts):
        part = part.strip()
        if not part:
            continue

        title = _extract_title_from_markdown(part)
        rendered_html = _render_markdown(part)
        headers = _extract_headers_from_html(rendered_html)

        slug = _subsection_id(i, title)
        display_title = "Introduction" if i == 0 else title  # Always show "Introduction" for first subsection

        subsections.append(
            {
                "index": i,
                "id": slug,
                "title": display_title,
                "html": rendered_html,
                "headers": headers,
            }
        )

    with _render_lock:
        _render_cache[cache_key] = subsections
        while len(_render_cache) > _RENDER_CACHE_MAX_ENTRIES:
            del _render_cache[next(iter(_render_cache))]

    return subsections


def _json_for_script(value) -> str:
    """
    JSON for embedding in a <script> element (the templates mark it |safe).
    Escapes <, > and & so text in the data, e.g. a page whose HTML contains
    "</script>" or "<!--", cannot end the script element or change how the
    browser parses it (what Django's json_script filter does).
    """
    return json.dumps(value).replace("<", "\\u003C").replace(">", "\\u003E").replace("&", "\\u0026")


def _get_context_base(preview: dict | None = None, request=None) -> dict:
    """Get base context with chapters list (plus the PR preview, if in one)."""
    context = {
        # (a preview of a PR that changes config.yaml has that PR's list of chapters and days)
        "chapters": get_all_chapters() if preview is None else previews.all_chapters(preview),
        "render_version": _RENDER_VERSION,
    }
    if preview is not None:
        context["preview"] = preview
        context["review_config"] = _json_for_script(review.page_config(preview, request))
        # The commit of this site that made the page: the banner says if the site has been deployed again since
        context["site_commit"] = (get_build_info() or {}).get("commit", "")
        # Prefix for in-site links, so navigation stays inside the preview.
        context["base_path"] = preview["base_path"]
    return context


# Redirects for old chapter1 alignment science URLs (moved to chapter4)
OLD_SECTION_REDIRECTS = {
    "41_emergent_misalignment": "1_emergent_misalignment",
    "42_science_misalignment": "2_science_misalignment",
    "43_reasoning_models": "3_reasoning_models",
    "44_persona_vectors": "4_persona_vectors",
    "45_investigator_agents": "5_investigator_agents",
    "1_6_overview": None,  # Group overview no longer exists, redirect to chapter
}


def legacy_section_redirect(request, section_id: str, subsection_id: str | None = None):
    """Redirect old chapter1_transformer_interp/4X_* URLs to chapter4_alignment_science."""
    new_section_id = OLD_SECTION_REDIRECTS.get(section_id)
    if new_section_id is None:
        # Group overview or unknown - redirect to the chapter page
        return redirect("/chapter4_alignment_science/", permanent=True)
    base = f"/chapter4_alignment_science/{new_section_id}/"
    if subsection_id:
        base += f"{subsection_id}/"
    return redirect(base, permanent=True)


# Redirects for subsections of sections that were split into a group of child sections, keyed by
# (chapter_id, old section_id), then old subsection_id -> "new_section_id/new_subsection_id". The
# old section_id is now the group's id, so a bare /chapter/section/ URL still serves its landing page.
SPLIT_SECTION_REDIRECTS = {
    ("chapter0_fundamentals", "05_vaes_gans"): {
        "1-autoencoders-vaes": "51_vaes/1-autoencoders-vaes",
        "2-gans": "52_gans/1-gans",
        "3-bonus-transposed-convolutions": "51_vaes/bonus-transposed-convolutions",
    },
    # 2.2 was one merged page from 2026-02-23 to 2026-09-01
    ("chapter2_rl", "02_dqn_vpg"): {
        "1-deep-q-learning": "21_dqn/1-q-network-replay-buffer",
        "2-vpg": "22_vpg/1-policy-gradient-theorem",
    },
}


def split_section_redirect(request, chapter_id: str, section_id: str, subsection_id: str):
    """Redirect an old subsection URL of a split section to the child section that now holds it."""
    new_path = SPLIT_SECTION_REDIRECTS[(chapter_id, section_id)].get(subsection_id)
    if new_path is None:
        # "intro", or unknown - redirect to the group's landing page
        return redirect(f"/{chapter_id}/{section_id}/", permanent=True)
    return redirect(f"/{chapter_id}/{new_path}/", permanent=True)


def custom_404(request, exception):
    """Custom 404 page with link back to homepage."""
    context = _get_context_base()
    return render(request, "404.html", context, status=404)


@require_safe
@cache_control(no_store=True)
def version_view(request):
    """Debug endpoint: returns current render version with no caching."""
    return JsonResponse({"render_version": _RENDER_VERSION})


@require_safe
@cache_control(public=True, max_age=3600)
def home(request):
    """Homepage view - displays chapter cards."""
    context = _get_context_base()
    context["build_info"] = get_build_info()
    return render(request, "home.html", context)


@require_safe
@cache_control(public=True, max_age=3600)
def faq(request):
    """FAQ page."""
    context = _get_context_base()
    # Read and render the FAQ markdown
    markdown_content = _read_local_content("faq.md")
    rendered_html = _render_markdown(markdown_content)
    context["content"] = rendered_html
    return render(request, "faq.html", context)


@require_safe
@cache_control(public=True, max_age=3600)
def dev_page(request):
    """/dev/: how to contribute, and how to review a PR on its preview. Markdown in pages/content/, like the FAQ."""
    context = _get_context_base()
    context.update(content=_render_markdown(_read_local_content("contribute.md")), title="Contribute")
    return render(request, "dev.html", context)


SYSTEM_REQUIREMENTS_PATH = "infrastructure/core/system_requirements.json"
_SYSREQ_TTL = 600  # seconds; the table changes only when ARENA_materials' build regenerates it
_sysreq_cache: dict = {"at": float("-inf"), "days": {}}
PAID_KEYS = {"OpenRouter", "OpenAI", "Anthropic"}


def _system_requirements() -> dict[str, dict]:
    """{"1.3.3": {...}, ...} from ARENA_materials' system_requirements.json, or {} if it can't be read."""
    if time.monotonic() - _sysreq_cache["at"] < _SYSREQ_TTL:
        return _sysreq_cache["days"]
    raw = _try_read_local_arena(SYSTEM_REQUIREMENTS_PATH)
    if raw is None:
        try:
            raw = _fetch_text(_raw_url(SYSTEM_REQUIREMENTS_PATH))
        except (Http404, requests.RequestException) as e:
            logger.warning("System requirements unavailable: %s", e)
            _sysreq_cache["at"] = time.monotonic() - _SYSREQ_TTL + 60  # ask again in a minute
            return _sysreq_cache["days"]
    try:
        days = json.loads(raw)["days"]
    except (ValueError, KeyError) as e:
        logger.warning("System requirements JSON unreadable: %s", e)
        days = {}
    _sysreq_cache.update(at=time.monotonic(), days=days)
    return days


def _requirements_list_md(day: dict) -> str:
    """The dropdown's bullet list, without its <details>/<summary> wrapper."""
    md = day["details_md"].strip()
    # Only the outer wrapper goes: a nested dropdown inside it (the "Detailed API cost" table) is kept.
    md = re.sub(r"\A<details>\s*<summary>.*?</summary>", "", md, count=1, flags=re.S)
    return re.sub(r"</details>\Z", "", md).strip()


def _inject_requirements(text: str, number: str | None) -> str:
    """Put the day's "System Requirements" dropdown just before its "# Introduction" heading."""
    day = _system_requirements().get(str(number)) if number else None
    if not day or day.get("unmeasured") or not day.get("details_md"):  # (a day not measured yet gets no dropdown)
        return text
    chips = "".join(
        f'<span class="sysreq-chip"><b>{html.escape(c["label"])}</b>{html.escape(c["text"])}</span>'
        for c in day.get("chips", [])
    )
    card = (
        '<details class="sysreq-card"><summary><span class="sysreq-card-title">System Requirements</span>'
        f'<span class="sysreq-chips">{chips}</span></summary>\n\n'
        f"{_requirements_list_md(day)}\n\n"
        '<p class="sysreq-card-foot">GPU times measured on a 16 GB RTX A4000. '
        '<a href="/system-requirements/">Compare every day &rarr;</a></p>\n</details>\n\n'
    )
    # (in a preview, the marker in front of the heading says which lines the heading is: the card isn't one of them)
    return re.sub(r"^(<!-- arena-src: .* -->\n+)?# Introduction[ \t]*$",
                  lambda m: ("<!-- arena-src: generated -->\n\n" if m[1] else "") + card + m[0], text, count=1, flags=re.M)


@require_safe
@cache_control(public=True, max_age=3600)
def system_requirements(request):
    """One table with every day's GPU, runtime, Colab, download, RAM, API-key and API-cost requirements, grouped by chapter.

    The heading, intro and legend above the table are content/system_requirements.md.

    The data comes from ARENA_materials' infrastructure/core/system_requirements.yaml, via the
    system_requirements.json its build workflow regenerates."""
    context = _get_context_base()
    days = _system_requirements()
    groups = []
    for chapter in get_all_chapters():
        rows = []
        for section in chapter.get("sections", []):
            number = str(section.get("number") or "")
            if section.get("is_group") or number not in days:
                continue
            day = days[number]
            req = day.get("requirements") or {}
            rows.append(
                {
                    "number": number,
                    "url": f"/{chapter['id']}/{section['id']}/",
                    "title": section.get("title", ""),
                    "cells": day["cells"],
                    "details": _render_markdown(_requirements_list_md(day)) if day.get("details_md") else "<p>Not measured yet.</p>",
                    "gpu_level": req.get("gpu", ""),
                    "colab": req.get("colab", {}).get("status", "untested"),
                    "paid_keys": any(k["name"] in PAID_KEYS for k in req.get("keys", [])),
                }
            )
        if rows:
            groups.append({"id": chapter["id"], "title": chapter.get("title", chapter["id"]), "rows": rows})
    context["intro"] = _render_markdown(_read_local_content("system_requirements.md"))
    context["groups"] = groups
    context["day_count"] = sum(len(g["rows"]) for g in groups)
    response = render(request, "system_requirements.html", context)
    if not groups:  # GitHub didn't give the table: not a page to keep for an hour
        response["Cache-Control"] = "no-store"
    return response


@require_safe
@cache_control(public=True, max_age=3600)
def setup(request):
    """Setup instructions page."""
    context = _get_context_base()
    # Read and render the setup instructions markdown
    markdown_content = _read_local_content("setup_instructions.md")
    rendered_html = _render_markdown(markdown_content)
    context["content"] = rendered_html
    return render(request, "setup.html", context)


@require_safe
@cache_control(public=True, max_age=3600)
def planner_view(request):
    """Planner page - interactive week-by-week course schedule builder."""
    context = _get_context_base()
    context["chapters_json"] = _json_for_script(context["chapters"])
    return render(request, "planner.html", context)


@require_safe
@cache_control(public=True, max_age=300)
def chapter_view(
    request,
    chapter_id: str,
    section_id: str | None = None,
    subsection_id: str | None = None,
    pr: int | None = None,
):
    """
    Main chapter view - handles full page loads.
    Renders the chapter template with initial section content.
    JavaScript handles subsequent navigation within the chapter.

    With `pr` set (the /pr-preview/pr-<N>/ routes) the same page is rendered
    from that PR's preview content instead of main.
    """
    preview = previews.get_preview(pr) if pr is not None else None
    chapter = get_chapter(chapter_id) if preview is None else previews.get_chapter(preview, chapter_id)
    if not chapter:
        raise Http404("Chapter not found")

    # If no section specified, show chapter overview
    if not section_id:
        context = _get_context_base(preview, request)
        context.update(
            {
                "chapter": {"id": chapter_id, **chapter},
                "current_chapter": chapter_id,
                "current_section": None,
                "current_subsection": None,
                "content": None,
                "subsections": None,
                "chapter_json": _json_for_script({"id": chapter_id, **chapter}),
            }
        )
        return render(request, "chapter.html", context)

    section = get_section(chapter_id, section_id) if preview is None else previews.get_section(preview, chapter_id, section_id)
    if not section:
        raise Http404("Section not found")

    # Fetch and parse markdown content
    try:
        # Check if this is a local content file (group overview) or remote
        if section.get("local_path"):
            logger.info("Loading local content for '%s': %s", section_id, section["local_path"])
            text = _read_local_content(section["local_path"])
        else:
            logger.info("Fetching content for '%s': %s", section_id, section["path"])
            text = _inject_requirements(_fetch_content(section["path"], preview), section.get("number"))
        logger.info("Content loaded for '%s' (%d chars)", section_id, len(text))
        if preview is None:
            subsections = _parse_subsections(text)
        else:  # the page as the PR makes it, with source-map markers where they change nothing
            subsections = previews.parse_subsections(
                text, section, preview, lambda marked: _inject_requirements(marked, section.get("number"))
            )
        subsections = previews.mark_changed_subsections(subsections, section, preview)
    except Http404 as e:
        url = section.get("local_path") or section.get("path", "")
        logger.warning("Content not found for section '%s' (%s): %s", section_id, url, e)
        subsections = [
            {
                "index": 0,
                "id": "intro",
                "title": section["title"],
                "html": f"<p>Content for '{section['title']}' is not yet available.</p>"
                f"<!-- DEBUG: tried URL: {url} -->",
                "headers": [],
            }
        ]
    except requests.RequestException as e:
        logger.warning("Request failed for section '%s': %s", section_id, e)
        subsections = [
            {
                "index": 0,
                "id": "error",
                "title": "Error",
                "html": '<div class="error-message"><p>This page can\'t be loaded right now. Please try again in a minute.</p></div>',
                "headers": [],
            }
        ]

    # Determine current subsection
    current_subsection = subsection_id or (subsections[0]["id"] if subsections else None)

    # Find the current subsection's content
    current_subsection_data = next(
        (s for s in subsections if s["id"] == current_subsection), subsections[0] if subsections else None
    )

    failed = bool(subsections) and subsections[0]["id"] == "error"  # then neither the browser nor chapter-nav.js may keep the page
    context = _get_context_base(preview, request)
    context.update(
        {
            "chapter": {"id": chapter_id, **chapter},
            "current_chapter": chapter_id,
            "current_section": section_id,
            "current_subsection": current_subsection,
            "section": section,
            "subsections": subsections,
            "current_subsection_data": current_subsection_data,
            # Pass data to JavaScript for client-side navigation
            "chapter_json": _json_for_script({"id": chapter_id, **chapter}),
            "subsections_json": "" if failed else _json_for_script(subsections),
        }
    )
    response = render(request, "chapter.html", context, status=502 if failed else 200)
    if failed:
        response["Cache-Control"] = "no-store"
    return response


@require_safe
@cache_control(public=True, max_age=300)
def section_api(request, chapter_id: str, section_id: str, pr: int | None = None):
    """
    API endpoint to fetch section content as JSON.
    Used by JavaScript for client-side navigation.
    """
    preview = previews.get_preview(pr) if pr is not None else None
    chapter = get_chapter(chapter_id) if preview is None else previews.get_chapter(preview, chapter_id)
    if not chapter:
        return JsonResponse({"error": "Chapter not found"}, status=404)

    section = get_section(chapter_id, section_id) if preview is None else previews.get_section(preview, chapter_id, section_id)
    if not section:
        return JsonResponse({"error": "Section not found"}, status=404)

    # Fetch and parse markdown content
    try:
        # Check if this is a local content file (group overview) or remote
        if section.get("local_path"):
            logger.info("API: Loading local content for '%s': %s", section_id, section["local_path"])
            text = _read_local_content(section["local_path"])
        else:
            path = section.get("path")
            if not path:
                logger.warning("API: No 'path' key in section: %s", section)
                raise Http404(f"No path configured for section {section_id}")
            logger.info("API: Fetching content for '%s': %s", section_id, path)
            text = _inject_requirements(_fetch_content(path, preview), section.get("number"))
        logger.info("API: Content loaded for '%s' (%d chars)", section_id, len(text))
        if preview is None:
            subsections = _parse_subsections(text)
        else:  # the page as the PR makes it, with source-map markers where they change nothing
            subsections = previews.parse_subsections(
                text, section, preview, lambda marked: _inject_requirements(marked, section.get("number"))
            )
        subsections = previews.mark_changed_subsections(subsections, section, preview)
    except Http404 as e:
        url = section.get("local_path") or section.get("path", "")
        logger.warning("API: Content not found for section '%s' (%s): %s", section_id, url, e)
        subsections = [
            {
                "index": 0,
                "id": "intro",
                "title": section["title"],
                "html": f"<p>Content for '{section['title']}' is not yet available.</p>"
                f"<!-- DEBUG: tried URL: {url} -->",
                "headers": [],
            }
        ]
    except requests.RequestException as e:
        logger.warning("RequestException caught: %s", e)
        # chapter-nav.js then says so, and asks again at the next click. Without no-store Chrome keeps even a 502 for its max-age.
        return JsonResponse({"error": "Couldn't read the page from GitHub"}, status=502, headers={"Cache-Control": "no-store"})

    return JsonResponse(
        {
            "section": section,
            "subsections": subsections,
        }
    )


@require_safe
@cache_control(public=True, max_age=300)
def raw_content_api(request, file_path: str):
    """
    Serve raw file content: local ARENA_materials first, then GitHub.
    Used by client-side JS for downloading/copying context.

    Only the files config.yaml names (each section's `path` and `python_path`,
    which is all the JS asks for) are served. Anything else would be an
    arbitrary-file read: `_try_read_local_arena` joins the path onto a local
    directory (an absolute path or `..` escapes it), and the GitHub fallback
    sends GH_TOKEN to wherever `../` in the URL leads on raw.githubusercontent.com.
    """
    allowed = {
        section[key]
        for chapter in get_all_chapters()
        for section in chapter["sections"]
        for key in ("path", "python_path")
        if section.get(key)
    }
    if file_path not in allowed:
        return HttpResponse("Not found", status=404, content_type="text/plain")
    try:
        text = _fetch_content(file_path)
        return HttpResponse(text, content_type="text/plain; charset=utf-8")
    except Http404:
        return HttpResponse("Not found", status=404, content_type="text/plain")
    except requests.RequestException as e:
        return HttpResponse(f"Error: {e}", status=502, content_type="text/plain", headers={"Cache-Control": "no-store"})


def _json_object(body: bytes) -> dict:
    """Parse a request body that must be a JSON object; anything else is "Invalid JSON" (400)."""
    data = json.loads(body)
    if not isinstance(data, dict):
        raise json.JSONDecodeError("Expected a JSON object", "", 0)
    return data


# System prompt for the chat assistant
CHAT_SYSTEM_PROMPT = """You are a teaching assistant for the ARENA (Alignment Research Engineer Accelerator) program.

Response style:
- Be extremely concise. Give the shortest answer that fully addresses the question.
- No preamble, no filler phrases like "Great question!" or "I'd be happy to help"
- No unnecessary caveats or hedging unless genuinely uncertain
- Use code snippets and bullet points over prose when possible
- If a one-sentence answer suffices, give a one-sentence answer
- Reference specific line numbers or function names from the context when relevant

{context_section}"""

# Models the chat endpoint is permitted to call. This is the single source of
# truth: the model <select> in base.html is rendered from it via
# pages.context_processors.chat_models, so adding a model here adds it to the
# dropdown too.
ALLOWED_CHAT_MODELS = ("gpt-6-luna",)
DEFAULT_CHAT_MODEL = "gpt-6-luna"


def _stream_chat_response(messages: list, model: str):
    """Ask OpenAI and return its answer piece by piece. If it refuses (no credit, too long), this raises, before any answer starts."""
    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"), timeout=25)  # (seconds; the default is 10 minutes)
    stream = client.chat.completions.create(model=model, messages=messages, stream=True, reasoning_effort="none")
    return (chunk.choices[0].delta.content for chunk in stream if chunk.choices[0].delta.content)


@require_safe
@cache_control(public=True, max_age=300)
def static_context_api(request):
    """
    API endpoint to get static page content for chat context.
    Returns the content of faq.md, setup_instructions.md, homepage_info.md,
    and a summary of all chapters and sections from config.yaml
    for use as chat context when not on a chapter page.
    """
    try:
        content_parts = []

        # Add course structure summary from chapters
        chapters = get_all_chapters()
        if chapters:
            course_summary = "## ARENA Course Structure\n\n"
            course_summary += (
                "ARENA (Alignment Research Engineer Accelerator) is a comprehensive curriculum covering:\n\n"
            )
            for chapter in chapters:
                course_summary += f"### {chapter['title']}\n"
                course_summary += f"{chapter['description']}\n\n"
                course_summary += "**Sections:**\n"
                for section in chapter.get("sections", []):
                    if not section.get("is_group"):
                        number = section.get("number", "")
                        title = section.get("title", "")
                        desc = section.get("streamlit_description", "")
                        if number:
                            course_summary += f"- **{number} {title}**: {desc}\n"
                        else:
                            course_summary += f"- **{title}**: {desc}\n"
                course_summary += "\n"
            content_parts.append(course_summary)

        # Read each static content file
        for filename in ["homepage_info.md", "setup_instructions.md", "faq.md"]:
            try:
                file_content = _read_local_content(filename)
                content_parts.append(f"## {filename}\n\n{file_content}")
            except Http404:
                continue

        combined_content = "\n\n---\n\n".join(content_parts)
        return JsonResponse({"content": combined_content})

    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@csrf_exempt
@require_POST
def chat_api(request):
    """
    API endpoint for chat with streaming responses.
    Accepts JSON body with:
    - messages: list of {role, content} message objects
    - context: optional context string to include in system prompt
    - model: model to use (must be one of ALLOWED_CHAT_MODELS)
    """
    try:
        data = _json_object(request.body)
        messages = data.get("messages", [])
        context = data.get("context", "")
        model = data.get("model", DEFAULT_CHAT_MODEL)

        if not messages:
            return JsonResponse({"error": "No messages provided"}, status=400)

        if model not in ALLOWED_CHAT_MODELS:
            return JsonResponse(
                {"error": f"Unsupported model. Allowed models: {', '.join(ALLOWED_CHAT_MODELS)}"},
                status=400,
            )

        # The browser only ever sends its own user/assistant turns. Reject anything
        # else (a "system" turn, a non-list, non-string content) with a 400 rather
        # than forwarding it to OpenAI.
        if not isinstance(messages, list) or not all(
            isinstance(m, dict)
            and set(m) == {"role", "content"}
            and m["role"] in ("user", "assistant")
            and isinstance(m["content"], str)
            for m in messages
        ):
            return JsonResponse(
                {"error": "'messages' must be a list of {role: user|assistant, content: string}"}, status=400
            )
        if not isinstance(context, str):
            return JsonResponse({"error": "'context' must be a string"}, status=400)

        # Build system prompt with context
        if context:
            context_section = f"The following context has been provided:\n\n{context}"
        else:
            context_section = "No specific context has been provided."

        system_prompt = CHAT_SYSTEM_PROMPT.format(context_section=context_section)

        # Build full message list with system prompt
        full_messages = [{"role": "system", "content": system_prompt}]
        full_messages.extend(messages)

        # Return streaming response
        response = StreamingHttpResponse(
            _stream_chat_response(full_messages, model), content_type="text/plain; charset=utf-8"
        )
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception as e:
        logger.exception("Chat failed")
        return JsonResponse({"error": str(e)}, status=500)


# =============================================================================
# PAPERS DOWNLOAD FEATURE
# =============================================================================

# Directory for local paper text files (for non-arXiv content like blog posts)
PAPERS_DIR = Path(__file__).parent / "papers"

# Mapping of section IDs to their associated papers
# Each paper is either:
#   - {"arxiv": "XXXX.XXXXX"} for arXiv papers (will be fetched as PDF)
#   - {"local": "filename.txt"} for local text files (blog posts, etc.)
SECTION_PAPERS = {
    "01_transformers": [  # 1.1 Transformer from Scratch
        {"arxiv": "1706.03762", "title": "Attention Is All You Need"},
        {"arxiv": "2005.14165", "title": "Language Models are Few-Shot Learners (GPT-3)"},
        {"arxiv": "2203.02155", "title": "Training language models to follow instructions (InstructGPT)"},
    ],
    "02_intro_mech_interp": [  # 1.2 Intro to Mech Interp
        {"arxiv": "2209.11895", "title": "In-context Learning and Induction Heads"},
    ],
    "11_probing": [  # 1.3.1 Probing for Deception
        {"arxiv": "2502.03407", "title": "Detecting Strategic Deception Using Linear Probes"},
    ],
    "12_function_vectors": [  # 1.3.2 Function Vectors & Model Steering
        {"arxiv": "2310.15213", "title": "Function Vectors in Large Language Models"},
    ],
    "13_saes": [  # 1.3.3 Interpretability with SAEs
        {"arxiv": "2209.10652", "title": "Toy Models of Superposition"},
        {"local": "monosemanticity_2023.txt", "title": "Towards Monosemanticity (2023)"},
        {"local": "scaling_monosemanticity_2024.txt", "title": "Scaling Monosemanticity (2024)"},
    ],
    "14_activation_oracles": [  # 1.3.4 Activation Oracles
        {
            "arxiv": "2512.15674",
            "title": "Activation Oracles: Training and Evaluating LLMs as General-Purpose Activation Explainers",
        },
    ],
    "21_ioi": [  # 1.4.1 Indirect Object Identification
        {"arxiv": "2211.00593", "title": "Interpretability in the Wild (IOI)"},
        {"arxiv": "2304.14997", "title": "Automated Circuit DisCovery (ACDC)"},
    ],
    "22_sae_circuits": [  # 1.4.2 SAE Circuits
        {"local": "monosemanticity_2023.txt", "title": "Towards Monosemanticity (2023)"},
        {"local": "scaling_monosemanticity_2024.txt", "title": "Scaling Monosemanticity (2024)"},
        {"local": "attribution_graphs_2025.txt", "title": "Circuit Tracing with Attribution Graphs"},
        {"arxiv": "2403.19647", "title": "Sparse Feature Circuits"},
    ],
    "31_brackets": [  # 1.5.1 Balanced Bracket Classifier
        {"arxiv": "2209.10652", "title": "Toy Models of Superposition"},
        {"local": "monosemanticity_2023.txt", "title": "Towards Monosemanticity (2023)"},
    ],
    "32_grokking": [  # 1.5.2 Grokking & Modular Arithmetic
        {"local": "grokking_analysis.txt", "title": "A Mechanistic Interpretability Analysis of Grokking"},
    ],
    "33_othellogpt": [  # 1.5.3 OthelloGPT
        {"arxiv": "2309.00941", "title": "Emergent Linear Representations in World Models"},
        {
            "local": "othello_linear_representation.txt",
            "title": "Actually, Othello-GPT Has A Linear Emergent World Representation",
        },
    ],
    "34_superposition": [  # 1.5.4 Superposition & SAEs
        {"arxiv": "2209.10652", "title": "Toy Models of Superposition"},
        {"local": "monosemanticity_2023.txt", "title": "Towards Monosemanticity (2023)"},
    ],
    "1_emergent_misalignment": [  # 4.1 Emergent Misalignment
        {"arxiv": "2502.17424", "title": "Emergent Misalignment"},
        {"arxiv": "2506.11618", "title": "Convergent Linear Representations of Emergent Misalignment"},
        {"arxiv": "2506.11613", "title": "Model Organisms for Emergent Misalignment"},
    ],
    "2_science_misalignment": [  # 4.2 Science of Misalignment
        {"arxiv": "2412.14093", "title": "Alignment Faking in Large Language Models"},
        {"local": "shutdown_resistance_palisade.txt", "title": "Shutdown resistance in reasoning models"},
        {"local": "shutdown_resistance_followup.txt", "title": "Self-preservation or Instruction Ambiguity"},
    ],
    "3_reasoning_models": [  # 4.3 Interpreting Reasoning Models
        {"arxiv": "2506.19143", "title": "Thought Anchors: Which LLM Reasoning Steps Matter?"},
    ],
    "4_persona_vectors": [  # 4.4 LLM Psychology & Persona Vectors
        {"arxiv": "2601.10387", "title": "The Assistant Axis"},
        {"arxiv": "2507.21509", "title": "Persona Vectors"},
    ],
    "5_investigator_agents": [  # 4.5 Investigator Agents
        {"arxiv": "2502.01236", "title": "Eliciting Language Model Behaviours with Investigator Agents"},
        {"local": "petri_blog_post.txt", "title": "Petri (blog post)"},
    ],
}


def _arxiv_to_pdf_url(arxiv_id: str) -> str:
    """Convert arXiv ID to PDF download URL."""
    return f"https://arxiv.org/pdf/{arxiv_id}.pdf"


def _fetch_arxiv_pdf(arxiv_id: str) -> bytes:
    """Fetch PDF content from arXiv."""
    pdf_url = _arxiv_to_pdf_url(arxiv_id)
    response = requests.get(pdf_url, timeout=60)
    response.raise_for_status()
    return response.content


def _read_local_paper(filename: str) -> str:
    """Read a local paper text file."""
    filepath = PAPERS_DIR / filename
    if not filepath.exists():
        raise Http404(f"Paper file not found: {filename}")
    return filepath.read_text(encoding="utf-8")


@csrf_exempt
@require_POST
def download_papers_api(request):
    """
    API endpoint to download papers for selected sections.
    Returns a ZIP file containing PDFs (from arXiv) and text files (local).

    Accepts JSON body with:
    - section_ids: list of section IDs to get papers for
    """
    try:
        data = _json_object(request.body)
        section_ids = data.get("section_ids", [])

        if not section_ids:
            return JsonResponse({"error": "No sections provided"}, status=400)
        if not isinstance(section_ids, list) or not all(isinstance(s, str) for s in section_ids):
            return JsonResponse({"error": "'section_ids' must be a list of strings"}, status=400)

        # Collect unique papers across all sections
        papers_to_fetch = {}  # Use dict to deduplicate by arxiv ID or filename

        for section_id in section_ids:
            papers = SECTION_PAPERS.get(section_id, [])
            for paper in papers:
                if "arxiv" in paper:
                    key = f"arxiv:{paper['arxiv']}"
                    papers_to_fetch[key] = paper
                elif "local" in paper:
                    key = f"local:{paper['local']}"
                    papers_to_fetch[key] = paper

        if not papers_to_fetch:
            return JsonResponse({"error": "No papers found for selected sections"}, status=404)

        # The ZIP file is written to disk: with every day ticked it is over 100 MB
        zip_buffer = tempfile.TemporaryFile()

        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
            for key, paper in papers_to_fetch.items():
                title = paper.get("title", "Unknown")
                # Sanitize title for filename
                safe_title = re.sub(r'[<>:"/\\|?*]', "", title)[:50]

                try:
                    if "arxiv" in paper:
                        # Fetch PDF from arXiv
                        arxiv_id = paper["arxiv"]
                        pdf_content = _fetch_arxiv_pdf(arxiv_id)
                        filename = f"{safe_title} [{arxiv_id}].pdf"
                        zip_file.writestr(filename, pdf_content)
                    elif "local" in paper:
                        # Read local text file
                        local_filename = paper["local"]
                        text_content = _read_local_paper(local_filename)
                        filename = f"{safe_title}.txt"
                        zip_file.writestr(filename, text_content.encode("utf-8"))
                except Exception as e:
                    # Log error but continue with other papers
                    logger.warning("Error fetching paper %s: %s", key, e)
                    zip_file.writestr(f"NOT INCLUDED - {safe_title}.txt", f"This paper could not be fetched just now: https://arxiv.org/abs/{paper.get('arxiv', '')}\n")

        zip_buffer.seek(0)

        response = FileResponse(zip_buffer, as_attachment=True, filename="arena_papers.zip", content_type="application/zip")
        response["Content-Encoding"] = "identity"  # (so that GZipMiddleware doesn't compress it again)
        return response

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)
