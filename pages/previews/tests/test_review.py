"""Tests for PR-preview review comments (review.py) and the split preview origin (hosts.py)."""

import json
import os
import re
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, override_settings

from pages import views
from pages.previews import preview as previews
from pages.previews import review

MASTER = "infrastructure/chapters/chapter0_fundamentals/master_0_1.py"
HEAD_SHA = "a" * 40

# A master file: a markdown cell (lines 5-9 with its r''' wrapper) and a code cell (lines 15-16)
MERGED = """\
# ! CELL TYPE: markdown
# ! FILTERS: []
# ! TAGS: []

r'''
# Rays

Light travels in **straight** lines.
'''

# ! CELL TYPE: code
# ! FILTERS: []
# ! TAGS: []

def ray(x):
    return x
""".splitlines()

# The same file at the PR's head, before main added two lines at the top: everything is 2 lines earlier
HEAD = MERGED[2:]
# The PR changed line 6 of its head ("Light travels..."): a hunk of head lines 3-9
PATCH = "@@ -3,6 +3,7 @@ x\n context\n"


# Two exercises with the same difficulty box (lines 8-13 and 25-30): the six lines, and the blank ones around them,
# are the same in both
BOX = ["> ```yaml", "> Difficulty: 1", "> Importance: 3", "> ", "> You should spend up to ~5 minutes on this exercise.", "> ```"]
TWINS = ["# ! CELL TYPE: markdown", "# ! FILTERS: []", "# ! TAGS: []", "", "r'''", "### Exercise - implement `MLP`", "",
         *BOX, "", "Use `gelu`.", "'''", "",
         "# ! CELL TYPE: markdown", "# ! FILTERS: []", "# ! TAGS: []", "", "r'''", "### Exercise - implement `GatedMLP`", "",
         *BOX, "", "Use `silu`.", "'''"]


def twins(lines=TWINS):
    preview = {"pr": 7, "head_sha": HEAD_SHA, "masters": [MASTER]}
    ctx = review.ReviewContext(preview, lambda path: "\n".join(lines))
    ctx._files = {MASTER: {"filename": MASTER, "status": "added"}}
    ctx._maps[MASTER] = (lines, lines, review._LineMap(lines, lines))
    return ctx


def harder(start):
    """An edit to the difficulty box at these lines: Difficulty 1 -> 2."""
    return {"kind": "suggestion", "path": MASTER, "start": start, "end": start + 5,
            "replacement": "\n".join(BOX).replace("Difficulty: 1", "Difficulty: 2")}


def context(head=HEAD, patch=PATCH):
    preview = {"pr": 7, "head_sha": HEAD_SHA, "masters": [MASTER]}
    ctx = review.ReviewContext(preview, lambda path: "\n".join(MERGED))
    ctx._files = {MASTER: {"filename": MASTER, "patch": patch}}
    ctx._maps[MASTER] = (MERGED, head, review._LineMap(MERGED, head))
    return ctx


class LineHelpersTests(SimpleTestCase):
    def test_changed_span(self):
        old = ["a", "b", "c"]
        self.assertEqual(review.changed_span(old, ["a", "B", "c"]), (1, 2, 1, 2))
        self.assertEqual(review.changed_span(old, ["a", "b", "x", "c"]), (1, 2, 1, 3), "an insertion takes the line before")
        self.assertEqual(review.changed_span(old, ["x", "a", "b", "c"]), (0, 1, 0, 2), "at the start, the line after")
        self.assertEqual(review.changed_span(old, ["a", "c"]), (1, 2, 1, 1))

    def test_diff_hunks(self):
        patch = "@@ -1,3 +1,4 @@\n a\n+b\n@@ -20 +21 @@\n-x\n+y\n@@ -40,2 +41,0 @@\n-gone\n"
        self.assertEqual(review.diff_hunks(patch), [(1, 4), (21, 21)])
        self.assertEqual(review.diff_hunks(None), [])

    def test_cell_content_range_skips_the_wrapper(self):
        self.assertEqual(review.cell_content_range(MERGED, 5, 9), (6, 8))
        self.assertIsNone(review.cell_content_range(["", "r'''", "'''"], 1, 3))

    def test_line_map_follows_lines_main_added(self):
        line_map = review._LineMap(MERGED, HEAD)
        self.assertEqual(line_map.head_range(6, 8), (4, 6))
        self.assertEqual(line_map.to_merged[4], 6)

    def test_quote_lines_matches_rendered_text_to_markdown(self):
        lines = ["# Rays", "", "Light travels in **straight** lines."]
        self.assertEqual(review.quote_lines(lines, "travels in straight"), (2, 2))
        self.assertIsNone(review.quote_lines(lines, "not on the page"))


class LocateAndBuildTests(SimpleTestCase):
    def test_locate_maps_the_cell_to_the_head(self):
        where = context().locate(MASTER, 5, 9)
        self.assertEqual((where["head_start"], where["head_end"]), (4, 6))
        self.assertEqual(where["lines"], ["# Rays", "", "Light travels in **straight** lines."])
        self.assertTrue(where["in_diff"])

    def test_suggestion_in_the_diff_is_a_one_click_suggestion_on_just_the_changed_line(self):
        where = context().locate(MASTER, 5, 9)
        item = {"kind": "suggestion", "body": "Bold?", "replacement": "# Rays\n\nLight travels in straight lines."}
        planned = review.build_comment(item, where)
        self.assertEqual(planned["mode"], "line")
        self.assertEqual(planned["comment"]["line"], 6)
        self.assertNotIn("start_line", planned["comment"])
        self.assertIn("```suggestion\nLight travels in straight lines.\n```", planned["comment"]["body"])

    def test_suggestion_outside_the_diff_is_a_file_comment_with_the_change(self):
        where = context(patch="@@ -40,2 +40,3 @@\n").locate(MASTER, 5, 9)
        item = {"kind": "suggestion", "replacement": "# Rays\n\nLight travels in straight lines."}
        planned = review.build_comment(item, where)
        self.assertEqual(planned["mode"], "file")
        body = planned["comment"]["body"]
        self.assertTrue(body.startswith("**Line 6**"))
        self.assertIn("-Light travels in **straight** lines.\n+Light travels in straight lines.", body)
        self.assertIn("<!-- arena-preview: L6-L6 -->", body)

    def test_an_edit_with_no_text_removes_its_block(self):
        """Emptying the editor is an edit: the block's lines go. GitHub removes the lines a suggestion with nothing
        in it is on (the review of a draft with such an edit was refused: "an edit needs a change")."""
        where = context().locate(MASTER, 5, 9)
        planned = review.build_comment({"kind": "suggestion", "replacement": ""}, where)
        self.assertTrue(planned["is_suggestion"])
        self.assertEqual((planned["mode"], planned["lines"]), ("line", (4, 6)))
        self.assertEqual(planned["comment"]["body"], "```suggestion\n```")
        self.assertEqual((planned["comment"]["start_line"], planned["comment"]["line"]), (4, 6))
        shown = review.display({"kind": "suggestion", "replacement": ""}, planned)
        self.assertEqual([sign for sign, _ in shown["diff"]], ["-", "-", "-"], "removed lines, and nothing put in")
        # outside the PR's diff: the change to make by hand has only removed lines
        outside = review.build_comment({"kind": "suggestion", "replacement": ""}, context(patch="@@ -40,2 +40,3 @@\n").locate(MASTER, 5, 9))
        self.assertEqual(outside["mode"], "file")
        changed = [l for l in outside["comment"]["body"].split("\n") if l[:1] in "+-" and l[1:].strip()]
        self.assertEqual(changed, ["-# Rays", "-Light travels in **straight** lines."])

    def test_removing_some_lines_of_a_block_is_a_suggestion_with_nothing_in_it(self):
        where = context().locate(MASTER, 5, 9)
        planned = review.build_comment({"kind": "suggestion", "replacement": "# Rays\n"}, where)
        self.assertEqual((planned["mode"], planned["lines"]), ("line", (6, 6)))
        self.assertEqual(planned["comment"]["body"], "```suggestion\n```")

    def formula_where(self, lines):
        return {"path": MASTER, "lines": lines, "cell_type": "markdown", "anchored": True, "head_start": 10,
                "merged_start": 10, "hunks": [(1, 99)]}

    def shown(self, old, new):
        item = {"kind": "suggestion", "replacement": "\n".join(new)}
        return review.display(item, review.build_comment(item, self.formula_where(old)))

    def test_a_change_inside_display_maths_shows_the_whole_formula_before_and_after(self):
        """The changed line of a $$ ... $$ block has no $ on it, so it can't be drawn by itself (an edit to one
        showed as text however the page's tick box was set). The page gets the whole formula, as it was and as it
        will be, and which of the lines of text each stands for."""
        old = ["$$", "\\text{RMSNorm}(x) = \\frac{x}{r} \\odot w", "$$"]
        shown = self.shown(old, ["$$", "\\text{RMSNorm}(\\mathbf{x}) = \\frac{\\mathbf{x}}{r} \\odot \\mathbf{w}", "$$"])
        self.assertEqual(shown["diff"], [(" ", "$$"), ("-", old[1]), ("+", "\\text{RMSNorm}(\\mathbf{x}) = \\frac{\\mathbf{x}}{r} \\odot \\mathbf{w}"), (" ", "$$")])
        rows = [(r["sign"], r["text"], r["block"], r.get("formula", False)) for r in shown["rows"]]
        self.assertEqual(rows, [
            (" ", "$$", "o0", False),
            ("-", old[1], "o0", False),
            ("-", "$$" + old[1] + "$$", "o0", True),
            ("+", "\\text{RMSNorm}(\\mathbf{x}) = \\frac{\\mathbf{x}}{r} \\odot \\mathbf{w}", "n0", False),
            ("+", "$$\\text{RMSNorm}(\\mathbf{x}) = \\frac{\\mathbf{x}}{r} \\odot \\mathbf{w}$$", "n0", True),
            (" ", "$$", "o0", False),
        ])
        self.assertTrue(shown["prose"])

    def test_one_line_of_a_long_formula_changed_still_shows_it_whole(self):
        old = ["Before.", "", "$$", "\\begin{aligned}", "a &= b \\\\", "c &= d", "\\end{aligned}", "$$", "", "After."]
        new = old[:5] + ["c &= e"] + old[6:]
        formulas = [r for r in self.shown(old, new)["rows"] if r.get("formula")]
        self.assertEqual([(r["sign"], r["text"]) for r in formulas], [
            ("-", "$$\\begin{aligned}\na &= b \\\\\nc &= d\n\\end{aligned}$$"),
            ("+", "$$\\begin{aligned}\na &= b \\\\\nc &= e\n\\end{aligned}$$"),
        ])
        rows = self.shown(old, new)["rows"]
        self.assertTrue(all(r["block"] for r in rows), "the lines around it shown as text are lines of the formula too")

    def test_formulas_added_removed_and_in_a_quote(self):
        added = self.shown(["Text."], ["Text.", "", "$$", "x = 1", "$$"])["rows"]
        self.assertEqual([(r["sign"], r["text"]) for r in added if r.get("formula")], [("+", "$$x = 1$$")])
        removed = self.shown(["Text.", "", "$$", "x = 1", "$$"], ["Text."])["rows"]
        self.assertEqual([(r["sign"], r["text"]) for r in removed if r.get("formula")], [("-", "$$x = 1$$")])
        cut = self.shown(["$$", "x = 1 \\\\", "y = 2", "$$"], ["$$", "x = 1 \\\\", "$$"])["rows"]
        self.assertEqual([(r["sign"], r["text"]) for r in cut if r.get("formula")],
                         [("-", "$$x = 1 \\\\\ny = 2$$"), ("+", "$$x = 1 \\\\$$")], "a line taken out: what is left is shown too")
        quoted = self.shown(["> $$", "> x = 1", "> $$"], ["> $$", "> x = 2", "> $$"])["rows"]
        self.assertEqual([r["text"] for r in quoted if r.get("formula")], ["$$x = 1$$", "$$x = 2$$"])
        one_line = self.shown(["$$x = 1$$"], ["$$x = 2$$"])["rows"]
        self.assertFalse(any(r.get("formula") or r["block"] for r in one_line), "a formula on one line is drawn where it is")

    def test_in_a_code_cell_nothing_is_a_formula(self):
        item = {"kind": "suggestion", "replacement": "$$\ny = 2\n$$"}
        where = {**self.formula_where(["$$", "x = 1", "$$"]), "cell_type": "code"}
        shown = review.display(item, review.build_comment(item, where))
        self.assertFalse(shown["prose"] or any(r.get("formula") or r["block"] for r in shown["rows"]))

    def test_suggestion_whose_text_has_fences_gets_a_longer_fence(self):
        where = context().locate(MASTER, 5, 9)
        item = {"kind": "suggestion", "replacement": "# Rays\n\n```python\nx\n```"}
        self.assertIn("````suggestion\n", review.build_comment(item, where)["comment"]["body"])

    def test_comment_goes_on_the_part_of_the_cell_in_the_diff(self):
        where = context(patch="@@ -5,2 +5,2 @@\n").locate(MASTER, 5, 9)
        planned = review.build_comment({"kind": "comment", "body": "Hm"}, where)
        self.assertEqual((planned["mode"], planned["comment"]["start_line"], planned["comment"]["line"]), ("line", 5, 6))

    def github(self, asked=None, others=0, **master):
        """GitHub's answers about PR 7: what its commit HEAD_SHA changes, and what it changes by now (line 6)."""
        def answer(path, accept=None, **kwargs):
            if asked is not None:
                asked.append((path.split("/7", 1)[-1] if "/pulls/" in path else path.rsplit("/", 1)[-1], accept))
            if accept:
                return (f"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\ndiff --git a/{MASTER} b/{MASTER}\n"
                        f"index 1..2 100644\n--- a/{MASTER}\n+++ b/{MASTER}\n{PATCH}")
            if "/compare/" in path:
                more = [{"filename": f"{n}.png", "status": "added"} for n in range(others)]
                return {"files": [{"filename": MASTER, "status": "modified", **master}, *more]}
            if "/files" in path:
                return [{"filename": MASTER, "status": "modified", "patch": "@@ -6,1 +6,1 @@"}]
            return {"head": {"sha": "b" * 40}, "base": {"ref": "main"}}

        return mock.patch.object(review, "_github_get", side_effect=answer)

    def test_a_comment_is_on_the_diff_of_the_commit_the_preview_shows(self):
        """The PR may have been pushed since: until the preview is rebuilt its lines are the older commit's."""
        for others, line in ((0, 4), (299, 6)):  # (GitHub lists at most 300 files of one commit: then the latest's)
            ctx = context()
            ctx._files = None
            with self.github(others=others, patch="@@ -4,1 +4,1 @@"):
                planned = review.build_comment({"kind": "comment", "body": "Hm"}, ctx.locate(MASTER, 5, 9))
            self.assertEqual((planned["mode"], planned["comment"]["line"]), ("line", line))

    def test_a_long_change_that_github_lists_without_its_lines_is_read_from_the_diff(self):
        """(It takes comments and suggestions on such a file all the same.)"""
        asked, ctx = [], context()
        ctx._files = None
        with self.github(asked):
            self.assertEqual(ctx.locate(MASTER, 5, 9), context().locate(MASTER, 5, 9))
        change = f"main...{HEAD_SHA}"
        self.assertEqual(asked, [("", None), (f"{change}?per_page=1", None), (change, "application/vnd.github.diff")])

    def test_comment_with_a_quote_goes_on_the_quoted_line(self):
        where = context(patch="@@ -1,9 +1,9 @@\n").locate(MASTER, 5, 9)
        planned = review.build_comment({"kind": "comment", "body": "Why?", "quote": "straight lines"}, where)
        self.assertEqual(planned["comment"]["line"], 6)
        self.assertTrue(planned["comment"]["body"].startswith("> straight lines\n\nWhy?"))

    def test_selected_code_is_quoted_as_code_on_the_line_it_was_selected_on(self):
        """(A name is on many lines. As text, __init__ is bold on GitHub, and @t.no_grad() calls the person named t.)"""
        where = context(patch="@@ -1,14 +1,14 @@\n").locate(MASTER, 14, 16)
        item = {"kind": "comment", "path": MASTER, "start": 14, "end": 16, "body": "Why?", "quote": "x"}
        for line, on in (({"line": "    return x"}, 14), ({}, 13)):  # (without it, from an older draft: the first line)
            draft = review.parse_draft(json.dumps({"items": [{**item, **line}]}))
            planned = review.build_comment(draft["items"][0], where)["comment"]
            self.assertEqual((planned["line"], planned["body"]), (on, "> ```python\n> x\n> ```\n\nWhy?"))

    def test_lines_main_changed_since_are_not_anchored(self):
        head = MERGED[2:5] + ["Light travels in curves."] + MERGED[8:]
        where = context(head=head).locate(MASTER, 5, 9)
        self.assertFalse(where["anchored"])
        planned = review.build_comment({"kind": "comment", "body": "x"}, where)
        self.assertEqual(planned["mode"], "file")
        self.assertIn("main has changed these lines since", planned["comment"]["body"])
        self.assertNotIn("arena-preview", planned["comment"]["body"], "the lines it names aren't the pull request's")

    def test_a_comment_on_the_whole_file_is_shown_at_the_lines_it_names(self):
        """GitHub says line 1 of each of them."""
        posted = {"id": 1, "path": MASTER, "subject_type": "file", "line": 1, "original_commit_id": HEAD_SHA, "user": {"login": "x"},
                  "body": "**Line 6**\n\nWhy?\n\n<!-- arena-preview: L6-L6 -->", "html_url": "", "created_at": "2026-12-24T00:00:00Z"}
        for row, lines, outdated in ((posted, [8], 0), ({**posted, "original_commit_id": "b" * 40}, [], 1),
                                     ({**posted, "body": "Written on GitHub"}, [], 1)):
            with mock.patch.object(review, "_github_get", return_value=[row]):
                shown = review.existing_comments(context())
            self.assertEqual(([t["merged_line"] for t in shown["threads"]], shown["outdated"]), (lines, outdated))

    def test_comments_from_github_are_threads_on_their_lines_with_their_answers(self):
        def said(number, **more):
            return {"id": number, "path": MASTER, "line": None, "created_at": f"2026-01-0{number}", "body": "<script>",
                    "body_html": "<p>clean</p>", **more}

        first = mock.Mock(links={"next": {"url": "https://api.example/page2"}})  # (GitHub gives them a page at a time)
        first.json.return_value = [said(1, line=6), said(3, in_reply_to_id=1), said(4, path="README.md", line=6)]
        second = mock.Mock(links={})
        second.json.return_value = [said(2, in_reply_to_id=1), said(5), said(6, in_reply_to_id=4)]
        with mock.patch.dict(review._api_cache, clear=True), \
                mock.patch.object(review.requests, "get", side_effect=[first, second]):
            got = review.existing_comments(context())
        # (line 6 of the pull request's file is line 8 of the preview's: main has added two lines above it)
        self.assertEqual([(t["id"], t["merged_line"], t["html"], [r["id"] for r in t["replies"]]) for t in got["threads"]],
                         [(1, 8, "<p>clean</p>", [2, 3])])
        self.assertEqual(got["outdated"], 1, "number 5: its line has changed since, so GitHub gives none")

    def test_changed_lines_that_start_with_dashes_or_pluses_are_shown(self):
        where = {"path": MASTER, "lines": ["<!-- a", "-->", "b"], "anchored": True, "head_start": 5, "merged_start": 5}
        body = review.build_comment({"kind": "suggestion", "replacement": "b\n++ c"}, where)["comment"]["body"]
        self.assertIn("-<!-- a\n--->\n b\n+++ c\n", body)
        self.assertEqual(review.file_diff(MASTER, "-->\nb", "b\n++ c"), [("@", "@@ -1,2 +1,2 @@"), ("-", "-->"), (" ", "b"), ("+", "++ c")])

    def test_only_the_previews_master_files(self):
        with self.assertRaises(views.Http404):
            context().locate("infrastructure/chapters/other/master_9_9.py", 1, 3)


class BeforeThePrTests(SimpleTestCase):
    """"Undo the PR's change": a part of the page as it was before the pull request, read back from its diff."""

    BASE = ["# Title", "", "First line of a paragraph,", "its second line,", "and its third.", "", "Old text.", "", "Gone paragraph.", "",
            "Kept.", "", "def f():", "    return 1", "", "End."]
    HEAD = ["# Title", "", "its second line, changed,", "and its third.", "", "New text,", "on two lines.", "", "Kept.", "",
            "A paragraph the PR adds.", "", "def f():", "    return 2", "    # and a comment", "", "End."]
    PATCH = "\n".join([
        "@@ -1,16 +1,17 @@ header", " # Title", " ",
        "-First line of a paragraph,", "-its second line,", "+its second line, changed,", " and its third.", " ",
        "-Old text.", "+New text,", "+on two lines.", " ",
        "-Gone paragraph.", "-", " Kept.", " ",
        "+A paragraph the PR adds.", "+", " def f():",
        "-    return 1", "+    return 2", "+    # and a comment", " ", " End.",
    ])

    def before(self, first, last):
        return review.before_the_pr(self.HEAD, self.PATCH, first, last)

    def test_the_whole_file_undone_is_the_file_before(self):
        self.assertEqual(self.before(1, len(self.HEAD)), (self.BASE, ""))

    def test_a_part_at_a_time(self):
        self.assertEqual(self.before(3, 4)[0], ["First line of a paragraph,", "its second line,", "and its third."],
                         "a line changed, and one the PR took off the start of the paragraph")
        self.assertEqual(self.before(6, 7)[0], ["Old text."], "two lines where there was one")
        self.assertEqual(self.before(13, 15)[0], ["def f():", "    return 1"])
        self.assertEqual(self.before(1, 1)[0], ["# Title"], "nothing changed here")
        self.assertEqual(self.before(17, 17)[0], ["End."])
        self.assertEqual(self.before(11, 11)[0], [], "a paragraph the PR adds: before it, nothing")

    def test_what_the_pr_removed_next_to_a_part_comes_back_with_it(self):
        self.assertEqual(self.before(9, 9)[0], ["Gone paragraph.", "", "Kept."])

    def test_a_change_made_to_this_part_and_its_neighbour_in_one_go_cannot_be_undone_for_one(self):
        lines, why = self.before(6, 6)
        self.assertIsNone(lines)
        self.assertIn("together with the part next to it", why)

    def test_a_diff_of_another_version_of_the_file_is_refused(self):
        stale = self.HEAD[:8] + ["Kept, but edited since."] + self.HEAD[9:]
        lines, why = review.before_the_pr(stale, self.PATCH, 3, 4)
        self.assertIsNone(lines)
        self.assertIn("reload", why)

    def test_for_a_cell_of_the_preview(self):
        """Through the review context: the cell's lines at the PR's head, and GitHub's diff of the file."""
        quotes = "'" * 3
        patch = "\n".join(["@@ -3,6 +3,6 @@ x", " r" + quotes, " # Rays", " ", "-Light is a wave.", "+Light travels in **straight** lines.", " " + quotes, " "])
        self.assertEqual(context(patch=patch).before(MASTER, 5, 9), {"lines": ["# Rays", "", "Light is a wave."], "new": False})
        elsewhere = "\n".join(["@@ -12,3 +12,3 @@", " ", "-def ray(y):", "+def ray(x):", "     return x"])
        self.assertEqual(context(patch=elsewhere).before(MASTER, 5, 9), {"unchanged": True})
        added = context()
        added._files[MASTER] = {"filename": MASTER, "status": "added"}
        self.assertEqual(added.before(MASTER, 5, 9), {"lines": [], "new": True})
        huge = context()
        huge._files[MASTER] = {"filename": MASTER, "status": "modified"}
        self.assertIn("too large", huge.before(MASTER, 5, 9)["reason"])
        other = context()
        other._files = {}
        self.assertEqual(other.before(MASTER, 5, 9), {"unchanged": True})


class ParseDraftTests(SimpleTestCase):
    def draft(self, **item):
        return json.dumps({"items": [{"kind": "comment", "path": MASTER, "start": 1, "end": 2, "body": "x", **item}]})

    def test_good_draft(self):
        self.assertEqual(review.parse_draft(self.draft())["items"][0]["path"], MASTER)

    def test_an_edit_may_have_no_text(self):
        """It removes its block. (An edit with no "replacement" at all, and nothing said, is still refused.)"""
        item = review.parse_draft(self.draft(kind="suggestion", body="", replacement="", original="A paragraph."))["items"][0]
        self.assertEqual(item["replacement"], "")
        with self.assertRaisesMessage(ValueError, "an edit needs a change"):
            review.parse_draft(self.draft(kind="suggestion", body=""))

    def test_bad_drafts(self):
        for bad in [
            self.draft(kind="approve"),
            self.draft(path="../../etc/passwd"),
            self.draft(path=".github/workflows/x.yml"),
            self.draft(start=0),
            self.draft(start=5, end=2),
            self.draft(body="x" * (review.MAX_TEXT + 1)),
            self.draft(body=""),
            json.dumps({"items": []}),
            json.dumps([]),
        ]:
            with self.assertRaises(ValueError, msg=bad[:80]):
                review.parse_draft(bad)

    def test_too_many_items(self):
        item = {"kind": "comment", "path": MASTER, "start": 1, "end": 1, "body": "x"}
        with self.assertRaises(ValueError):
            review.parse_draft(json.dumps({"items": [item] * (review.MAX_ITEMS + 1)}))


class SourceMapTests(SimpleTestCase):
    """The page a preview shows is the PR's page; its marked copy is used only where it renders the same."""

    PAGE = "# Title\n\nFirst paragraph.\n\n```python\nx = 1\n```\n\n=== NEW CHAPTER ===\n\n# Second\n\nMore text.\n"
    SECTION = {"path": "ch0/instructions/pages/01_Rays.md", "number": "0.1"}
    PREVIEW = {"pr": 7, "pages": [SECTION["path"]], "notebooks": [], "source_maps": [SECTION["path"]], "head_sha": ""}

    def render(self, marked, preview=None):
        fetched = []

        def fetch(url):
            fetched.append(url)
            if marked is None:
                raise views.Http404("no such file")
            return marked

        with mock.patch.object(views, "_fetch_text", side_effect=fetch):
            previews._checked.clear()
            subsections = previews.parse_subsections(self.PAGE, self.SECTION, preview or self.PREVIEW)
        return subsections, fetched

    def test_markers_are_used_where_the_page_renders_the_same(self):
        marker = f"<!-- arena-src: {MASTER}#L5-L5 h=0123abcd -->"
        marked = self.PAGE.replace("First paragraph.", marker + "\n\nFirst paragraph.").replace("More text.", marker + "\n\nMore text.")
        subsections, fetched = self.render(marked)
        self.assertEqual([marker in s["html"] for s in subsections], [True, True])
        self.assertTrue(fetched[0].endswith("/pr-7/ch0/instructions/pages/01_Rays.srcmap.md"))
        self.assertEqual([s["id"] for s in subsections], [s["id"] for s in views._parse_subsections(self.PAGE)])

    def test_a_marker_that_changes_the_rendering_is_not_shown(self):
        marker = f"<!-- arena-src: {MASTER}#L5-L5 h=0123abcd -->"
        inside_code = self.PAGE.replace("x = 1", "x = 1\n\n" + marker + "\n").replace("More text.", marker + "\n\nMore text.")
        subsections, _ = self.render(inside_code)
        plain = views._parse_subsections(self.PAGE)
        self.assertEqual(subsections[0]["html"], plain[0]["html"], "the page's own rendering: no marker in its code block")
        self.assertIn(marker, subsections[1]["html"], "the other subsection is not affected")

    def test_a_marked_copy_with_other_text_is_not_shown(self):
        subsections, _ = self.render(self.PAGE.replace("First paragraph.", "Something else entirely."))
        self.assertIn("First paragraph.", subsections[0]["html"])
        self.assertNotIn("Something else", subsections[0]["html"])

    def test_no_marked_copy(self):
        plain = views._parse_subsections(self.PAGE)
        self.assertEqual(self.render(None)[0], plain, "listed, but missing: the page as it is")
        subsections, fetched = self.render("x", preview={**self.PREVIEW, "source_maps": []})
        self.assertEqual((subsections, fetched), (plain, []), "not listed: not asked for")


class SourceMarkerTests(SimpleTestCase):
    def test_markers_do_not_count_as_changes(self):
        for marker in (
            f"<!-- arena-src: {MASTER}#L1-L3 -->",  # a whole cell (older previews)
            f"<!-- arena-src: {MASTER}#L1-L3 h=0123abcd -->",  # one block, with the hash of its lines
            "<!-- arena-src: generated -->",  # a block the converter made
        ):
            marked = f"<p>A</p>\n\n{marker}\n\n<p>Same</p>"
            self.assertEqual(previews.comparable(marked), previews.comparable("<p>A</p>\n<p>Same</p>"))
            self.assertNotEqual(previews.comparable(marked), previews.comparable("<p>A</p>\n<p>Other</p>"))

    def test_other_comments_are_kept(self):
        page = "<p>A</p>\n<!-- an author's comment -->\n<p>B</p>"
        self.assertNotEqual(previews.comparable(page), previews.comparable("<p>A</p>\n<p>B</p>"))


# The manifest storage needs `collectstatic` output; tests render without it.
PLAIN_STATIC = {"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
                   STORAGES=PLAIN_STATIC)
class PostingFlowTests(SimpleTestCase):
    ENV = {"GITHUB_APP_CLIENT_ID": "Iv1.test", "GITHUB_APP_CLIENT_SECRET": "s3cret", "MAIN_SITE_URL": "",
           "PREVIEW_SITE_URL": ""}

    def setUp(self):
        cache.clear()
        review._STARTS._spent.clear()
        patcher = mock.patch.dict(os.environ, self.ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        ctx = context()
        patcher = mock.patch.object(review, "_context_for", return_value=ctx)
        patcher.start()
        self.addCleanup(patcher.stop)

    def start(self):
        draft = {"summary": "LGTM", "items": [
            {"kind": "suggestion", "path": MASTER, "start": 5, "end": 9,
             "replacement": "# Rays\n\nLight travels in straight lines."},
        ]}
        return self.client.post("/review/pr-7/start/", {"draft": json.dumps(draft), "back": "/pr-preview/pr-7/x/"})

    def test_confirm_page_shows_what_will_be_posted(self):
        resp = self.start()
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Suggestion · one-click commit")
        self.assertContains(resp, "Light travels in straight lines.")
        self.assertContains(resp, 'href="/pr-preview/pr-7/x/"')
        self.assertIn(f"arena-review-{resp.context['review_id']}", resp.cookies)

    def test_back_link_must_be_the_preview(self):
        draft = {"items": [{"kind": "comment", "path": MASTER, "start": 5, "end": 9, "body": "x"}]}
        resp = self.client.post("/review/pr-7/start/", {"draft": json.dumps(draft), "back": "https://evil.example/"})
        self.assertNotContains(resp, "evil.example")

    def authorize(self):
        resp = self.start()
        review_id = resp.context["review_id"]
        resp = self.client.post(f"/review/{review_id}/authorize/")
        self.assertEqual(resp.status_code, 302)
        return parse_qs(urlsplit(resp["Location"]).query)

    def test_authorize_redirects_to_github_with_pkce(self):
        query = self.authorize()
        self.assertEqual(query["client_id"], ["Iv1.test"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertTrue(query["state"][0] and query["code_challenge"][0])

    def test_authorize_needs_the_browser_that_started_the_review(self):
        resp = self.start()
        self.client.cookies.clear()
        resp = self.client.post(f"/review/{resp.context['review_id']}/authorize/")
        self.assertEqual(resp.status_code, 400)

    def test_two_reviews_at_once(self):
        """(two pull requests' previews in two tabs: the second Submit doesn't lock the first review out)"""
        first, second = self.start(), self.start()
        for resp in (first, second):
            resp = self.client.post(f"/review/{resp.context['review_id']}/authorize/")
            self.assertEqual(resp.status_code, 302)

    def test_a_review_kept_open_too_long_leads_back_to_the_preview(self):
        page = self.start().content.decode()
        cache.clear()
        action, form = re.search(r'action="(/review/[^"]+/authorize/)"(.*?)</form>', page, re.S).groups()
        resp = self.client.post(action, dict(re.findall(r'name="(back)" value="([^"]*)"', form)))
        self.assertContains(resp, 'href="/pr-preview/pr-7/x/"', status_code=400)

    def github(self, review_status=200):
        calls = []

        def post(url, **kwargs):
            calls.append(("POST", url, kwargs))
            resp = mock.Mock(ok=True, status_code=200)
            if url.endswith("/login/oauth/access_token"):
                resp.json.return_value = {"access_token": "ghu_token"}
            else:
                resp.ok = review_status < 400
                resp.status_code = review_status
                resp.json.return_value = {"html_url": "https://github.com/r/pull/7#review", "message": "nope"}
            return resp

        def delete(url, **kwargs):
            calls.append(("DELETE", url, kwargs))
            return mock.Mock(status_code=204)

        nothing_yet = mock.Mock(ok=True, status_code=200)  # the pull request's comments, read before posting
        nothing_yet.json.return_value = []
        return calls, mock.patch.multiple(review.requests, post=mock.DEFAULT, delete=mock.DEFAULT,
                                          get=mock.Mock(return_value=nothing_yet)), post, delete

    def test_callback_posts_the_review_and_revokes_the_token(self):
        state = self.authorize()["state"][0]
        calls, patcher, post, delete = self.github()
        with patcher as mocks:
            mocks["post"].side_effect, mocks["delete"].side_effect = post, delete
            resp = self.client.get("/review/github/callback/", {"code": "c0de", "state": state}, follow=True)
        self.assertContains(resp, "Posted 1 comment to pull request #7")
        self.assertContains(resp, "It&#x27;s on GitHub now, under your name, and it&#x27;ll show")
        exchange = calls[0][2]["data"]
        self.assertEqual((exchange["code"], exchange["client_secret"]), ("c0de", "s3cret"))
        self.assertTrue(exchange["code_verifier"])
        posted = calls[1][2]["json"]
        self.assertEqual((posted["event"], posted["commit_id"], posted["body"]), ("COMMENT", HEAD_SHA, "LGTM"))
        self.assertEqual(posted["comments"][0]["line"], 6)
        self.assertEqual(calls[1][2]["headers"]["Authorization"], "Bearer ghu_token")
        self.assertEqual(calls[-1][0], "DELETE")
        self.assertTrue(calls[-1][1].endswith("/applications/Iv1.test/grant"), "the authorization goes, not just the token")
        self.assertEqual(calls[-1][2]["json"], {"access_token": "ghu_token"})

    def test_token_is_revoked_even_when_posting_fails(self):
        state = self.authorize()["state"][0]
        calls, patcher, post, delete = self.github(review_status=422)
        with patcher as mocks:
            mocks["post"].side_effect, mocks["delete"].side_effect = post, delete
            resp = self.client.get("/review/github/callback/", {"code": "c0de", "state": state}, follow=True)
        self.assertContains(resp, "refused by GitHub (422)")
        self.assertEqual(calls[-1][0], "DELETE")

    def test_a_review_left_unfinished_on_github_is_named_with_the_way_out(self):
        """GitHub keeps one unsubmitted review for each person on a PR, and refuses another until it is submitted."""
        state = self.authorize()["state"][0]
        calls, patcher, post, delete = self.github(review_status=422)

        def refused(url, **kwargs):
            resp = post(url, **kwargs)
            if not url.endswith("/login/oauth/access_token"):
                resp.json.return_value = {"message": "Unprocessable Entity",
                                          "errors": ["User can only have one pending review per pull request"]}
            return resp

        with patcher as mocks:
            mocks["post"].side_effect, mocks["delete"].side_effect = refused, delete
            resp = self.client.get("/review/github/callback/", {"code": "c0de", "state": state}, follow=True)
        self.assertContains(resp, "Nothing was posted")
        self.assertContains(resp, "You have an unfinished review on pull request #7")
        self.assertContains(resp, 'href="https://github.com/ARENA-education/ARENA_materials/pull/7/files">Finish your review on GitHub')
        self.assertContains(resp, "still in your browser", count=1)
        self.assertNotContains(resp, "The usual cause")
        self.assertNotContains(resp, "Partly posted")
        self.assertContains(resp, "What you were submitting")
        self.assertEqual(calls[-1][0], "DELETE", "the token is taken back all the same")

    def test_comments_on_files_arent_tried_one_by_one_after_that_refusal(self):
        answer = mock.Mock(ok=False, status_code=422)
        answer.json.return_value = {"message": "Unprocessable Entity",
                                    "errors": ["User can only have one pending review per pull request"]}
        comment = lambda mode, n: {"mode": mode, "comment": {"path": MASTER, "body": str(n)}}
        pending = {"pr": 7, "head_sha": HEAD_SHA, "summary": "", "comments": [comment("line", 0)] + [comment("file", n) for n in range(5)]}
        nothing_yet = mock.Mock(ok=True, status_code=200)
        nothing_yet.json.return_value = []
        patcher = mock.patch.object(review.requests, "get", return_value=nothing_yet)
        patcher.start()
        self.addCleanup(patcher.stop)
        with mock.patch.object(review.requests, "post", return_value=answer) as post:
            result = review._post_review("ghu_token", pending)
        self.assertEqual((result["unfinished"], result["posted"], len(result["errors"]), post.call_count), (True, 0, 1, 1))
        pending["comments"] = pending["comments"][1:]  # nothing but comments on files: the first one's refusal says it
        with mock.patch.object(review.requests, "post", return_value=answer) as post:
            result = review._post_review("ghu_token", pending)
        self.assertEqual((result["unfinished"], post.call_count), (True, 1))
        answer.json.return_value = {"message": "Validation Failed", "errors": ["line must be part of the diff"]}
        with mock.patch.object(review.requests, "post", return_value=answer) as post:
            result = review._post_review("ghu_token", pending)
        self.assertEqual((result["unfinished"], post.call_count, len(result["errors"])), (False, 5, 5), "any other refusal: each is tried")

    def test_nothing_posted_isnt_called_partly_posted(self):
        state = self.authorize()["state"][0]
        calls, patcher, post, delete = self.github(review_status=422)
        with patcher as mocks:
            mocks["post"].side_effect, mocks["delete"].side_effect = post, delete
            resp = self.client.get("/review/github/callback/", {"code": "c0de", "state": state}, follow=True)
        self.assertContains(resp, "GitHub took none of your 1 comment on pull request #7")
        self.assertContains(resp, "The usual cause")
        self.assertContains(resp, "still in your browser")
        self.assertNotContains(resp, "Partly posted")
        self.assertNotContains(resp, "unfinished review")

    def test_callback_is_single_use_and_checks_state(self):
        state = self.authorize()["state"][0]
        calls, patcher, post, delete = self.github()
        with patcher as mocks:
            mocks["post"].side_effect, mocks["delete"].side_effect = post, delete
            self.assertEqual(self.client.get("/review/github/callback/", {"code": "c", "state": "wrong"}).status_code, 400)
            self.client.get("/review/github/callback/", {"code": "c", "state": state})
            again = self.client.get("/review/github/callback/", {"code": "c", "state": state})
        self.assertEqual(sum(1 for c in calls if c[1].endswith("/reviews")), 1)
        # (the review may be posted all the same: by the first answer, before the result's page expired)
        for page, status in ((again, 400), (self.client.get(f"/review/done/{'x' * 22}/"), 404)):
            self.assertContains(page, "Check the pull request", status_code=status)
            self.assertNotContains(page, "Nothing was posted", status_code=status)

    def test_posting_is_off_without_app_credentials(self):
        with mock.patch.dict(os.environ, {"GITHUB_APP_CLIENT_SECRET": ""}):
            resp = self.start()
            self.assertContains(resp, "Posting isn't set up on this site yet")
            self.assertEqual(self.client.post(f"/review/{resp.context['review_id']}/authorize/").status_code, 403)


@override_settings(STORAGES=PLAIN_STATIC)
class SplitOriginTests(SimpleTestCase):
    ENV = {"MAIN_SITE_URL": "https://learn.example", "PREVIEW_SITE_URL": "https://previews.example"}

    def test_preview_pages_move_to_the_preview_origin(self):
        with mock.patch.dict(os.environ, self.ENV):
            resp = self.client.get("/pr-preview/pr-7/", HTTP_HOST="learn.example")
        self.assertEqual(resp.status_code, 302, "not a permanent one, which browsers keep")
        self.assertEqual(resp["Location"], "https://previews.example/pr-preview/pr-7/")

    def test_the_preview_origin_serves_nothing_else(self):
        with mock.patch.dict(os.environ, self.ENV):
            for path in ["/", "/review/pr-7/start/", "/admin/", "/review/github/callback/?code=x"]:
                resp = self.client.get(path, HTTP_HOST="previews.example")
                self.assertEqual(resp.status_code, 302, path)
                self.assertEqual(resp["Location"], "https://learn.example" + path)

    def test_one_origin_when_unset(self):
        with mock.patch.dict(os.environ, {"MAIN_SITE_URL": "", "PREVIEW_SITE_URL": ""}), \
                mock.patch.object(previews, "get_preview", side_effect=views.Http404), \
                mock.patch.object(views, "get_all_chapters", return_value=[]):  # (the 404 page lists the chapters)
            self.assertEqual(self.client.get("/pr-preview/pr-7/").status_code, 404)


class CommitPlanningTests(SimpleTestCase):
    def where(self):
        return context().locate(MASTER, 5, 9)

    def test_cell_type(self):
        self.assertEqual(self.where()["cell_type"], "markdown")
        self.assertEqual(review.cell_type_at(MERGED, 15), "code")

    def test_an_edit_with_no_text_takes_its_lines_out_of_the_file(self):
        edit = review.plan_edit({"replacement": ""}, self.where())
        self.assertEqual((edit["old"], edit["new"]), (["# Rays", "", "Light travels in **straight** lines."], []))
        new, problems = review.apply_edits("\n".join(HEAD), [edit])
        self.assertEqual(problems, [])
        self.assertEqual(new.split("\n"), HEAD[:3] + HEAD[6:])

    def test_edit_applies_where_its_text_is_even_after_lines_moved(self):
        edit = review.plan_edit({"replacement": "# Rays\n\nLight travels in straight lines."}, self.where())
        text = "\n".join(["# new line", "# another"] + HEAD)
        new, problems = review.apply_edits(text, [edit])
        self.assertEqual(problems, [])
        self.assertIn("Light travels in straight lines.", new)
        self.assertNotIn("**straight**", new)
        self.assertEqual(len(new.split("\n")), len(text.split("\n")))

    def test_edit_whose_text_changed_is_a_conflict(self):
        edit = review.plan_edit({"replacement": "# Rays\n\nLight bends."}, self.where())
        text = "\n".join(HEAD).replace("**straight**", "*curved*")
        new, problems = review.apply_edits(text, [edit])
        self.assertEqual(new, text)
        self.assertIn("has changed since", problems[0])

    def test_context_picks_out_one_of_two_copies(self):
        edit = review.plan_edit({"replacement": "# Rays\n\nLight travels in straight lines."}, self.where())
        text = "\n".join(HEAD + ["", "Light travels in **straight** lines."])
        new, problems = review.apply_edits(text, [edit])
        self.assertEqual(problems, [])
        self.assertEqual(new.count("**straight**"), 1, "the copy without the heading above it stays")

    def plan(self, start, known=True):
        return review.plan_edit(harder(start), twins().locate(MASTER, start, start + 5), twins().sources(MASTER) if known else None)

    def test_the_same_lines_in_two_places_are_told_apart_by_what_is_around_them(self):
        """(two exercises' difficulty boxes: the two lines either side of "Difficulty: 1" are the same in both)"""
        text = "\n".join(TWINS)
        for start, other in ((8, 25), (25, 8)):
            edit = self.plan(start)
            self.assertEqual((edit["old"], edit["new"], edit["hint"]), (["> Difficulty: 1"], ["> Difficulty: 2"], start + 1))
            new, problems = review.apply_edits(text, [edit])
            self.assertEqual(problems, [])
            new = new.split("\n")
            self.assertEqual((new[start], new[other]), ("> Difficulty: 2", "> Difficulty: 1"))
            self.assertEqual(len(edit["before"]) + len(edit["after"]), 3 + 4, "no more lines than it takes: up to the heading")
        both, problems = review.apply_edits(text, [self.plan(8), self.plan(25)])
        self.assertEqual((problems, both.count("> Difficulty: 2"), both.count("> Difficulty: 1")), ([], 2, 0))

    def test_without_the_file_it_cant_tell_them_apart_and_says_so(self):
        _, problems = review.apply_edits("\n".join(TWINS), [self.plan(25, known=False)])
        self.assertEqual(problems, [f"{MASTER} line 26: the text you edited appears more than once"])

    def test_told_apart_in_a_later_version_of_the_file_too_and_never_by_guessing(self):
        edit = self.plan(25)
        moved = ["# a new first line", ""] + TWINS[:14] + ["Another line."] + TWINS[14:]
        new, problems = review.apply_edits("\n".join(moved), [edit])
        self.assertEqual(problems, [])
        self.assertEqual([i for i, line in enumerate(new.split("\n")) if line == "> Difficulty: 2"], [28])
        renamed = "\n".join(TWINS).replace("implement `GatedMLP`", "implement `silu`")  # the heading it was told by
        new, problems = review.apply_edits(renamed, [edit])
        self.assertEqual((new, len(problems)), (renamed, 1), "which of the two it was can't be known now: not placed")
        self.assertIn("has changed since", problems[0])

    def test_lines_to_tell_an_edit_apart(self):
        told = review._told_apart
        lines = ["a", "x", "b", "c", "x", "b", "d"]
        self.assertEqual(told(lines, 1, 2, 0, 0), (["a"], ["b"]), "the first x: a line more on each side, and it is the only one")
        self.assertEqual(told(lines, 4, 5, 0, 1), (["c"], ["b", "d"]))
        self.assertEqual(told(lines, 3, 4, 0, 0), ([], []), "c is there once: nothing more is taken")
        self.assertEqual(told(["x", "x", "x"], 1, 2, 0, 0), (["x"], ["x"]), "up to the whole file")
        self.assertEqual(told(["x", "y", "x", "y"], 0, 1, 0, 0), ([], ["y", "x"]), "at the start of the file: lines below only")
        same = ["x"] * 1000
        before, after = told(same, 500, 501, 2, 2)
        self.assertLessEqual(len(before) + 1 + len(after), review.CONTEXT_MOST + 1, "and no further than CONTEXT_MOST lines")
        for at in range(len(lines)):  # whatever it takes, the lines are found at that one place
            before, after = told(lines, at, at + 1, 0, 0)
            self.assertEqual(review._find(lines, before + lines[at : at + 1] + after), [at - len(before)])

    def test_overlapping_edits(self):
        where = self.where()
        a = review.plan_edit({"replacement": "# Rays\n\nOne."}, where)
        b = review.plan_edit({"replacement": "# Rays\n\nTwo."}, where)
        _, problems = review.apply_edits("\n".join(HEAD), [a, b])
        self.assertTrue(any("overlaps" in p for p in problems))

    def test_file_diff(self):
        rows = review.file_diff(MASTER, "a\nb\nc", "a\nB\nc")
        self.assertIn(("-", "b"), rows)
        self.assertIn(("+", "B"), rows)


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
                   STORAGES=PLAIN_STATIC)
class CommitFlowTests(SimpleTestCase):
    ENV = {**PostingFlowTests.ENV, "REVIEW_COMMITS": "1"}

    def setUp(self):
        cache.clear()
        review._STARTS._spent.clear()
        for patcher in (mock.patch.dict(os.environ, self.ENV),
                        mock.patch.object(review, "_context_for", return_value=context()),
                        mock.patch.object(review, "_github_get", return_value={
                            "head": {"ref": "fix-rays", "sha": HEAD_SHA, "repo": {"full_name": "o/r"}}})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def start(self):
        draft = {"items": [{"id": "e1", "kind": "suggestion", "path": MASTER, "start": 5, "end": 9,
                            "replacement": "# Rays\n\nLight travels in straight lines."}]}
        return self.client.post("/review/pr-7/commit/", {"draft": json.dumps(draft), "back": "/pr-preview/pr-7/x/"})

    def test_off_unless_turned_on(self):
        with mock.patch.dict(os.environ, {"REVIEW_COMMITS": ""}):
            resp = self.start()
        self.assertEqual(resp.status_code, 403)
        self.assertContains(resp, "submit your edits as a review", status_code=403)

    test_a_commit_kept_open_too_long_leads_back_too = PostingFlowTests.test_a_review_kept_open_too_long_leads_back_to_the_preview

    def test_confirm_page_shows_the_diff(self):
        resp = self.start()
        self.assertContains(resp, "Commit 1 edit to")
        self.assertContains(resp, "Light travels in straight lines.")
        self.assertContains(resp, "fix-rays")
        self.assertContains(resp, 'name="message"')

    def github(self, current=HEAD_SHA, patch_status=200, ref_status=200):
        calls = []
        head_text = "\n".join(HEAD)

        def resp(status=200, body=None, content=b""):
            r = mock.Mock(ok=status < 400, status_code=status, content=content)
            r.json.return_value = body or {}
            r.raise_for_status = mock.Mock(side_effect=None if status < 400 else review.requests.HTTPError(str(status)))
            return r

        def get(url, **kw):
            calls.append(("GET", url, kw))
            if "/git/ref/heads/" in url:
                return resp(ref_status, {"object": {"sha": current}})
            if "/contents/" in url:
                return resp(content=head_text.encode())
            if "/git/commits/" in url:
                return resp(body={"tree": {"sha": "t0"}})
            raise AssertionError(url)

        def post(url, **kw):
            calls.append(("POST", url, kw))
            if url.endswith("/login/oauth/access_token"):
                return resp(body={"access_token": "ghu_token"})
            if url.endswith("/git/trees"):
                return resp(201, {"sha": "t1"})
            if url.endswith("/git/commits"):
                return resp(201, {"sha": "c" * 40})
            raise AssertionError(url)

        def patch(url, **kw):
            calls.append(("PATCH", url, kw))
            return resp(patch_status)

        def delete(url, **kw):
            calls.append(("DELETE", url, kw))
            return resp(204)

        mocks = mock.patch.multiple(review.requests, get=mock.DEFAULT, post=mock.DEFAULT, patch=mock.DEFAULT,
                                    delete=mock.DEFAULT)
        return calls, mocks, dict(get=get, post=post, patch=patch, delete=delete)

    def commit(self, **github):
        resp = self.start()
        auth = self.client.post(f"/review/{resp.context['review_id']}/authorize/", {"message": "Fix rays"})
        state = parse_qs(urlsplit(auth["Location"]).query)["state"][0]
        calls, mocks, fakes = self.github(**github)
        with mocks as m:
            for name, fn in fakes.items():
                m[name].side_effect = fn
            result = self.client.get("/review/github/callback/", {"code": "c0de", "state": state}, follow=True)
        return result, calls

    def test_commits_once_on_the_branch_and_revokes(self):
        result, calls = self.commit()
        self.assertContains(result, "Committed 1 edit to pull request #7")
        self.assertContains(result, "#rv-committed=e1-ccccccc")
        tree = next(c for c in calls if c[1].endswith("/git/trees"))[2]["json"]
        self.assertEqual(tree["base_tree"], "t0")
        self.assertIn("Light travels in straight lines.", tree["tree"][0]["content"])
        commit = next(c for c in calls if c[1].endswith("/git/commits"))[2]["json"]
        self.assertEqual((commit["message"], commit["parents"]), ("Fix rays", [HEAD_SHA]))
        update = next(c for c in calls if c[0] == "PATCH")
        self.assertTrue(update[1].endswith("/repos/o/r/git/refs/heads/fix-rays"))
        self.assertEqual(update[2]["json"], {"sha": "c" * 40, "force": False})
        self.assertEqual(calls[-1][0], "DELETE")

    def test_no_push_access(self):
        result, calls = self.commit(ref_status=404)
        self.assertContains(result, "permission to push")
        self.assertFalse(any(c[1].endswith("/git/commits") for c in calls))
        self.assertEqual(calls[-1][0], "DELETE")

    def test_branch_moved_while_committing(self):
        result, calls = self.commit(patch_status=422)
        self.assertContains(result, "Someone pushed to the branch")
        self.assertEqual(calls[-1][0], "DELETE")


class RenderApiTests(SimpleTestCase):
    def test_renders_markdown(self):
        resp = self.client.post("/pr-preview/pr-7/api/review/render/", json.dumps({"text": "Some **bold** text"}),
                                content_type="application/json")
        self.assertIn("<strong>bold</strong>", resp.json()["html"])

    def test_rejects_bad_input(self):
        for body in ("[]", json.dumps({"text": 3}), json.dumps({"text": "x" * (review.MAX_EDIT + 1)}), "[" * 100_000):
            resp = self.client.post("/pr-preview/pr-7/api/review/render/", body, content_type="application/json")
            self.assertEqual(resp.status_code, 400, body[:20])


class StructureTests(SimpleTestCase):
    def test_unbalanced_fence_or_dropdown(self):
        self.assertIsNone(review.structure_problem(["```python", "x = 1", "```"], ["```python", "x = 2", "```"]))
        self.assertIn("code block", review.structure_problem(["x = 1", "```"], ["```", "x = 2", "```"]))
        self.assertIn("dropdown", review.structure_problem(["<summary>A</summary>", "a", "</details>"], ["a"]))
        self.assertIsNone(review.structure_problem(["<details>", "<summary>A</summary>", "a", "</details>"], ["a"]))


class ReviewConfigTests(SimpleTestCase):
    """What the preview page tells review.js: the Commit button's URL only when commits are on."""

    PREVIEW = {"pr": 7, "masters": [MASTER], "pr_url": "https://github.com/o/r/pull/7", "base_path": "/pr-preview/pr-7"}

    def config(self, env):
        request = RequestFactory().get("/pr-preview/pr-7/x/")
        with mock.patch.dict(os.environ, env), mock.patch.object(views, "get_all_chapters", return_value=[]):
            return json.loads(views._get_context_base(self.PREVIEW, request)["review_config"])

    def test_no_commit_button_by_default(self):
        config = self.config({"REVIEW_COMMITS": ""})
        self.assertEqual(config["commitUrl"], "")
        self.assertTrue(config["startUrl"].endswith("/review/pr-7/start/"))

    def test_commit_button_when_turned_on(self):
        self.assertTrue(self.config({"REVIEW_COMMITS": "1"})["commitUrl"].endswith("/review/pr-7/commit/"))


class ReviewScriptTests(SimpleTestCase):
    """What only a browser can run: that the lines it hangs on are there."""

    STATIC = Path(review.__file__).parent / "static" / "previews"

    def test_what_is_written_is_kept_and_says_what_it_is_on(self):
        script = (self.STATIC / "js" / "review.js").read_text()
        for line in (
            'window.addEventListener("pagehide", keepBox);',  # text in an open box, when the page is left
            "keepalive: text.length < 2e4,",  # ...and in a local audit, where it goes to the file
            "if (openBox && !openBox.card.isConnected) {",  # ...and when the page is redrawn around it
            "draft.items.findIndex(function (i) { return i.id === item.id; })",  # another tab has changed the draft
            "c.els.every(function (e) { return e.isConnected; })",  # a diagram has taken its block's place
            "c.hash === item.hash && isUnder(item, c.start)",  # a copy of its block, under another heading
            "if (k === part.length && isUnder(item, j + 1)) at.push(j + 1);",
            "if (item.under) ask.under = item.under;",
        ):
            self.assertIn(line, script)
        self.assertEqual(script.count('"quote", "line", "under", '), 2)  # what a draft can have, and what is submitted
        self.assertIn('["under", "hash", "original"].forEach(', script)  # ...or committed

    def test_the_page_shows_what_the_draft_has(self):
        script = (self.STATIC / "js" / "review.js").read_text()
        for line in (
            "if (boxHasText()) return;\n    if (openBox) openBox.close();\n    if (existing) article",  # a card goes when its box opens
            "return i !== item; });\n      saveDraft();\n      renderCards();",  # Delete: the block is as it was
            'openComposer(cell, "suggestion", "", draft.items.find(',  # Edit on a block you have edited: that edit, not a second
            "rendered[item.replacement] !== false",  # an edit that can't be drawn is a card...
            "{ rendered[text] = false; renderCards(); return null; }",  # ...as soon as the site refuses it
            "rendered[text] = false;\n          renderCards();\n          setTimeout(function () { delete rendered[text]; renderCards(); }",
            'if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })\n      .catch(function () { return { threads: []',
            "if (data.error) toast(data.error",  # the pull request's comments couldn't be read
            "if (!cantKeep) toast(",  # the browser doesn't keep the draft
            'var SKIP = ".katex, svg, .rv-copy, button, .diff-gone";',  # only the reviewer's own changes are marked...
            "cell.els.forEach(function (e) { window.renderMath(e); });",  # ...not the page's formulas, still to be drawn
            "submit.disabled = !n && !summary.value.trim();",  # an overall comment alone can be submitted
            "if (typing != null) { summary.focus(",  # the panel is drawn again while the comment is being typed
        ):
            self.assertIn(line, script)
        self.assertNotRegex(script, r"card\.remove\(\);\s*openComposer\(")  # (the box may not open)

    def test_a_card_gone_to_from_another_page_is_kept_in_view_while_the_page_grows(self):
        script = (self.STATIC / "js" / "review.js").read_text()
        self.assertIn("setInterval(function () { if (arriving) arrive();", script)
        self.assertIn('card.scrollIntoView({ block: "center", behavior: "instant" });', script)
        self.assertIn('card.classList.remove("rv-flash"); }, 1600);', script)  # (left on, the panel couldn't light it up again)

    def test_as_on_the_website_works_after_a_reload_and_after_a_failure(self):
        script, worker = ((self.STATIC / "js" / name).read_text() for name in ("review.js", "convert-worker.js"))
        self.assertIn("fetchMaster(item.path).then(function () {", script)  # the file isn't there yet after a reload
        self.assertIn("if (siteViews[k].error) delete siteViews[k];", script)
        self.assertIn("converter = null;  // (started afresh next time)", script)
        self.assertIn("function (err) { converter = null;", script)
        self.assertIn("ready = null;  // (started afresh next time)", worker)

    def test_restore_brings_the_overall_comment(self):
        script = (self.STATIC / "js" / "review.js").read_text()
        self.assertIn('draft.summary += (draft.summary && "\\n\\n") + d.summary;', script)
        self.assertIn("if (!d.items.length && !d.summary) throw", script)

    def test_a_formula_is_quoted_as_its_tex(self):
        script = (self.STATIC / "js" / "review.js").read_text()
        self.assertIn('querySelectorAll(".katex annotation")', script)
        self.assertIn("? selectedText(sel) :", script)
        self.assertIn("Math.max(rect.top - 40, 8)", script)  # (and Comment is in sight when the selection starts above the window)

    def test_prose_wraps_in_a_change_shown_read_only(self):
        editor = (self.STATIC / "js" / "editor.js").read_text()
        self.assertIn('"rv-ed rv-ed-view" + (opts.mode === "markdown" ? " rv-ed-wrap" : "")', editor)
        self.assertIn("root.scrollTop = at.offsetTop", editor)  # ...and a box shorter than the text opens at the change
        self.assertIn(".rv-ed-view.rv-ed-wrap .rv-ed-line { white-space: pre-wrap;", (self.STATIC / "css" / "previews.css").read_text())

    def test_the_editor_opens_right_under_the_bars(self):
        css = (self.STATIC / "css" / "previews.css").read_text()
        site = (Path(review.__file__).parents[1] / "static" / "css" / "style.css").read_text()
        self.assertIn("html { scroll-padding-top: var(--header-height); }", site)
        self.assertIn(".rv-composer.rv-inplace { scroll-margin-top: 8px; }", css)
