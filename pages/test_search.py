"""Tests of search.py. GitHub is faked by a dict of files."""

import contextlib
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests
from django.http import Http404
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, override_settings

from . import search, views
from .tests import PLAIN_STATIC

RAYS = """# [0.1] Ray Tracing

Colab links.

# Introduction

What the day is about.

## 1️⃣ Rays & Segments

Learning objectives.

=== NEW CHAPTER ===

# 1️⃣ Rays & Segments

> ##### Learning Objectives

About rays, and `as_strided`.

### Exercise - implement `intersect_ray_1d`

Write it with $x_{ray}$ <script>alert(1)</script> & care.

```python
def intersect_ray_1d(ray, segment):
    raise NotImplementedError()
```

<details><summary>Solution</summary>

### A heading in a solution

The secretword is torch.linalg.solve.

<details><summary>More</summary> anothersecret </details>

lastsecret
</details>

### Reading

Superposition is explained [here](https://example.com).

### Reading

The second one, on hidden<br>variables. It costs \\$5, not \\$7. <details> neverclosedsecret
"""
# "</details>" that doesn't end the dropdown: in a code block, and in a formula
TRICKY = ["<details>\r\n\r\n```html\r\n</details>\r\n```\r\n\r\ntrickysecret\r\n</details>", "<details>\n\n$$a </details> b$$\n\ntrickysecret\n</details>"]
CNNS = "# [0.2] CNNs\n\n# Introduction\n\nConvolutions slide a quokkaword over an image.\n"


def chapters_of(*sections):
    return [{"id": "ch0", "title": "Chapter 0: Fundamentals", "description": "The basics.", "sections": list(sections)}]


RAYS_DAY = {"id": "01_rays", "number": "0.1", "title": "Ray Tracing", "path": "rays.md"}
CNNS_DAY = {"id": "02_cnns", "number": "0.2", "title": "CNNs", "path": "cnns.md"}


def has_fts5() -> bool:
    with contextlib.closing(sqlite3.connect(":memory:")) as db, contextlib.suppress(sqlite3.Error):
        db.execute("CREATE VIRTUAL TABLE t USING fts5(a, tokenize='trigram')")
        return hasattr(db, "serialize")
    return False


@unittest.skipUnless(has_fts5(), "this SQLite has no FTS5: the site runs without search, so that must not stop a deploy")
class SearchTestCase(SimpleTestCase):
    def setUp(self):
        self.files = {"rays.md": RAYS, "cnns.md": CNNS}
        self.chapters = chapters_of(RAYS_DAY, CNNS_DAY)
        for patch in (
            mock.patch.object(search, "_index", None),
            mock.patch.dict(search._status, {"built": None, "checked": None, "entries": 0, "failed": [], "broken": False}),
            mock.patch.object(search, "start"),
            mock.patch.object(search, "get_all_chapters", lambda: self.chapters),
            mock.patch.object(views, "_fetch_content", self.fetch),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def fetch(self, path):
        content = self.files.get(path)
        if content is None:
            raise Http404(path)
        if isinstance(content, Exception):
            raise content
        return content

    def urls(self, query):
        return [result["url"] for result in search.search(query)["results"]]

    def refresh_failing(self):
        with self.assertLogs("pages.search", "WARNING"):
            self.assertFalse(search.refresh())


class SearchResultsTests(SearchTestCase):
    def setUp(self):
        super().setUp()
        self.assertTrue(search.refresh())

    def test_finds_titles_code_names_text_and_day_numbers(self):
        exercise = "/ch0/01_rays/1-rays-segments/#exercise-implement-intersect_ray_1d"
        for query in ("intersect_ray_1d", "intersect ray", "intersect_r", "implement intersect_ray_1d", "how do I intersect a ray?"):
            self.assertEqual(self.urls(query)[0], exercise, query)
        self.assertEqual(self.urls("as_strided"), ["/ch0/01_rays/1-rays-segments/"])
        self.assertEqual(self.urls("0.2")[0], "/ch0/02_cnns/")
        self.assertEqual(self.urls("sliding quokkawords"), ["/ch0/02_cnns/intro/#introduction"])
        self.assertEqual(self.urls("setup")[0], "/setup/")

    def test_says_how_well_the_results_match(self):
        self.assertEqual(search.search("quokkaword image")["match"], "all")
        self.assertEqual(search.search("quokkaword zebra")["match"], "some")
        typo = search.search("intersct_ray")
        self.assertEqual((typo["match"], typo["results"][0]["title"]), ("similar", "Exercise - implement intersect_ray_1d"))
        self.assertEqual(search.search("xqzzyv")["results"], [])
        self.assertEqual(search.search("segment intersct_ray")["match"], "some")  # one known word
        topped_up = search.search("quokkaword convolutions")
        self.assertEqual((topped_up["match"], topped_up["full"]), ("all", 1))
        # A full match beats a title that lacks "implement"
        self.files["rays.md"] = RAYS.replace("& care", "& care, unlike CNNs")
        search.refresh()
        self.assertEqual(self.urls("implement CNNs")[0], "/ch0/01_rays/1-rays-segments/#exercise-implement-intersect_ray_1d")

    def test_a_section_named_like_the_query_comes_first_unless_a_day_or_part_is(self):
        self.files["rays.md"] = RAYS.replace("### Reading", "### CNNs", 1).replace("### Reading", "### Superposition")
        search.refresh()
        self.assertEqual(self.urls("cnns")[0], "/ch0/02_cnns/")
        self.assertEqual(self.urls("superposition")[0], "/ch0/01_rays/1-rays-segments/#superposition")
        self.files["cnns.md"] = CNNS + "\n## Rays\n\nAn aside about rays.\n\n## More rays\n\nRays, rays, rays.\n"
        search.refresh()
        self.assertEqual(self.urls("rays")[0], "/ch0/01_rays/1-rays-segments/")

    def test_a_section_with_an_exercise_of_the_same_name_is_no_side_note(self):
        self.files["cnns.md"] = "# [0.2] CNNs\n\n## Rays\n\nRays.\n\n### Exercise - implement Rays\n\nThis is a longer text.\n"
        search.refresh()  # and there is a part "Rays & Segments"
        self.assertEqual(self.urls("rays")[:2], ["/ch0/02_cnns/intro/#rays", "/ch0/02_cnns/intro/#exercise-implement-rays"])

    def test_prices_and_places_are_whole(self):
        second = next(r for r in search.search("hidden variables")["results"] if r["url"].endswith("#reading_1"))
        self.assertIn("$5, not $7", second["text"])
        self.files["rays.md"] = RAYS.replace("### Reading", "### Segments")
        search.refresh()
        places = {r["place"] for r in search.search("segments")["results"] if r["title"] == "Segments"}
        self.assertEqual(places, {"[0.1] Ray Tracing › 1️⃣ Rays & Segments"})

    def test_text_in_dropdowns_is_never_in_the_index(self):
        for secret in ("secretword", "linalg", "anothersecret", "lastsecret", "neverclosedsecret", "heading in a solution"):
            count = search._index.execute("SELECT count(*) FROM sections WHERE sections MATCH ?", (f'"{secret}"',)).fetchone()[0]
            self.assertEqual(count, 0, secret)

    def test_dropdowns_end_where_the_page_ends_them(self):
        for tricky in TRICKY:
            self.assertNotIn("trickysecret", str(list(search._headings(f"# Title\n\n{tricky}\n\nafter"))))
            self.assertIn("after", str(list(search._headings(f"# Title\n\n{tricky}\n\nafter"))))

    def test_dropdowns_of_the_sites_own_pages_are_results(self):
        page = "# Setup\n\n## Cloud\n\n<details id=\"mac\">\n<summary>Tips for Mac</summary>\n\n#### Keys\n\nAdd one, for \\$5.\n\n```bash\nssh-add\n```\n\n</details>\n\n" \
               "<details>\n<summary>Other</summary>\n\nmore\n</details>\n"
        rows = list(search._site_rows_and_dropdowns("/setup/", "Setup", page))
        self.assertEqual(rows[2:], [("Tips for Mac", "Setup", "Keys Add one, for $5.", "ssh-add", "/setup/#mac", "page"),
                                    ("Other", "Setup", "more", "", "/setup/#cloud", "page")])
        self.assertNotIn("ssh", str(rows[:2]))
        # Never from the course: neither a lesson nor a chapter's description
        self.assertNotIn("ssh", str(list(search._course_rows("/ch0/01_rays/", "Rays", page))))
        self.chapters[0]["description"] = page
        search.refresh()
        self.assertFalse([url for url in self.urls("ssh-add") if url.startswith("/ch0/")])

    def test_every_address_leads_to_a_heading(self):
        """Includes the real setup, FAQ and other pages of the site."""
        pages = {"/ch0/01_rays/": RAYS, "/ch0/02_cnns/": CNNS}
        site = {address: views._read_local_content(file) for address, _, file in search.SITE_PAGES if file}
        addresses = [row[0] for row in search._index.execute("SELECT url FROM sections")]
        lessons = [address for address in addresses if address.startswith("/ch0/")]
        self.assertEqual(len(lessons), len(set(lessons)))
        self.assertIn("/ch0/01_rays/1-rays-segments/#reading_1", addresses)  # the second heading with this name
        for address in addresses:
            path, _, anchor = address.partition("#")
            if path in site:
                anchors = re.findall(r'id="([^"]*)"', views._render_markdown(site[path]))
            elif path.count("/") == 4:
                day, part = path[:-1].rsplit("/", 1)
                anchors = next(re.findall(r'id="([^"]*)"', p["html"]) for p in views._parse_subsections(pages[day + "/"]) if p["id"] == part)
            else:
                self.assertIn(path, {*pages, "/ch0/", "/planner/"})
                anchors = []
            if anchor:
                self.assertIn(anchor, anchors, address)

    def test_the_introductions_list_of_parts_is_left_out(self):
        self.assertEqual(self.urls("rays & segments")[0], "/ch0/01_rays/1-rays-segments/")
        self.assertNotIn("/ch0/01_rays/intro/#1-rays-segments", self.urls("rays & segments"))

    def test_odd_queries_give_an_answer(self):
        odd = ["", " ", '"', "'", "*", "_", "__ . -", "a", "the", "AND", "a AND", "NOT ray", "NEAR(ray, 2)", "title:ray", "{title}: ray", "ray*",
               "^ray", "-ray", "ray OR", "(ray", "ray\0", "\x02ray\x03", "日本語", "🙂", "é", "1️⃣", "%", "\\", "; DROP TABLE sections", "ray " * 500, "x" * 5000]
        for query in odd:
            with self.assertNoLogs("pages.search", "ERROR"):
                response = self.client.get("/api/search/", {"q": query})
            self.assertEqual(response.status_code, 200, query)
        self.assertEqual(self.client.get("/api/search/").json()["results"], [])

    def test_the_api_has_text_not_html_and_no_full_texts(self):
        response = self.client.get("/api/search/", {"q": "intersect_ray_1d"})
        result = response.json()["results"][0]
        self.assertEqual(set(result), {"title_marked", "place", "url", "kind", "snippet"})
        self.assertEqual(result["title_marked"], "Exercise - implement \x02intersect_ray_1d\x03")
        self.assertEqual(response["Content-Type"], "application/json")

    def test_version_page_shows_the_index(self):
        shown = self.client.get("/version/").json()["search"]
        self.assertGreater(shown["entries"], 8)
        self.assertLess(shown["checked_seconds_ago"], 60)
        self.assertEqual(shown["failed_pages"], [])


class SearchRefreshTests(SearchTestCase):
    def test_unavailable_until_there_is_an_index(self):
        self.assertIsNone(search.search("ray"))
        response = self.client.get("/api/search/", {"q": "ray"})
        self.assertEqual((response.status_code, response["Cache-Control"]), (503, "no-store"))

    def test_without_fts5_no_page_is_read_and_search_says_so(self):
        with mock.patch.object(search, "_SCHEMA", "CREATE VIRTUAL TABLE t USING nofts5(a)"), \
             mock.patch.object(search, "_pages", side_effect=AssertionError), \
             mock.patch.object(search.time, "sleep", side_effect=InterruptedError), \
             self.assertLogs("pages.search", "ERROR") as logs, self.assertRaises(InterruptedError):
            search._keep_fresh()
        self.assertIn("nofts5", logs.output[0])
        self.assertTrue(search.status()["refresh_crashed"])
        response = self.client.get("/api/search/", {"q": "ray"})
        self.assertEqual((response.status_code, response["Cache-Control"]), (500, "no-store"))

    def test_nothing_changed_nothing_read_again(self):
        search.refresh()
        index = search._index
        with mock.patch.object(search, "_headings", side_effect=AssertionError):
            self.assertTrue(search.refresh())
        self.assertIs(search._index, index)

    def test_only_a_changed_page_is_read_again(self):
        search.refresh()
        self.files["cnns.md"] = CNNS.replace("quokkaword", "zebra")
        with mock.patch.object(search, "_headings", wraps=search._headings) as headings:
            search.refresh()
        self.assertEqual(headings.call_count, 1)
        self.assertEqual((self.urls("zebra"), self.urls("quokkaword")), (["/ch0/02_cnns/intro/#introduction"], []))
        self.assertTrue(self.urls("intersect_ray_1d"))

    def test_days_come_go_and_get_other_names(self):
        self.chapters = chapters_of(RAYS_DAY)
        search.refresh()
        self.assertEqual(self.urls("quokkaword"), [])
        self.chapters = chapters_of(RAYS_DAY, CNNS_DAY)
        search.refresh()
        self.assertTrue(self.urls("quokkaword"))
        self.chapters = chapters_of(CNNS_DAY | {"id": "09_vision", "number": "0.9", "title": "Vision"})
        search.refresh()
        self.assertEqual(self.urls("quokkaword"), ["/ch0/09_vision/intro/#introduction"])
        self.assertEqual(self.urls("vision")[0], "/ch0/09_vision/")
        self.assertEqual(self.urls("intersect_ray_1d"), [])

    def test_a_failed_refresh_keeps_the_index_and_a_later_one_recovers(self):
        search.refresh()
        self.files["cnns.md"] = requests.ConnectionError("no network")
        self.files["rays.md"] = RAYS.replace("Superposition", "Zebra")
        self.refresh_failing()
        self.assertTrue(self.urls("quokkaword"))  # the page that failed keeps its rows
        self.assertTrue(self.urls("zebra"))  # the others are updated
        self.assertEqual(search.status()["failed_pages"], ["/ch0/02_cnns/"])
        with mock.patch.object(search, "get_all_chapters", side_effect=requests.ConnectionError), self.assertRaises(requests.ConnectionError):
            search.refresh()
        self.assertTrue(self.urls("quokkaword"))
        self.files["cnns.md"] = CNNS.replace("quokkaword", "filter")
        self.assertTrue(search.refresh())
        self.assertTrue(self.urls("filter"))

    def test_a_broken_page_is_left_out(self):
        with mock.patch.object(search, "_headings", side_effect=lambda text: 1 / 0 if "CNNs" in text else iter([("a", "Fine", "", "")])):
            self.refresh_failing()
        self.assertTrue(self.urls("fine"))
        self.assertEqual(self.urls("quokkaword"), [])

    def test_a_day_without_a_page_or_a_title(self):
        untitled = {key: value for key, value in RAYS_DAY.items() if key != "title"}
        self.chapters = chapters_of(untitled, {"id": "07_soon", "number": "0.7", "path": "soon.md"}, {"id": "08_planned"})
        self.assertTrue(search.refresh())  # not a failure
        self.assertEqual(search.status()["failed_pages"], ["/ch0/07_soon/", "/ch0/08_planned/"])
        self.assertTrue(self.urls("intersect_ray_1d"))

    def test_the_thread_outlives_a_crashed_refresh(self):
        class Enough(BaseException):
            pass

        with mock.patch.object(search, "refresh", side_effect=[ValueError, True]) as refresh, \
             mock.patch.object(search, "_load_starter"), \
             mock.patch.object(search.time, "sleep", side_effect=[None, Enough]) as sleep, \
             self.assertLogs("pages.search", "ERROR"), self.assertRaises(Enough):
            search._keep_fresh()
        self.assertEqual(refresh.call_count, 2)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [search.RETRY_SECONDS, search.REFRESH_SECONDS])


class SearchStarterTests(SearchTestCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.starter = Path(folder.name) / "search_index.db"
        patch = mock.patch.object(search, "STARTER", self.starter)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_new_start_searches_with_it_then_reads_only_what_changed(self):
        search.save_starter()
        search._index = None
        search._load_starter()
        self.assertTrue(self.urls("intersect_ray_1d"))
        self.files["cnns.md"] = CNNS.replace("quokkaword", "zebra")
        with mock.patch.object(search, "_headings", wraps=search._headings) as headings:
            search.refresh()
        self.assertEqual(headings.call_count, 1)
        self.assertTrue(self.urls("zebra"))

    def test_missing_or_broken_it_is_not_used(self):
        search._load_starter()  # there is none
        self.assertIsNone(search._index)
        search.save_starter()
        good = self.starter.read_bytes()
        other = sqlite3.connect(":memory:")
        other.execute("CREATE TABLE sections(another, layout)")
        for broken in (b"", b"not a database", good[: len(good) // 2], good[:4096] + b"\xff" * 8192 + good[12288:], other.serialize()):
            search._index = None
            self.starter.write_bytes(broken)
            with self.assertLogs("pages.search", "WARNING"):
                search._load_starter()
            self.assertIsNone(search._index)
        search.refresh()
        self.assertTrue(self.urls("intersect_ray_1d"))


@override_settings(STORAGES=PLAIN_STATIC)
class SearchPageTests(SimpleTestCase):
    def test_every_page_has_the_dialog_except_previews(self):
        for path, there in (("/faq/", True), ("/pr-preview/pr-7/ch0/", False)):
            page = render_to_string("base.html", {"chapters": []}, request=RequestFactory().get(path))
            self.assertEqual(("search-button" in page, "search-dialog" in page), (there, there), path)
