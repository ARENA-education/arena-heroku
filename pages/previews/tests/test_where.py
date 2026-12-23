"""Which page of a preview shows a line of a master file (preview.page_of, review.where_api): for going to an edit
of the review that is on another page."""

from unittest import mock

import requests
from django.http import Http404
from django.test import SimpleTestCase, override_settings

from pages import views
from pages.previews import preview as previews
from pages.previews import review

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
        previews._pages_of.clear()
        for patcher in (mock.patch.object(previews, "all_chapters", return_value=CHAPTERS),
                        mock.patch.object(previews, "fetch_text", side_effect=served)):
            self.fetched = patcher.start()
            self.addCleanup(patcher.stop)

    def where(self, master, line, preview=PREVIEW):
        return previews.page_of(preview, master, line)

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

    def test_a_source_map_that_cant_be_read_is_left_out(self):
        with mock.patch.object(previews, "fetch_text", side_effect=requests.ConnectionError("down")), self.assertLogs(previews.logger, "WARNING"):
            self.assertIsNone(self.where(RAYS, 5))

    def test_the_pages_are_read_once_for_a_build_and_again_for_the_next(self):
        for _ in range(30):
            self.where(RAYS, 25)
        self.assertEqual(self.fetched.call_count, 2, "the two pages with a source map, once")
        self.where(RAYS, 25, {**PREVIEW, "head_sha": "b" * 40})
        self.assertEqual(self.fetched.call_count, 4, "another commit of the pull request: read again")

    def test_the_address_is_the_one_the_site_gives_the_subsection(self):
        """(the page's own subsections, as the site parses and renders them, have these ids)"""
        rendered = [s["id"] for s in views._parse_subsections(MARKED)]
        self.assertEqual(rendered, ["intro", "1-rays-segments", "2-triangles"])
        self.assertEqual([self.where(RAYS, line)["url"].rsplit("/", 2)[1] for line in (9, 22, 60)], rendered)
        self.assertEqual((views._subsection_id(0, "Anything"), views._subsection_id(2, "2️⃣ Triangles"), views._subsection_id(3, "🙂")),
                         ("intro", "2-triangles", "section-3"))


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class WhereApiTests(SimpleTestCase):
    URL = "/pr-preview/pr-7/api/review/where/"

    def setUp(self):
        previews._pages_of.clear()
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
                                       "title": "Ray Tracing: 1️⃣ Rays & Segments", "exact": True})

    def test_what_it_refuses(self):
        for params, status in (({"path": RAYS, "start": "x"}, 400), ({"path": RAYS}, 400),
                               ({"path": "infrastructure/chapters/x/master_9.py", "start": "5"}, 404),
                               ({"path": "../../etc/passwd", "start": "5"}, 404), ({"path": OTHER, "start": "5"}, 404)):
            said = self.client.get(self.URL, params)
            self.assertEqual(said.status_code, status, params)
            self.assertIn("error", said.json(), "JSON whatever happens: the page reads it")
        self.assertEqual(self.client.post(self.URL, {"path": RAYS, "start": "5"}).status_code, 405)
