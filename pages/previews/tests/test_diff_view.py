"""The diff view's controls in the preview banner (the view itself is static/previews/js/diff.js, in the browser)."""

import re
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase, override_settings

from pages import views
from pages.previews import preview as previews

from .test_review import PLAIN_STATIC

STATIC = Path(__file__).resolve().parents[1] / "static" / "previews"
PREVIEW = {"pr": 7, "title": "T", "head_sha": "a" * 40, "pages": [], "notebooks": [], "source_maps": [], "masters": [],
           "config": False, "base_path": "/pr-preview/pr-7", "pr_url": "https://github.com/x/y/pull/7"}


@override_settings(STORAGES=PLAIN_STATIC)
class DiffControlsTests(SimpleTestCase):
    def banner(self) -> str:
        with mock.patch.object(views, "get_all_chapters", return_value=[]), \
             mock.patch.object(previews, "get_preview", return_value={**PREVIEW}):
            page = self.client.get("/pr-preview/pr-7/").content.decode()
        return re.search(r'<span id="diff-controls".*?</span>\s*<button', page, re.S).group(0)

    def test_the_boxes(self):
        boxes = re.findall(r'<input type="checkbox" id="([a-z-]+)"( checked)? />\s*([^<]+)</label>', self.banner())
        self.assertEqual(boxes, [("diff-toggle", "", "diff vs main"), ("diff-one", "", "in one column"),
                                 ("diff-sync", " checked", "sync scroll"), ("diff-hide", "", "hide unchanged")])

    def test_in_one_column_says_what_it_shows(self):
        title = re.search(r'<label id="diff-one-label" title="([^"]+)"', self.banner()).group(1)
        self.assertIn("one column", title)
        self.assertIn("red", title)
        self.assertIn("green", title)

    def test_it_is_offered_only_with_the_diff_and_takes_sync_scrolls_place(self):
        css = (STATIC / "css" / "previews.css").read_text()
        self.assertRegex(css, r"#diff-one-label \{\s*display: none;")
        self.assertRegex(css, r"#diff-controls:has\(#diff-toggle:checked\) #diff-one-label \{\s*display: inline-flex;")
        self.assertIn("html.diff-open:not(.diff-pr-only):not(.diff-one-column) #diff-sync-label", css)
        # main's column is built for the diff and not shown, as with "hide unchanged" alone
        self.assertRegex(css, r"html\.diff-one-column \.diff-col-base,\s*html\.diff-one-column \.diff-col-head \{\s*display: none;")

    def test_a_link_or_a_picture_that_changed_is_a_change(self):
        diff = (STATIC / "js" / "diff.js").read_text()
        self.assertIn('.trim() + targets(el);', diff, "a block is compared by its text and where its links and pictures point")
        self.assertIn('querySelectorAll("[src], [href]")', diff, "embedded plots (<embed>, <iframe>) too")
        self.assertIn(r"learn\.arena\.education|\/pr-preview\/pr-\d+)(?=\/chapter)", diff, "a preview's links to other days stay in it")

    def test_a_contents_link_opens_the_fold_its_heading_is_in(self):
        diff = (STATIC / "js" / "diff.js").read_text()
        self.assertIn('ev.target.closest(".toc-link")', diff)
        self.assertIn('if (at) { at.click(); to.scrollIntoView({ behavior: "instant" }); }', diff)

    def test_the_copy_button_leaves_out_what_one_column_struck_out(self):
        sidebar = (Path(views.__file__).parent / "static" / "js" / "right-sidebar.js").read_text()
        self.assertIn("querySelectorAll('.diff-gone').forEach(e => e.remove());", sidebar)

    def test_the_script_and_the_review_tools_know_it(self):
        diff = (STATIC / "js" / "diff.js").read_text()
        for name in ('getElementById("diff-one")', '"arena.diffOne"', 'classList.toggle("diff-one-column", oneColumn)',
                     'classList.remove("diff-open", "diff-pr-only", "diff-one-column")'):
            self.assertIn(name, diff)
        # what the one-column view puts in the PR's column from main is not a block of the PR to comment on
        self.assertIn('node.classList.contains("diff-from-main")', (STATIC / "js" / "review.js").read_text())
        self.assertRegex((STATIC / "css" / "previews.css").read_text(), r"del\.diff-gone, \.diff-from-main \{[^}]*user-select: none;")

    def test_the_columns_are_levelled_by_what_shows_and_again_when_one_changes_height(self):
        diff = (STATIC / "js" / "diff.js").read_text()
        for name in ('matches(".diff-spacer, .code-copy-button")', "checkVisibility()", "new ResizeObserver("):
            self.assertIn(name, diff)
