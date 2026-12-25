"""An audit on your own machine (audit.py): a checkout's master files, read as the preview's edits and written by it."""

import io
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import yaml
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings

from pages import views
from pages.previews import audit
from pages.previews import preview as previews
from pages.previews import review

from .test_review import PLAIN_STATIC

MASTER = "infrastructure/chapters/chapter0_fundamentals/master_0_1.py"
PAGE = "chapter0_fundamentals/instructions/pages/01_[0.1]_Rays.md"
SHA = "a" * 40
TOKEN = "t" * 32

HEAD = """\
# ! CELL TYPE: markdown
# ! FILTERS: []
# ! TAGS: []

r'''
# Rays

Light travels in straight lines.
It does not bend.

A second paragraph.
'''

# ! CELL TYPE: code
# ! FILTERS: []
# ! TAGS: []

def ray(x):
    return x

# ! CELL TYPE: markdown
# ! FILTERS: []
# ! TAGS: []

r'''
The end.
'''
""".split("\n")
# The page's blocks, as its markers give them: the heading, two paragraphs, the code, and the last cell (whose
# marker takes in the cell's r''' lines)
SPANS = {"title": (6, 6), "light": (8, 9), "second": (11, 11), "code": (18, 19), "end": (25, 27)}
MARKERS = [(a, b, review.block_hash(HEAD[a - 1 : b])) for a, b in SPANS.values()]


def found(now: list[str]) -> audit.Changes:
    return audit.Changes(MASTER, HEAD, now, audit.blocks_of(HEAD, MARKERS))


def edited(*changes) -> list[str]:
    """HEAD with (first line, last line, new lines) changes made to it, bottom up."""
    now = list(HEAD)
    for first, last, new in sorted(changes, reverse=True):
        now[first - 1 : last] = new
    return now


def by_block(items: list[dict]) -> dict:
    names = {span: name for name, span in SPANS.items()}
    return {names[(i["start"], i["end"])]: i for i in items if not i.get("raw")}


class OpcodesTests(SimpleTestCase):
    def check(self, old, new):
        ops = audit.opcodes(old, new)
        i = j = 0
        for tag, i1, i2, j1, j2 in ops:
            self.assertEqual((i1, j1), (i, j))
            if tag == "equal":
                self.assertEqual(old[i1:i2], new[j1:j2])
                self.assertGreater(i2, i1)
            else:
                self.assertTrue(i2 > i1 or j2 > j1)
            i, j = i2, j2
        self.assertEqual((i, j), (len(old), len(new)))
        for a, b in zip(ops, ops[1:]):
            self.assertNotEqual(a[0] == "equal", b[0] == "equal", "an equal run between each two changes")
        return ops

    def test_any_two_files(self):
        rng = random.Random(0)
        for _ in range(3000):
            letters = "abcdefgh"[: rng.randint(1, 8)]
            old = [rng.choice(letters) for _ in range(rng.randint(0, 12))]
            new = list(old) if rng.random() < 0.5 else [rng.choice(letters) for _ in range(rng.randint(0, 12))]
            for _ in range(rng.randint(0, 3)):
                k = rng.randint(0, len(new))
                if rng.random() < 0.5:
                    new[k:k] = [rng.choice(letters)]
                elif new:
                    del new[min(k, len(new) - 1)]
            self.check(old, new)

    def test_one_change_is_one_opcode(self):
        ops = self.check(HEAD, edited((8, 8, ["Light goes straight."])))
        self.assertEqual([op for op in ops if op[0] != "equal"], [("replace", 7, 8, 7, 8)])

    def test_new_lines_go_in_as_high_as_they_can(self):
        # "blank line, paragraph" under the first paragraph, not "paragraph, blank line" above the second
        ops = self.check(HEAD, edited((10, 9, ["", "A new paragraph."])))
        self.assertEqual([op for op in ops if op[0] != "equal"], [("insert", 9, 9, 9, 11)])

    def test_a_long_file_with_a_change_near_each_end_is_quick(self):
        # (difflib alone takes minutes over this: every blank line against every other)
        old = [line for k in range(20000) for line in (f"line {k}", "")]
        new = list(old)
        new[10] = "changed"
        new[-10] = "changed too"
        began = time.monotonic()
        ops = self.check(old, new)
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(len([op for op in ops if op[0] != "equal"]), 2)


class ChangesTests(SimpleTestCase):
    def test_no_change_no_edits(self):
        self.assertEqual(found(list(HEAD)).items(), [])

    def test_blocks(self):
        blocks = {(b.start, b.end): b for b in audit.blocks_of(HEAD, MARKERS)}
        end = blocks[SPANS["end"]]
        self.assertEqual((end.first, end.last), (26, 26), "a cell's r''' lines aren't its content")
        light = blocks[SPANS["light"]]
        self.assertEqual((light.lo, light.hi), (6, 10), "the blank lines around a block are in its reach")

    def test_a_line_changed_in_a_paragraph(self):
        items = found(edited((9, 9, ["It never bends."]))).items()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual((item["start"], item["end"], item["hash"]), (8, 9, MARKERS[1][2]))
        self.assertEqual(item["original"], "Light travels in straight lines.\nIt does not bend.")
        self.assertEqual(item["replacement"], "Light travels in straight lines.\nIt never bends.")
        self.assertEqual((item["kind"], item["cellType"], item["path"]), ("suggestion", "markdown", MASTER))

    def test_code_is_a_code_edit(self):
        item = by_block(found(edited((19, 19, ["    return 2 * x"]))).items())["code"]
        self.assertEqual(item["cellType"], "code")
        self.assertEqual(item["replacement"], "def ray(x):\n    return 2 * x")

    def test_a_paragraph_added_under_a_block_is_an_edit_of_that_block(self):
        items = by_block(found(edited((10, 9, ["", "A new paragraph."]))).items())
        self.assertEqual(list(items), ["light"])
        self.assertEqual(items["light"]["replacement"], "Light travels in straight lines.\nIt does not bend.\n\nA new paragraph.")

    def test_a_block_removed_with_the_blank_line_under_it(self):
        items = found(edited((8, 10, []))).items()
        self.assertEqual(len(items), 1)
        self.assertEqual(by_block(items)["light"]["replacement"], "", "an edit with no text removes its block")

    def test_two_blocks_changed_are_two_edits(self):
        items = by_block(found(edited((6, 6, ["# Light rays"]), (26, 26, ["The very end."]))).items())
        self.assertEqual(sorted(items), ["end", "title"])
        self.assertEqual(items["end"]["replacement"], "The very end.")
        self.assertEqual(items["end"]["original"], "The end.")

    def test_a_new_cell_is_a_raw_edit(self):
        cell = ["# ! CELL TYPE: code", "# ! FILTERS: []", "# ! TAGS: []", "", "print(ray(1))", ""]
        items = found(edited((21, 20, cell))).items()
        self.assertEqual(len(items), 1)
        raw = items[0]
        self.assertTrue(raw["raw"])
        self.assertEqual(raw["what"], "6 lines added")
        self.assertEqual((raw["start"], raw["end"]), SPANS["code"], "shown by the block above it")
        self.assertIn("print(ray(1))", raw["replacement"])
        self.assertNotIn("print(ray(1))", raw["original"])
        self.assertEqual(raw["original"].split("\n")[0], HEAD[raw["firstLine"] - 1], "with the lines around it")

    def test_a_blank_line_taken_out_between_two_blocks_is_shown_as_it_is(self):
        items = found(edited((10, 10, []))).items()
        self.assertEqual([i.get("raw") for i in items], [True])
        self.assertEqual(items[0]["what"], "1 line of blank removed")

    def test_two_blocks_rewritten_in_one_go_are_a_raw_edit(self):
        items = found(edited((9, 11, ["It does not bend, and neither does this."]))).items()
        self.assertEqual([i.get("raw") for i in items], [True])
        self.assertEqual(items[0]["what"], "3 lines changed")

    def test_a_cell_added_under_a_code_cell_is_not_more_code(self):
        cell = ["", "# ! CELL TYPE: code", "# ! FILTERS: []", "# ! TAGS: []", "", "print(ray(1))"]
        items = found(edited((20, 19, cell))).items()
        self.assertEqual([i.get("raw") for i in items], [True])
        more = found(edited((20, 19, ["", "print(ray(1))"]))).items()  # ...while this is
        self.assertEqual(by_block(more)["code"]["replacement"], "def ray(x):\n    return x\n\nprint(ray(1))")

    def test_a_cell_header_changed_is_a_raw_edit(self):
        items = found(edited((15, 15, ["# ! FILTERS: [soln]"]))).items()
        self.assertEqual([i.get("raw") for i in items], [True])

    def test_setting_a_blocks_text(self):
        changes = found(list(HEAD))
        light = changes.block(*SPANS["light"])
        now = changes.with_block(light, "Light goes straight.")
        self.assertEqual(now, edited((8, 9, ["Light goes straight."])))
        again = found(now)
        self.assertEqual(again.text(light), "Light goes straight.")
        self.assertEqual(again.with_block(light, "Light travels in straight lines.\nIt does not bend."), HEAD)

    def test_removing_a_block_and_putting_it_back(self):
        changes = found(list(HEAD))
        second = changes.block(*SPANS["second"])
        now = changes.with_block(second, "")
        self.assertEqual(now, edited((11, 11, [])))
        self.assertEqual(by_block(found(now).items())["second"]["replacement"], "")
        self.assertEqual(found(now).with_block(second, "A second paragraph."), HEAD)

    def test_taking_a_block_back_restores_the_blank_lines_its_change_took(self):
        now = edited((8, 10, []))  # the paragraph, and the blank line under it
        changes = found(now)
        self.assertEqual(changes.with_block(changes.block(*SPANS["light"]), "Light travels in straight lines.\nIt does not bend."), HEAD)

    def test_a_block_reached_into_by_a_raw_change_cant_be_set(self):
        changes = found(edited((9, 11, ["It does not bend, and neither does this."])))
        self.assertIsNone(changes.with_block(changes.block(*SPANS["light"]), "anything"))
        self.assertIsNone(changes.text(changes.block(*SPANS["second"])))
        self.assertEqual(changes.text(changes.block(*SPANS["title"])), "# Rays", "the others still can")

    def test_taking_a_raw_change_back(self):
        changes = found(edited((15, 15, ["# ! FILTERS: [soln]"]), (9, 9, ["It never bends."])))
        raw = next(i for i in changes.items() if i.get("raw"))
        now = changes.without_raw(raw["op"])
        self.assertEqual(now, edited((9, 9, ["It never bends."])))
        self.assertIsNone(changes.without_raw([0, 1, 0, 1]), "only a change that is there")

    def test_every_change_can_be_taken_back_until_the_file_is_the_heads(self):
        rng = random.Random(3)
        for _ in range(300):
            now = list(HEAD)
            for _ in range(rng.randint(1, 5)):
                k = rng.randrange(len(now) + 1)
                now[k : k + rng.randint(0, 2)] = [rng.choice(["", "new text", "r'''", "# ! TAGS: []"]) for _ in range(rng.randint(0, 2))]
            for _ in range(100):
                changes = found(now)
                owned = [op for ops in changes.mine.values() for op in ops]
                self.assertEqual(sorted(owned + changes.raw), sorted(op for op in changes.ops if op[0] != "equal"))
                if not owned and not changes.raw:
                    break
                if changes.mine:
                    block = next(iter(changes.mine))
                    now = changes.with_block(block, "\n".join(HEAD[block.first - 1 : block.last]))
                else:
                    now = changes.without_raw(list(changes.raw[0][1:]))
                self.assertIsNotNone(now)
            self.assertEqual(now, HEAD)


def files_of_a_diff() -> dict:
    return audit._files_of(
        f"diff --git a/{MASTER} b/{MASTER}\nindex 1..2 100644\n--- a/{MASTER}\n+++ b/{MASTER}\n"
        "@@ -6,4 +6,4 @@ r'''\n # Rays\n \n-Light travels.\n+Light travels in straight lines.\n It does not bend.\n"
        "diff --git a/infrastructure/chapters/x/master_9_9.py b/infrastructure/chapters/x/master_9_9.py\n"
        "new file mode 100644\nindex 0..1\n--- /dev/null\n+++ b/infrastructure/chapters/x/master_9_9.py\n@@ -0,0 +1,2 @@\n+a\n+b\n"
    )


@override_settings(STORAGES=PLAIN_STATIC)
class AuditApiTests(SimpleTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.worktree = root / "checkout"
        self.file = self.worktree / MASTER
        self.file.parent.mkdir(parents=True)
        self.file.write_text("\n".join(HEAD), encoding="utf-8")
        site = root / "site" / "pr-7"
        (site / MASTER).parent.mkdir(parents=True)
        (site / MASTER).write_text("\n".join(HEAD), encoding="utf-8")
        (site / PAGE).parent.mkdir(parents=True)
        (site / PAGE).write_text("# Rays\n\nLight travels.\n", encoding="utf-8")
        marked = "\n\n".join(f"<!-- arena-src: {MASTER}#L{a}-L{b} h={h} -->\n\ntext" for a, b, h in MARKERS)
        (site / PAGE.replace(".md", ".srcmap.md")).write_text(marked, encoding="utf-8")
        (site / "preview.json").write_text(json.dumps({
            "pr": 7, "title": "Rays", "head_sha": SHA, "pages": [PAGE], "source_maps": [PAGE], "masters": [MASTER],
        }), encoding="utf-8")
        self.said = root / "audit.json"
        self.said.write_text(json.dumps({"pr": 7, "worktree": str(self.worktree), "head": SHA, "base": "b" * 40, "token": TOKEN}))
        env = mock.patch.dict(os.environ, {"ARENA_AUDIT": str(self.said), "PR_PREVIEW_DIR": str(root / "site")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("DYNO", None)
        self.git = mock.patch.object(audit.Audit, "git", return_value="")
        self.git_calls = self.git.start()
        self.addCleanup(self.git.stop)
        # (the site's "not found" page lists the chapters, which it would fetch from GitHub)
        chapters = mock.patch.object(views, "get_all_chapters", return_value=[])
        chapters.start()
        self.addCleanup(chapters.stop)
        for kept in (audit._seen, audit._markers, audit._others, audit.Context._diffs):
            kept.clear()
        audit._audit = None
        self.url = "/pr-preview/pr-7/api/audit/edits/"
        self.client.defaults["HTTP_HOST"] = "127.0.0.1:8765"  # as a browser on this machine asks

    def write(self, *changes):
        self.file.write_text("\n".join(edited(*changes)), encoding="utf-8")

    def post(self, body, token=TOKEN, **extra):
        headers = {"HTTP_X_AUDIT_TOKEN": token} if token else {}
        return self.client.post(self.url, json.dumps(body), content_type="application/json", **headers, **extra)

    def test_a_change_to_the_file_is_an_edit_on_the_page(self):
        first = self.client.get(self.url).json()
        self.assertEqual((first["items"], first["problems"], first["others"]), ([], [], []))
        self.assertEqual(self.client.get(self.url, {"v": first["version"]}).json(), {"same": True, "version": first["version"]})
        self.write((9, 9, ["It never bends."]))
        now = self.client.get(self.url, {"v": first["version"]}).json()
        self.assertEqual([(i["start"], i["replacement"]) for i in now["items"]],
                         [(8, "Light travels in straight lines.\nIt never bends.")])
        self.assertNotEqual(now["version"], first["version"])

    def test_an_edit_on_the_page_changes_the_file(self):
        start, end = SPANS["light"]
        original = "Light travels in straight lines.\nIt does not bend."
        said = self.post({"action": "set", "path": MASTER, "start": start, "end": end, "replacement": "Light goes straight.\n", "was": original})
        self.assertEqual(said.status_code, 200)
        self.assertEqual(self.file.read_text().split("\n"), edited((8, 9, ["Light goes straight."])))
        self.assertEqual([i["replacement"] for i in said.json()["items"]], ["Light goes straight."])
        back = self.post({"action": "revert", "path": MASTER, "start": start, "end": end})
        self.assertEqual(back.json()["items"], [])
        self.assertEqual(self.file.read_text().split("\n"), HEAD)

    def test_the_file_is_left_alone_if_it_changed_under_the_page(self):
        start, end = SPANS["light"]
        self.write((9, 9, ["It never bends."]))  # in an editor, after the page opened the block
        said = self.post({"action": "set", "path": MASTER, "start": start, "end": end, "replacement": "Mine.",
                          "was": "Light travels in straight lines.\nIt does not bend."})
        self.assertEqual(said.status_code, 409)
        self.assertIn("has changed in your checkout", said.json()["error"])
        self.assertEqual(len(said.json()["items"]), 1, "and the answer says what is there now")
        self.assertEqual(self.file.read_text().split("\n"), edited((9, 9, ["It never bends."])))

    def test_a_raw_change_is_taken_back_and_its_block_cant_be_set(self):
        self.write((9, 11, ["It does not bend, and neither does this."]))
        raw = self.client.get(self.url).json()["items"][0]
        self.assertTrue(raw["raw"])
        start, end = SPANS["second"]
        refused = self.post({"action": "set", "path": MASTER, "start": start, "end": end, "replacement": "x", "was": "A second paragraph."})
        self.assertEqual(refused.status_code, 409)
        self.assertIn("together with what is next to it", refused.json()["error"])
        self.assertEqual(self.post({"action": "revert", "path": MASTER, "op": raw["op"]}).json()["items"], [])
        self.assertEqual(self.file.read_text().split("\n"), HEAD)
        gone = self.post({"action": "revert", "path": MASTER, "op": raw["op"]})
        self.assertEqual(gone.status_code, 409)

    def test_an_edit_pasted_from_the_live_preview_is_placed_by_its_blocks_hash(self):
        # (that preview's line numbers are of the PR merged into main: other lines than this one's)
        said = self.post({"action": "set", "path": MASTER, "start": 108, "end": 109, "hash": MARKERS[1][2],
                          "replacement": "Light goes straight.", "was": "Light travels in straight lines.\nIt does not bend."})
        self.assertEqual(said.status_code, 200)
        self.assertEqual(self.file.read_text().split("\n"), edited((8, 9, ["Light goes straight."])))
        missing = self.post({"action": "set", "path": MASTER, "start": 108, "end": 109, "hash": "0" * 8, "replacement": "x"})
        self.assertEqual(missing.status_code, 409)

    def test_line_endings_are_kept(self):
        self.file.write_bytes("\r\n".join(HEAD).encode())
        start, end = SPANS["second"]
        self.assertEqual(self.client.get(self.url).json()["items"], [], "the same text, whatever its lines end with")
        self.post({"action": "set", "path": MASTER, "start": start, "end": end, "replacement": "Another.", "was": "A second paragraph."})
        self.assertEqual(self.file.read_bytes(), "\r\n".join(edited((11, 11, ["Another."]))).encode())

    def test_only_this_audits_page_can_write(self):
        body = {"action": "set", "path": MASTER, "start": 11, "end": 11, "replacement": "x"}
        self.assertEqual(self.post(body, token=None).status_code, 403)
        self.assertEqual(self.post(body, token="wrong" * 8).status_code, 403)
        # A page elsewhere that has pointed a name of its own at this machine
        self.assertEqual(self.post(body, HTTP_HOST="evil.example:8000").status_code, 403)
        self.assertEqual(self.client.get(self.url, HTTP_HOST="evil.example").status_code, 403)
        self.assertEqual(self.file.read_text().split("\n"), HEAD)
        for host in ("localhost:8765", "127.0.0.1:8765", "[::1]:8765"):
            self.assertEqual(self.client.get(self.url, HTTP_HOST=host).status_code, 200, host)

    def test_only_the_previews_master_files_can_be_written(self):
        other = "infrastructure/chapters/chapter0_fundamentals/master_0_2.py"
        (self.worktree / other).write_text("x")
        for path in (other, "../../etc/passwd", "infrastructure/core/main.py", MASTER + "/../master_0_2.py"):
            said = self.post({"action": "set", "path": path, "start": 1, "end": 1, "replacement": "x"})
            self.assertEqual(said.status_code, 404, path)
        self.assertEqual((self.worktree / other).read_text(), "x")

    def test_a_master_file_that_is_a_link_out_of_the_checkout_is_not_written(self):
        outside = self.worktree.parent / "outside.py"
        outside.write_text("\n".join(HEAD))
        self.file.unlink()
        self.file.symlink_to(outside)
        said = self.post({"action": "set", "path": MASTER, "start": 11, "end": 11, "replacement": "x"})
        self.assertEqual(said.status_code, 404)
        self.assertEqual(outside.read_text().split("\n"), HEAD)

    def test_a_file_that_cant_be_compared_is_said(self):
        self.file.unlink()
        said = self.client.get(self.url).json()
        self.assertEqual(said["items"], [])
        self.assertIn("isn't in your checkout", said["problems"][0])

    def test_other_changed_files_are_named(self):
        self.git_calls.return_value = f"{MASTER}\nchapter0_fundamentals/exercises/part1_ray_tracing/tests.py\n"
        self.assertEqual(self.client.get(self.url).json()["others"], ["chapter0_fundamentals/exercises/part1_ray_tracing/tests.py"])

    def test_no_audit_no_api(self):
        with mock.patch.dict(os.environ, {"ARENA_AUDIT": ""}):
            self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.get("/pr-preview/pr-8/api/audit/edits/").status_code, 404, "another pull request")
        with mock.patch.dict(os.environ, {"DYNO": "web.1"}):  # the live site: whatever is set
            self.assertEqual(self.client.get(self.url).status_code, 404)
            self.assertEqual(self.post({"action": "revert", "path": MASTER, "start": 11, "end": 11}).status_code, 404)
            self.assertIsNone(review.page_config(previews.get_preview(7), RequestFactory().get("/"))["audit"])

    def test_the_page_is_told_it_is_an_audit(self):
        config = review.page_config(previews.get_preview(7), RequestFactory().get("/"))
        self.assertEqual(config["audit"]["token"], TOKEN)
        self.assertEqual(config["audit"]["url"], self.url)
        self.assertEqual(config["audit"]["head"], SHA[:7])

    def test_the_prs_own_changes_come_from_git(self):
        self.git_calls.return_value = "x"
        files = files_of_a_diff()
        with mock.patch.object(audit, "_files_of", return_value=files):
            context = review._context_for(7)
            self.assertIsInstance(context, audit.Context)
            where = context.locate(MASTER, 8, 9)
        self.assertEqual((where["head_start"], where["head_end"], where["anchored"], where["in_diff"]), (8, 9, True, True))
        self.assertEqual(self.git_calls.call_args[0][:1], ("diff",))
        self.assertIn("b" * 40, self.git_calls.call_args[0])

    def test_the_patch_is_gits(self):
        self.git_calls.return_value = f"diff --git a/{MASTER} b/{MASTER}\n@@ -1 +1 @@\n-a\n+b\n"
        said = self.client.get("/pr-preview/pr-7/api/audit/patch/")
        self.assertEqual(said["Content-Disposition"], 'attachment; filename="pr-7-edits.patch"')
        text = said.content.decode()
        self.assertIn(f"since its commit {SHA}", text.split("diff --git")[0])
        self.assertTrue(text.endswith("-a\n+b\n"))


class DiffParsingTests(SimpleTestCase):
    def test_git_diff_as_the_api_lists_files(self):
        files = files_of_a_diff()
        self.assertEqual(sorted(files), [MASTER, "infrastructure/chapters/x/master_9_9.py"])
        self.assertEqual(files[MASTER]["status"], "modified")
        self.assertTrue(files[MASTER]["patch"].startswith("@@ -6,4 +6,4 @@"))
        self.assertEqual(review.diff_hunks(files[MASTER]["patch"]), [(6, 9)])
        self.assertEqual(files["infrastructure/chapters/x/master_9_9.py"]["status"], "added")


class PreviewDirTests(SimpleTestCase):
    def test_previews_are_read_from_a_directory_and_nothing_outside_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pr-7").mkdir()
            (Path(tmp) / "pr-7" / "preview.json").write_text('{"title": "Local"}')
            (Path(tmp) / "secret.txt").write_text("no")
            with mock.patch.dict(os.environ, {"PR_PREVIEW_DIR": tmp}):
                self.assertEqual(previews.get_preview(7)["title"], "Local")
                for path in ("../secret.txt", "/etc/passwd", "missing.md"):
                    with self.assertRaises(Http404):
                        previews.fetch_text(7, path)


def _tool():
    """tools/audit-preview, as a module (it is a script with no .py to its name)."""
    import importlib.machinery
    import importlib.util

    path = Path(audit.__file__).parent / "tools" / "audit-preview"
    loader = importlib.machinery.SourceFileLoader("audit_preview_tool", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


@unittest.skipUnless(shutil.which("git"), "needs git")
class ToolTests(SimpleTestCase):
    """What tools/audit-preview works out from a checkout, in a small repository made here."""

    YAML = "days:\n  '0.1':\n    gpu: none\n"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.tool = _tool()
        self.git("init", "-q", "-b", "main")
        self.write("infrastructure/core/system_requirements.yaml", self.YAML)
        self.write(MASTER, "\n".join(HEAD))
        self.base = self.commit("base")
        # the branch: a day added to the list, and a master file changed
        self.git("checkout", "-q", "-b", "feature")
        self.write("infrastructure/core/system_requirements.yaml", self.YAML + "  '0.3':\n    gpu: a branch day\n")
        self.write(MASTER, "\n".join(edited((9, 9, ["It never bends."]))))
        self.head = self.commit("the pull request")
        # main, since: another day added at the same place
        self.git("checkout", "-q", "main")
        self.write("infrastructure/core/system_requirements.yaml", self.YAML + "  '0.2':\n    gpu: a main day\n")
        self.main = self.commit("main moves")
        self.git("update-ref", "refs/remotes/origin/main", self.main)
        self.git("remote", "add", "origin", "https://example.invalid/x.git")
        self.git("checkout", "-q", "feature")

    def git(self, *args):
        done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=self.repo,
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def write(self, path, text):
        (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / path).write_text(text, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def test_an_audit_that_just_ended_leaves_its_port_free(self):
        with socket.create_server(("127.0.0.1", 0)) as site:
            port = site.getsockname()[1]
            self.assertNotEqual(self.tool.free_port(port), port, "another audit's site is there")
            tab = socket.create_connection(("127.0.0.1", port))
            site.accept()[0].close()  # the site ends first, as when it is stopped
        tab.close()
        self.assertEqual(self.tool.free_port(port), port, "the comments kept in the browser are of this address")

    def test_the_days_a_pull_request_changes(self):
        ids, shared = self.tool.sections_changed(self.repo, self.base, self.head)
        self.assertEqual(ids, ["0.1"])
        self.assertTrue(shared, "it changes the list of days too")

    def test_a_module_in_the_checkout_isnt_taken_for_one_the_tool_needs(self):
        self.write("yaml.py", "raise ImportError('not the module, a file of the same name')")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)  # (where git runs an alias)
        with mock.patch.object(self.tool, "NEEDS", ("yaml",)):
            self.assertTrue(self.tool.has_all(sys.executable))
        self.test_a_list_both_sides_added_a_day_to_keeps_both()

    def test_a_list_both_sides_added_a_day_to_keeps_both(self):
        path = "infrastructure/core/system_requirements.yaml"
        data, note = self.tool.merged(self.repo, path, self.head, self.base, self.main, sys.executable)
        self.assertEqual(sorted(yaml.safe_load(data)["days"]), ["0.1", "0.2", "0.3"])
        self.assertIn("both sides kept", note)

    def test_a_pull_requests_build_scripts_are_used_only_if_asked_for(self):
        self.write("infrastructure/core/README.md", "not a script")
        pr = {"pr": 7, "head": self.commit("no script"), "base": self.base, "main": self.main}
        self.tool.check_build_scripts(self.repo, pr)  # (doesn't stop)
        for path in ("infrastructure/core/yaml.py", "infrastructure/core/conversion/cell.py"):
            self.write(path, "print('the pull request's')")
        pr["head"] = self.commit("scripts of its own")
        with mock.patch.object(sys, "stderr", io.StringIO()) as said, self.assertRaises(SystemExit):
            self.tool.check_build_scripts(self.repo, pr)
        for text in ("core/yaml.py", "core/conversion/cell.py", " 7 --unsafe"):
            self.assertIn(text, said.getvalue())
        self.assertNotIn("README", said.getvalue())
        for unsafe in (False, True):
            built_with = []

            def convert(tree, *_):
                built_with.extend(path.name for path in (tree / "infrastructure/core").rglob("*.py"))
                return [], {}

            with tempfile.TemporaryDirectory() as into, mock.patch.object(self.tool, "say"), mock.patch.object(sys, "stderr"), \
                 mock.patch.object(self.tool, "convert", convert), self.assertRaises(SystemExit):
                self.tool.build(self.repo, pr, sys.executable, SimpleNamespace(all=False, section=None, unsafe=unsafe), Path(into))
            self.assertEqual(sorted(built_with), ["cell.py", "yaml.py"] if unsafe else [])

    def test_the_pull_requests_commit_is_the_one_git_audit_pr_noted(self):
        args = mock.Mock(pr=7, head=None)
        with mock.patch.object(self.tool.shutil, "which", return_value=None):  # (no gh: nothing is asked of GitHub)
            # as `git audit-pr` leaves a checkout: the branch back where it left main, the commit noted
            self.git("update-ref", "refs/audit/feature", self.head)
            self.git("reset", "-q", self.base)
            said = self.tool.describe(self.repo, args)
        self.assertEqual((said["pr"], said["head"], said["base"], said["main"]), (7, self.head, self.base, self.main))

    def test_a_commits_files_are_exported_without_touching_the_checkout(self):
        with tempfile.TemporaryDirectory() as out:
            self.tool.export(self.repo, self.base, Path(out))
            self.assertEqual((Path(out) / MASTER).read_text().split("\n"), HEAD)
        self.assertEqual(self.git("status", "--porcelain"), "")


@unittest.skipUnless(shutil.which("git"), "needs git")
class AliasTests(SimpleTestCase):
    """`git audit-pr` and `git audit-done` themselves, in a checkout made here, with a stand-in for gh and no site."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        gh = self.home / "bin" / "gh"
        gh.parent.mkdir()
        gh.write_text('#!/bin/sh\ncase $2 in view) echo "pr-$3";; checkout) git checkout -q "pr-$3" && git merge -q --ff-only "origin/pr-$3";; esac\n')
        gh.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{gh.parent}:{os.environ['PATH']}", "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": str(self.home / "gitconfig")}
        tool, self.repo = _tool(), self.home / "co"
        for name, value in (("user.name", "t"), ("user.email", "t@example.invalid"), ("alias.audit-pr", tool.AUDIT_PR),
                            ("alias.audit-done", tool.AUDIT_DONE), ("arena.website", str(self.home / "no-site"))):
            self.git("config", "--global", name, value, cwd=self.home)
        self.git("init", "-q", "-b", "main", str(self.home / "github"), cwd=self.home)
        self.commit("main.py", cwd=self.home / "github")
        for pr in ("pr-1", "pr-2"):
            self.git("checkout", "-q", "-b", pr, "main", cwd=self.home / "github")
            self.commit(pr + ".py", cwd=self.home / "github")
        self.git("clone", "-q", "-b", "main", str(self.home / "github"), str(self.repo), cwd=self.home)

    def git(self, *args, cwd=None, fails=False):
        done = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(done.returncode != 0, fails, done.stdout + done.stderr)
        return done.stdout.strip()

    def commit(self, name, cwd=None, end=""):
        ((cwd or self.repo) / name).write_text(f"{name}\n" * 9 + end)
        self.git("add", "-A", cwd=cwd)
        self.git("commit", "-q", "-m", name, cwd=cwd)
        return self.git("rev-parse", "HEAD", cwd=cwd)

    def test_an_audit_and_its_end(self):
        self.git("audit-pr", "1")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/main"))
        self.assertEqual(self.git("status", "--porcelain"), "A pr-1.py", "what the pull request changes, unstaged")
        self.assertIn("already auditing", self.git("audit-pr", "1"))
        self.git("audit-done")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/pr-1"))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_its_options_are_the_tools(self):
        tool = self.home / "site/pages/previews/tools/audit-preview"
        tool.parent.mkdir(parents=True)
        tool.write_text('#!/bin/sh\necho "options: $*"\n')
        tool.chmod(0o755)
        self.git("config", "--global", "arena.website", str(self.home / "site"))
        self.assertIn("options: start --pr 1 --unsafe", self.git("audit-pr", "1", "--unsafe"))

    def test_audit_done_leaves_a_branch_that_isnt_audited_as_it_is(self):
        self.git("checkout", "-q", "-b", "mine", "--track", "origin/main")
        mine = self.commit("work.py")  # (not pushed)
        self.git("audit-done", fails=True)
        self.assertEqual(self.git("rev-parse", "HEAD"), mine)
        self.git("update-ref", "refs/audit/mine", "HEAD~1")  # (an audit that was ended in another way, and work since)
        self.git("audit-done", fails=True)
        self.assertEqual(self.git("rev-parse", "HEAD"), mine)

    def test_a_commit_made_in_the_middle_of_an_audit(self):
        self.git("audit-pr", "1")
        self.commit("work.py")
        self.git("audit-done")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/pr-1"))
        self.assertEqual(self.git("status", "--porcelain"), "?? work.py", "its text is still here")

    def test_a_second_audit_waits_for_the_end_of_the_first(self):
        self.git("audit-pr", "1")
        self.assertIn("audit-done first", self.git("audit-pr", "2", fails=True))
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD"), "pr-1", "its changes haven't come along to pr-2")
        self.git("reset", "-q", "--hard", "origin/pr-1")  # (ended by hand: the note of it is still there)
        self.git("audit-pr", "2")
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD"), "pr-2")

    def test_a_pull_request_from_a_forks_main(self):
        gh = self.home / "bin" / "gh"
        gh.write_text(gh.read_text().replace('echo "pr-$3"', "echo main"))  # (its branch has another name here than there)
        self.git("audit-pr", "1")
        self.git("audit-done")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/pr-1"))

    def test_audited_again_after_a_push_to_the_file_with_your_edits(self):
        self.git("audit-pr", "1")
        file = self.repo / "pr-1.py"
        file.write_text("my edit\n" + file.read_text())
        self.git("checkout", "-q", "pr-1", cwd=self.home / "github")
        pushed = self.commit("pr-1.py", cwd=self.home / "github", end="the author's line\n")
        self.git("audit-done")
        self.git("audit-pr", "1")
        self.assertEqual(self.git("rev-parse", "refs/audit/pr-1"), pushed)
        self.assertEqual(file.read_text().split("\n")[0::10], ["my edit", "the author's line"])

    def test_a_branch_that_never_was_audited_isnt_being_audited(self):
        self.git("branch", "-q", "--no-track", "pr-1", "origin/main")  # (made here, its commits pushed from elsewhere)
        self.git("branch", "-q", "-u", "origin/pr-1", "pr-1")
        self.git("checkout", "-q", "pr-1")
        self.assertNotIn("already auditing", self.git("audit-pr", "1"))

    def test_from_one_worktree_a_pull_request_that_is_checked_out_in_another(self):
        self.git("worktree", "add", "-q", "-b", "mine", str(self.home / "a"), "origin/main")
        self.git("worktree", "add", "-q", str(self.home / "b"), "pr-1")
        self.assertIn("auditing there", self.git("audit-pr", "1", cwd=self.home / "a"))
        self.assertEqual(self.git("status", "--porcelain", cwd=self.home / "b"), "A pr-1.py")
