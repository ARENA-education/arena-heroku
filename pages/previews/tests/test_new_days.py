"""A preview of a PR that changes config.yaml (a new day, a new chapter) takes its list of chapters and days from the
PR's copy: the site's own list is main's, where the new day has no page."""

import json
from unittest import mock

import yaml
from django.http import Http404
from django.test import SimpleTestCase, override_settings

from pages import views
from pages.previews import preview as previews

from .test_review import PLAIN_STATIC

OLD = {"id": "01_rays", "number": "0.1", "title": "Ray Tracing", "page_file": "01.md"}
NEW = {"id": "09_new_day", "number": "0.9", "title": "A Brand New Day", "page_file": "09.md"}
CHAPTER = {"title": "Fundamentals", "short_title": "Fundamentals", "color": "#000000", "icon": "book"}
# main: one chapter with one day. The PR: a new day in it, and a new chapter with a day of its own.
MAIN_CONFIG = {"chapters": {"ch0": {**CHAPTER, "sections": [OLD]}}}
PR_CONFIG = {"chapters": {
    "ch0": {**CHAPTER, "sections": [OLD, NEW]},
    "ch5_new": {**CHAPTER, "title": "A New Chapter", "short_title": "New", "sections": [
        {"id": "01_first", "number": "5.1", "title": "First Day of Five", "page_file": "51.md"}]},
}}
MANIFEST = {"pr": 7, "title": "A new day", "head_sha": "abc1234", "config": True,
            "pages": ["ch0/instructions/pages/09.md", "ch5_new/instructions/pages/51.md"]}


def main_chapters():
    from pages import chapters

    return chapters.chapters_from_config(MAIN_CONFIG)


@override_settings(STORAGES=PLAIN_STATIC)
class NewDayTests(SimpleTestCase):
    config_text = yaml.safe_dump(PR_CONFIG)
    manifest = MANIFEST

    def setUp(self):
        from pages import chapters

        previews._configs.clear()
        self.fetched = []
        own = main_chapters()

        def fetch(url):
            self.fetched.append(url)
            if url.endswith("/pr-7/preview.json"):
                return json.dumps(self.manifest)
            if url.endswith("/pr-7/infrastructure/core/config.yaml"):
                return self.config_text
            if url.endswith("/pr-7/ch0/instructions/pages/09.md"):
                return "# A Brand New Day\n\nText of the new day."
            if url.endswith("/pr-7/ch5_new/instructions/pages/51.md"):
                return "# First Day of Five\n\nText of the new chapter."
            if url.endswith("/refs/heads/main/ch0/instructions/pages/01.md"):
                return "# Rays\n\nText from main."
            raise Http404(url)

        for patcher in (
            mock.patch.object(views, "_fetch_text", side_effect=fetch),
            mock.patch.object(views, "_try_read_local_arena", return_value=None),
            mock.patch.object(views, "get_all_chapters", side_effect=lambda: chapters.chapter_list(own)),
            mock.patch.object(views, "get_chapter", side_effect=lambda c: own.get(c)),
            mock.patch.object(views, "get_section",
                              side_effect=lambda c, s: next((x for x in own.get(c, {"sections": []})["sections"] if x["id"] == s), None)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_new_day_has_a_page_in_the_preview_and_not_on_the_live_site(self):
        page = self.client.get("/pr-preview/pr-7/ch0/09_new_day/")
        self.assertContains(page, "Text of the new day.")
        self.assertEqual(self.client.get("/ch0/09_new_day/").status_code, 404)
        api = self.client.get("/pr-preview/pr-7/api/ch0/09_new_day/")
        self.assertIn("Text of the new day.", api.json()["subsections"][0]["html"])
        self.assertEqual(self.client.get("/api/ch0/09_new_day/").status_code, 404)

    def test_the_previews_index_and_navigation_list_it(self):
        index = self.client.get("/pr-preview/pr-7/")
        self.assertContains(index, 'href="/pr-preview/pr-7/ch0/09_new_day/"')
        self.assertContains(index, 'href="/pr-preview/pr-7/ch5_new/01_first/"')
        self.assertNotContains(index, "does not change any page")
        old_page = self.client.get("/pr-preview/pr-7/ch0/01_rays/")
        self.assertContains(old_page, "A Brand New Day", msg_prefix="the sidebar of the chapter's other pages")
        self.assertContains(old_page, "Text from main.", msg_prefix="a page the PR leaves alone is main's")
        self.assertNotContains(self.client.get("/ch0/01_rays/"), "A Brand New Day")

    def test_a_new_chapter(self):
        self.assertContains(self.client.get("/pr-preview/pr-7/ch5_new/01_first/"), "Text of the new chapter.")
        self.assertContains(self.client.get("/pr-preview/pr-7/ch5_new/"), "First Day of Five")
        self.assertEqual(self.client.get("/ch5_new/").status_code, 404)

    def test_a_pr_that_leaves_config_alone_has_mains_list(self):
        self.manifest = {**MANIFEST, "config": False}
        self.assertEqual(self.client.get("/pr-preview/pr-7/ch0/09_new_day/").status_code, 404)
        self.assertEqual(self.client.get("/pr-preview/pr-7/ch0/01_rays/").status_code, 200)
        self.assertFalse([u for u in self.fetched if u.endswith("config.yaml")], "its config.yaml isn't asked for")

    def test_a_page_no_day_leads_to_is_named_on_the_index(self):
        self.assertNotContains(self.client.get("/pr-preview/pr-7/"), "nothing leads there")
        self.manifest = {**MANIFEST, "config": False}  # main's list of days, which has none of the new ones
        index = self.client.get("/pr-preview/pr-7/")
        self.assertContains(index, "<code>09.md</code>")
        self.assertNotContains(index, "does not change any page")

    def test_a_config_that_cannot_be_used_falls_back_to_mains_list(self):
        for bad in ("{{{ not yaml", "- a list", "chapters: 7", "chapters: {ch0: {sections: [no-id]}}",
                    "chapters: {ch0: {sections: [{title: no id}]}}", "x" * 1_000_001, ""):
            self.config_text = bad
            previews._configs.clear()
            with self.assertLogs("pages.previews.preview", level="WARNING"):
                self.assertEqual(self.client.get("/pr-preview/pr-7/ch0/01_rays/").status_code, 200, bad[:30])
            self.assertEqual(self.client.get("/pr-preview/pr-7/ch0/09_new_day/").status_code, 404, bad[:30])

    def test_a_missing_config_falls_back_too(self):
        with mock.patch.object(previews, "CONFIG_PATH", "infrastructure/core/missing.yaml"), \
                self.assertLogs("pages.previews.preview", level="WARNING"):
            self.assertEqual(self.client.get("/pr-preview/pr-7/ch0/01_rays/").status_code, 200)

    def test_the_config_is_parsed_once_for_the_same_text(self):
        with mock.patch.object(previews.yaml, "safe_load", wraps=yaml.safe_load) as load:
            for _ in range(3):
                self.client.get("/pr-preview/pr-7/ch0/09_new_day/")
        self.assertEqual(load.call_count, 1)
