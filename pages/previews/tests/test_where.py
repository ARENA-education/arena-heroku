"""Which page and block of a preview an edit of the review belongs to (preview.page_of, review.where_api): for going to
one that is on another page, also after the pull request has been pushed to."""

import json

from unittest import mock

import requests
from django.http import Http404
from django.test import SimpleTestCase, override_settings

from pages import views
from pages.previews import preview as previews
from pages.previews import review
from pages.previews.review import block_hash

RAYS = "infrastructure/chapters/chapter0_fundamentals/master_0_1.py"
OPTICS = "infrastructure/chapters/chapter0_fundamentals/master_0_2.py"
OTHER = "infrastructure/chapters/chapter0_fundamentals/master_0_3.py"
PAGE = "chapter0_fundamentals/instructions/pages/01_[0.1]_Ray_Tracing.md"
SECOND = "chapter0_fundamentals/instructions/pages/02_[0.2]_Optics.md"
UNMAPPED = "chapter0_fundamentals/instructions/pages/03_[0.3]_Lenses.md"

# A page as the content repo publishes it for comments: a marker before each block, three subsections
MARKED = f"""\
<!-- arena-src: {RAYS}#L5-L7 h=aaaaaaaa -->

# [0.1] Ray Tracing

<!-- arena-src: {RAYS}#L9-L12 h=bbbbbbbb -->

Welcome.

=== NEW CHAPTER ===

<!-- arena-src: {RAYS}#L20-L20 -->

# 1️⃣ Rays & Segments

<!-- arena-src: {RAYS}#L22-L30 h=cccccccc -->

A ray is a line.

<!-- arena-src: generated -->

Learning objectives.

=== NEW CHAPTER ===

<!-- arena-src: {RAYS}#L40-L41 h=dddddddd -->

# 2️⃣ Triangles

<!-- arena-src: {RAYS}#L60-L90 h=eeeeeeee -->

A triangle has three corners.
"""
CHAPTERS = [{"id": "chapter0_fundamentals", "title": "Fundamentals", "sections": [
    {"id": "01_ray_tracing", "title": "Ray Tracing", "path": PAGE},
    {"id": "02_optics", "title": "Optics", "path": SECOND},
    {"id": "03_lenses", "title": "Lenses", "path": UNMAPPED},
    {"id": "overview", "title": "Overview", "local_path": "overview.md"},
]}]
PREVIEW = {"pr": 7, "head_sha": "a" * 40, "base_path": "/pr-preview/pr-7", "masters": [RAYS, OPTICS, OTHER],
           "pages": [PAGE, SECOND, UNMAPPED], "source_maps": [PAGE, SECOND]}


def served(pr, path):
    if path == PAGE[:-3] + ".srcmap.md":
        return MARKED
    if path == SECOND[:-3] + ".srcmap.md":
        return f"<!-- arena-src: {OPTICS}#L3-L4 -->\n\n# [0.2] Optics\n\n=== NEW CHAPTER ===\n\n<!-- arena-src: {OPTICS}#L8-L9 -->\n\n# 1️⃣ Lenses\n"
    raise Http404(path)


class PageOfTests(SimpleTestCase):
    def setUp(self):
        for patcher in (mock.patch.object(previews, "all_chapters", return_value=CHAPTERS),
                        mock.patch.object(previews, "fetch_text", side_effect=served)):
            self.fetched = patcher.start()
            self.addCleanup(patcher.stop)

    def where(self, master, line, preview=PREVIEW):
        found = previews.page_of(preview, master, line)
        return found and {key: found[key] for key in ("url", "title", "exact")}

    def test_the_subsection_whose_block_holds_the_line(self):
        section = "/pr-preview/pr-7/chapter0_fundamentals/01_ray_tracing"
        for line, sub, title in ((5, "intro", "Ray Tracing: Introduction"), (12, "intro", "Ray Tracing: Introduction"),
                                 (20, "1-rays-segments", "Ray Tracing: 1️⃣ Rays & Segments"), (25, "1-rays-segments", "Ray Tracing: 1️⃣ Rays & Segments"),
                                 (41, "2-triangles", "Ray Tracing: 2️⃣ Triangles"), (90, "2-triangles", "Ray Tracing: 2️⃣ Triangles")):
            self.assertEqual(self.where(RAYS, line), {"url": f"{section}/{sub}/", "title": title, "exact": True}, line)

    def test_another_master_is_another_page(self):
        self.assertEqual(self.where(OPTICS, 8)["url"], "/pr-preview/pr-7/chapter0_fundamentals/02_optics/1-lenses/")
        self.assertEqual(self.where(OPTICS, 3)["url"], "/pr-preview/pr-7/chapter0_fundamentals/02_optics/intro/")

    def test_a_line_no_block_holds_goes_to_the_nearest_and_says_so(self):
        """(an edit made before the pull request's last push: its lines are other lines now)"""
        for line, sub in ((1, "intro"), (14, "intro"), (18, "1-rays-segments"), (34, "1-rays-segments"), (37, "2-triangles"), (5000, "2-triangles")):
            found = self.where(RAYS, line)
            self.assertEqual((found["url"].rsplit("/", 2)[1], found["exact"]), (sub, False), line)

    def test_a_file_no_page_is_built_from(self):
        self.assertIsNone(self.where(OTHER, 5), "a master of the preview whose page has no source map")
        self.assertIsNone(self.where("infrastructure/chapters/x/master_9.py", 5))

    def test_a_source_map_that_cant_be_read_isnt_no_page(self):
        with mock.patch.object(previews, "fetch_text", side_effect=requests.ConnectionError("down")), self.assertLogs(previews.logger, "WARNING"):
            with self.assertRaises(requests.ConnectionError):
                self.where(RAYS, 5)
        self.assertTrue(self.where(RAYS, 5)["exact"], "and it isn't remembered: GitHub is back")

    def test_a_rebuild_for_the_same_commit_is_seen(self):
        """(main moved, and with it the lines of the merged master file: the pull request's commit is the same)"""
        self.assertTrue(self.where(RAYS, 25)["url"].endswith("/1-rays-segments/"))
        moved = MARKED.replace("#L20-L20", "#L30-L30").replace("#L22-L30", "#L32-L39").replace("#L9-L12", "#L9-L28")
        with mock.patch.object(previews, "fetch_text", return_value=moved):
            self.assertTrue(self.where(RAYS, 25)["url"].endswith("/intro/"))

    def test_the_address_is_the_one_the_site_gives_the_subsection(self):
        """(the page's own subsections, as the site parses and renders them, have these ids)"""
        rendered = [s["id"] for s in views._parse_subsections(MARKED)]
        self.assertEqual(rendered, ["intro", "1-rays-segments", "2-triangles"])
        self.assertEqual([self.where(RAYS, line)["url"].rsplit("/", 2)[1] for line in (9, 22, 60)], rendered)
        self.assertEqual((views._subsection_id(0, "Anything"), views._subsection_id(2, "2️⃣ Triangles"), views._subsection_id(3, "🙂")),
                         ("intro", "2-triangles", "section-3"))


BOX = ["> Difficulty: 1", "> Importance: 3"]
CORNERS = ["A triangle has three corners, and barycentric coordinates say where a point lies in it."]


def build(*subsections):
    """A master file and its marked page, from the blocks (lists of lines) of each subsection."""
    lines, pages = [], []
    for blocks in subsections:
        page = []
        for block in blocks:
            start = len(lines) + 1
            lines += block
            page.append(f"<!-- arena-src: {RAYS}#L{start}-L{len(lines)} h={block_hash(block)} -->\n\n" + "\n".join(block))
            lines.append("")
        pages.append("\n\n".join(page))
    return {RAYS: "\n".join(lines), PAGE[:-3] + ".srcmap.md": "\n\n=== NEW CHAPTER ===\n\n".join(pages)}


class AfterAPushTests(SimpleTestCase):
    """An edit made on one build of the preview, looked for in a later one."""

    FIRST = [["# Rays"], ["Welcome."], BOX]
    SECOND = [["# 1 Segments"], ["A ray goes on for ever in one direction."], BOX]
    THIRD = [["# 2 Triangles"], CORNERS]
    LONGER = [["# Rays"], [f"New line {i}." for i in range(20)], ["Welcome."], BOX]

    def look(self, files, line, block):
        with mock.patch.object(previews, "all_chapters", return_value=CHAPTERS), \
             mock.patch.object(previews, "fetch_text", side_effect=lambda pr, path: files[path]):
            found = previews.page_of({**PREVIEW, "source_maps": [PAGE]}, RAYS, line, block_hash(block), "\n".join(block))
        return found["url"].rsplit("/", 2)[1], found["by"], files[RAYS].split("\n")[found["start"] - 1 : found["end"]]

    def test_a_block_that_moved_is_found_by_what_it_is_not_by_its_old_line(self):
        before, after = build(self.FIRST, self.SECOND, self.THIRD), build(self.LONGER, self.SECOND, self.THIRD)
        line = before[RAYS].split("\n").index(CORNERS[0]) + 1
        self.assertEqual(self.look(before, line, CORNERS), ("2-triangles", "same", CORNERS))
        self.assertEqual(self.look(after, line, CORNERS), ("2-triangles", "same", CORNERS))

    def test_a_block_the_author_rewrote_is_the_one_most_like_it(self):
        rewritten = ["Triangles have three corners, and barycentric coordinates tell where a point lies in them."]
        after = build(self.LONGER, self.SECOND, [["# 2 Triangles"], rewritten])
        self.assertEqual(self.look(after, 14, CORNERS), ("2-triangles", "like", rewritten))

    def test_of_two_blocks_with_the_same_lines_the_one_it_was_made_on(self):
        files = build(self.FIRST, self.SECOND, self.THIRD)
        lines = files[RAYS].split("\n")
        first = lines.index(BOX[0]) + 1
        second = lines.index(BOX[0], first) + 1
        self.assertEqual(self.look(files, first, BOX), ("intro", "same", BOX))
        self.assertEqual(self.look(files, second, BOX), ("1-segments", "same", BOX))
        # ...and once both have moved, it can't be told: the nearer one, for the reviewer to say
        moved = build([["# Rays"], ["New."], ["Welcome."], BOX], self.SECOND, self.THIRD)
        self.assertEqual(self.look(moved, first, BOX), ("intro", "like", BOX))

    def test_of_two_copies_the_one_under_its_heading(self):
        """(line 3 is where the second box was, when it was commented on)"""
        one, two = ["## Exercise - one"], ["## Exercise - two"]
        def found(files, under):
            with mock.patch.object(previews, "all_chapters", return_value=CHAPTERS), \
                 mock.patch.object(previews, "fetch_text", side_effect=lambda pr, path: files[path]):
                at = previews.page_of({**PREVIEW, "source_maps": [PAGE]}, RAYS, 3, block_hash(BOX), "\n".join(BOX), under)
            return at["url"].rsplit("/", 2)[1], at["by"]
        both_moved = build([one, BOX], [["# 1 Later"], two, BOX])
        self.assertEqual(found(both_moved, None), ("intro", "same"), "the first box is on that line now")
        self.assertEqual(found(both_moved, two[0]), ("1-later", "same"))
        rewritten = build([one, BOX], [["# 1 Later"], two, ["> Difficulty: 2", "> Importance: 3"]])
        self.assertEqual(found(rewritten, two[0]), ("1-later", "like"), "not the copy that is still as it was")
        renamed = build([one, BOX], [["# 1 Later"], ["## Exercise - 2"], BOX])
        self.assertEqual(found(renamed, two[0])[0], "intro", "its heading is gone: the nearest, to be confirmed")

    def test_a_block_that_is_gone_goes_by_its_line_and_says_so(self):
        after = build(self.FIRST, self.SECOND, [["# 2 Triangles"]])
        page, by, _ = self.look(after, 999, CORNERS)
        self.assertEqual((page, by), ("2-triangles", "near"))


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class WhereApiTests(SimpleTestCase):
    URL = "/pr-preview/pr-7/api/review/where/"

    def setUp(self):
        context = review.ReviewContext({**PREVIEW}, lambda path: "")
        for patcher in (mock.patch.object(review, "_context_for", return_value=context),
                        mock.patch.object(previews, "all_chapters", return_value=CHAPTERS),
                        mock.patch.object(previews, "fetch_text", side_effect=served)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_where_a_line_is(self):
        said = self.client.get(self.URL, {"path": RAYS, "start": "22"})
        self.assertEqual(said.status_code, 200)
        self.assertEqual(said.json(), {"url": "/pr-preview/pr-7/chapter0_fundamentals/01_ray_tracing/1-rays-segments/",
                                       "title": "Ray Tracing: 1️⃣ Rays & Segments", "exact": True, "start": 22, "end": 30,
                                       "by": "near", "score": 0})

    def ask(self, **body):
        return self.client.post(self.URL, json.dumps(body), content_type="application/json")

    def test_where_a_block_is_whatever_line_it_was_on(self):
        said = self.ask(path=RAYS, start=22, hash="eeeeeeee", original="A triangle has three corners.")
        self.assertEqual((said.status_code, said.json()["start"], said.json()["by"]), (200, 60, "same"))
        self.assertTrue(said.json()["url"].endswith("/2-triangles/"))

    def test_github_not_answering_isnt_no_page(self):
        with mock.patch.object(previews, "fetch_text", side_effect=requests.ConnectionError("down")), self.assertLogs("pages.previews", "WARNING"):
            self.assertEqual(self.ask(path=RAYS, start=22).status_code, 502)

    def test_what_it_refuses(self):
        for params, status in (({"path": RAYS, "start": "x"}, 400), ({"path": RAYS}, 400),
                               ({"path": "infrastructure/chapters/x/master_9.py", "start": "5"}, 404),
                               ({"path": "../../etc/passwd", "start": "5"}, 404), ({"path": OTHER, "start": "5"}, 404)):
            said = self.client.get(self.URL, params)
            self.assertEqual(said.status_code, status, params)
            self.assertIn("error", said.json(), "JSON whatever happens: the page reads it")
        for body in ({"path": RAYS}, {"path": RAYS, "start": None}, {"path": RAYS, "start": 5, "hash": 7}, {"path": [], "start": 5},
                     {"path": RAYS, "start": 5, "original": "x" * (review.MAX_EDIT + 1)}):
            self.assertEqual(self.ask(**body).status_code, 400, str(body)[:80])
        self.assertEqual(self.client.post(self.URL, "[1]", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.put(self.URL).status_code, 405)
