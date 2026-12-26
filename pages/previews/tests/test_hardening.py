"""What an attacker would try against PR-preview reviews, and that each attempt fails. From an audit of the tool:
every test here is a hole that was open, or a defence that has to stay."""

import json
import re
import os
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.core.cache import cache
from django.http import Http404
from django.test import Client, RequestFactory, SimpleTestCase, override_settings

from pages.previews import review

from .test_review import BOX, HEAD, HEAD_SHA, MASTER, MERGED, PLAIN_STATIC, TWINS, context, harder, twins

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
ENV = {"GITHUB_APP_CLIENT_ID": "Iv1.test", "GITHUB_APP_CLIENT_SECRET": "s3cret", "MAIN_SITE_URL": "",
       "PREVIEW_SITE_URL": "", "REVIEW_COMMITS": "1"}
COMMENT = {"kind": "comment", "path": MASTER, "start": 5, "end": 9, "body": "A comment"}
EDIT = {"id": "e1", "kind": "suggestion", "path": MASTER, "start": 5, "end": 9,
        "replacement": "# Rays\n\nLight travels in straight lines."}


class Flow(SimpleTestCase):
    """A review on its way to GitHub, with GitHub mocked."""

    def setUp(self):
        cache.clear()
        review._STARTS._spent.clear()
        review._RENDERING._spent.clear()
        for patcher in (mock.patch.dict(os.environ, ENV),
                        mock.patch.object(review, "_context_for", side_effect=lambda pr: context()),
                        mock.patch.object(review, "_github_get", return_value={
                            "head": {"ref": "fix-rays", "sha": HEAD_SHA, "repo": {"full_name": "o/r"}}})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def start(self, items=(COMMENT,), client=None, url="/review/pr-7/start/", **extra):
        draft = json.dumps({"items": list(items), **extra})
        return (client or self.client).post(url, {"draft": draft, "back": "/pr-preview/pr-7/x/"})

    def github(self, grant_status=204, ref="fix-rays"):
        """Mocks of requests' functions, recording each call as (method, url, kwargs)."""
        calls = []

        def answer(status=200, body=None, content=b""):
            r = mock.Mock(ok=status < 400, status_code=status, content=content)
            r.json.return_value = body or {}
            r.raise_for_status = mock.Mock(side_effect=None if status < 400 else review.requests.HTTPError(str(status)))
            return r

        def get(url, **kw):
            calls.append(("GET", url, kw))
            if "/git/ref/heads/" in url:
                return answer(body={"object": {"sha": HEAD_SHA}})
            if "/contents/" in url:
                return answer(content="\n".join(HEAD).encode())
            if url.endswith("/comments"):  # the pull request's comments, read before a review is posted: none yet
                return answer(body=[])
            return answer(body={"tree": {"sha": "t0"}})

        def post(url, **kw):
            calls.append(("POST", url, kw))
            if url.endswith("/login/oauth/access_token"):
                return answer(body={"access_token": "ghu_token", "refresh_token": "ghr_refresh"})
            return answer(201, {"sha": "c" * 40, "html_url": "https://github.com/o/r/pull/7#r1"})

        def patch(url, **kw):
            calls.append(("PATCH", url, kw))
            return answer()

        def delete(url, **kw):
            calls.append(("DELETE", url, kw))
            return answer(grant_status if url.endswith("/grant") else 204)

        fakes = dict(get=get, post=post, patch=patch, delete=delete)
        return calls, mock.patch.multiple(review.requests, **{k: mock.DEFAULT for k in fakes}), fakes

    def finish(self, confirm, client=None, **github):
        client = client or self.client
        auth = client.post(f"/review/{confirm.context['review_id']}/authorize/")
        state = parse_qs(urlsplit(auth["Location"]).query)["state"][0]
        calls, mocks, fakes = self.github(**github)
        with mocks as m:
            for name, fn in fakes.items():
                m[name].side_effect = fn
            landed = client.get("/review/github/callback/", {"code": "c0de", "state": state})
        return landed, calls


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class PathTests(SimpleTestCase):
    def test_a_master_path_cannot_climb_out_of_its_folder(self):
        ok = review.MASTER_PATH_RE.match
        self.assertTrue(ok(MASTER))
        self.assertTrue(ok("infrastructure/chapters/chapter1_transformer_interp/section_3_probing/master_1_3_2.py"))
        for path in ("infrastructure/chapters/../../.github/workflows/master_x.py",
                     "infrastructure/chapters/../../../../../other/repo/contents/master_x.py",
                     "infrastructure/chapters/./master_x.py", "infrastructure/chapters/.hidden/master_x.py",
                     "infrastructure/chapters//master_x.py", "/infrastructure/chapters/master_x.py",
                     "infrastructure/chapters/a/master_x.py\n", "infrastructure/chapters/a b/master_x.py",
                     "infrastructure/chapters/a/master_x.py?ref=main", "infrastructure/chapters/a/master_x.py#x",
                     "infrastructure/chapters/a%2F..%2F/master_x.py"):
            self.assertIsNone(ok(path), path)


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class PatchTests(Flow):
    """"Download as .patch": a review's edits as a patch file against the pull request's head."""

    URL = "/review/pr-7/patch/"

    def test_the_edits_of_a_review_as_a_patch(self):
        resp = self.start([EDIT, COMMENT], url=self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Disposition"], 'attachment; filename="pr-7-edits.patch"')
        self.assertTrue(resp["Content-Type"].startswith("text/x-patch"))
        self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
        note, diff = resp.content.decode().split("\n\n", 1)
        self.assertEqual(note.split("\n"), [
            f"Edits from the website preview of ARENA-education/ARENA_materials#7, against commit {HEAD_SHA}.",
            "Apply them on the pull request's branch with:  git apply <this file>",
            "(1 comment of the review is not in it.)",
        ])
        quotes = "'" * 3
        self.assertEqual(diff.split("\n"), [
            f"diff --git a/{MASTER} b/{MASTER}", f"--- a/{MASTER}", f"+++ b/{MASTER}", "@@ -3,7 +3,7 @@",
            " r" + quotes, " # Rays", " ", "-Light travels in **straight** lines.", "+Light travels in straight lines.", " " + quotes, " ",
            " # ! CELL TYPE: code", "",
        ])

    def test_applied_to_the_file_at_the_head_it_gives_the_edited_file(self):
        """(read as `git apply` reads it: each hunk's lines found where it says, the - lines out and the + lines in)"""
        removal = {"kind": "suggestion", "path": MASTER, "start": 15, "end": 16, "replacement": "def ray(x, y):\n    return x + y\n\nprint(ray(1, 2))"}
        diff = self.start([EDIT, removal], url=self.URL).content.decode().split("\n\n", 1)[1].split("\n")
        result, at = [], 0
        for line in diff:
            if (hunk := re.match(r"@@ -(\d+)", line)):
                result += HEAD[at:int(hunk.group(1)) - 1]
                at = int(hunk.group(1)) - 1
            elif line[:1] in (" ", "-") and not line.startswith("---"):
                self.assertEqual(HEAD[at], line[1:])
                result += [line[1:]] if line[0] == " " else []
                at += 1
            elif line.startswith("+") and not line.startswith("+++"):
                result.append(line[1:])
        result += HEAD[at:]
        self.assertEqual(result, HEAD[:5] + ["Light travels in straight lines."] + HEAD[6:12] + ["def ray(x, y):", "    return x + y", "", "print(ray(1, 2))"])

    def test_edits_to_two_copies_of_the_same_lines(self):
        """Two exercises with the same difficulty box, both made harder: each edit is put on its own box."""
        with mock.patch.object(review, "_context_for", side_effect=lambda pr: twins()):
            resp = self.start([harder(25), harder(8)], url=self.URL)
            one = self.start([harder(25)], url=self.URL)
        self.assertEqual(resp.status_code, 200, resp.content.decode()[:300])
        diff = resp.content.decode().split("\n\n", 1)[1].split("\n")
        self.assertEqual([l for l in diff if l.startswith("@@")], ["@@ -6,7 +6,7 @@", "@@ -23,7 +23,7 @@"])
        self.assertEqual([l for l in diff if l[:1] in ("+", "-") and l[:3] not in ("+++", "---")],
                         ["-> Difficulty: 1", "+> Difficulty: 2"] * 2)
        self.assertEqual([l for l in one.content.decode().split("\n") if l.startswith("@@")], ["@@ -23,7 +23,7 @@"], "the second box alone")

    def test_an_edit_of_lines_main_wrote_never_lands_on_a_copy(self):
        """The second exercise's box, which the pull request's file has with another line in it, or not at all."""
        def patch(head):
            ctx = twins()
            ctx._maps[MASTER] = (TWINS, head, review._LineMap(TWINS, head))
            with mock.patch.object(review, "_context_for", return_value=ctx):
                return self.start([harder(25)], url=self.URL)

        older = patch(TWINS[:26] + ["> Importance: 2"] + TWINS[27:])
        self.assertEqual([l for l in older.content.decode().split("\n") if l.startswith("@@")], ["@@ -23,7 +23,7 @@"], "the second box")
        self.assertContains(patch(TWINS[:17]), "isn&#x27;t in the pull request&#x27;s file here", status_code=400)

    def test_no_patch_without_edits_or_without_a_change(self):
        only_comments = self.start([COMMENT], url=self.URL)
        self.assertContains(only_comments, "There are no edits to put in a patch", status_code=400)
        same = {**EDIT, "replacement": "# Rays\n\nLight travels in **straight** lines."}
        self.assertContains(self.start([same], url=self.URL), "don&#x27;t change anything", status_code=400)
        self.assertEqual(self.client.get(self.URL).status_code, 405)
        self.assertContains(self.client.post(self.URL, {"draft": "not json"}), "couldn&#x27;t be read", status_code=400)

    def test_the_pages_offer_it(self):
        confirm = self.start([EDIT]).content.decode()
        self.assertIn('<form id="review-patch-form" method="post" action="/review/pr-7/patch/" hidden>', confirm)
        self.assertIn('form="review-patch-form"', confirm)
        held = re.search(r'<textarea name="draft">(.*?)</textarea>', confirm, re.S).group(1)
        import html

        self.assertEqual(json.loads(html.unescape(held)), {"items": [EDIT]})
        self.assertNotIn("review-patch-form", self.start([COMMENT]).content.decode(), "nothing to download for comments alone")
        with mock.patch.dict(os.environ, {"MAIN_SITE_URL": "https://learn.example", "PREVIEW_SITE_URL": "https://previews.example"}):
            preview = {"pr": 7, "masters": [MASTER], "pr_url": "x"}
            request = self.client.get("/").wsgi_request if False else None
            self.assertEqual(review.page_config(preview, object())["patchUrl"], "https://learn.example/review/pr-7/patch/")


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class BeforeApiTests(Flow):
    """What the editor's "Undo the PR's change" asks the site: a part of the page as it was before the pull request."""

    URL = "/pr-preview/pr-7/api/review/before/"

    def test_it_answers_for_a_cell_of_the_preview(self):
        quotes = "'" * 3
        patch = "\n".join(["@@ -3,6 +3,6 @@ x", " r" + quotes, " # Rays", " ", "-Light is a wave.", "+Light travels in **straight** lines.", " " + quotes, " "])
        with mock.patch.object(review, "_context_for", side_effect=lambda pr: context(patch=patch)):
            resp = self.client.get(self.URL, {"path": MASTER, "start": 5, "end": 9})
        self.assertEqual(resp.json(), {"lines": ["# Rays", "", "Light is a wave."], "new": False})

    def test_bad_requests(self):
        self.assertEqual(self.client.get(self.URL, {"path": MASTER, "start": "x", "end": 9}).status_code, 400)
        with mock.patch("pages.views.get_all_chapters", return_value=[]):  # (the 404 page lists the chapters)
            other = self.client.get(self.URL, {"path": "infrastructure/chapters/other/master_9_9.py", "start": 1, "end": 3})
        self.assertEqual(other.status_code, 404)
        self.assertEqual(self.client.post(self.URL, {"path": MASTER, "start": 5, "end": 9}).status_code, 405)

    def test_github_not_answering_is_said(self):
        with mock.patch.object(review.ReviewContext, "before", side_effect=review.requests.ConnectionError("down")):
            resp = self.client.get(self.URL, {"path": MASTER, "start": 5, "end": 9})
        self.assertEqual((resp.status_code, resp.json()), (502, {"error": "Couldn't read the pull request from GitHub"}))


class StalePageTests(Flow):
    """A page loaded before the preview was last rebuilt has the older build's line numbers for its blocks (a
    browser keeps a page for five minutes, and a tab can stay open for hours). Asked about a block by such lines,
    the site says the page is out of date instead of answering for whatever those lines are now."""

    def ask(self, url, start, end, digest=None):
        params = {"path": MASTER, "start": start, "end": end}
        if digest is not None:
            params["hash"] = digest
        with mock.patch.object(review, "_context_for", side_effect=lambda pr: context()):
            return self.client.get(f"/pr-preview/pr-7/api/review/{url}/", params)

    def test_a_block_asked_for_by_its_own_lines_is_answered(self):
        digest = review.block_hash(MERGED[4:9])  # the markdown cell, lines 5-9, as its marker hashes it
        resp = self.ask("source", 5, 9, digest)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["lines"], ["# Rays", "", "Light travels in **straight** lines."])
        self.assertEqual(self.ask("before", 5, 9, digest).status_code, 200)

    def test_lines_that_arent_the_blocks_any_more_are_not_answered_for(self):
        digest = review.block_hash(MERGED[4:9])
        for url in ("source", "before"):
            # the preview has been rebuilt with two more lines above: the page still says lines 3-7
            resp = self.ask(url, 3, 7, digest)
            self.assertEqual(resp.status_code, 409, url)
            self.assertTrue(resp.json()["stale"])
            self.assertIn("older than the pull request's preview", resp.json()["error"])
            # ...and likewise if the block's text is what changed
            self.assertEqual(self.ask(url, 5, 9, "0" * 8).status_code, 409, url)

    def test_a_page_that_gives_no_hash_is_answered_as_before(self):
        # (pages of previews built before markers carried a hash, and this site's own earlier script)
        self.assertEqual(self.ask("source", 5, 9).status_code, 200)
        self.assertEqual(self.ask("source", 5, 9, "").status_code, 200)

    def test_locate(self):
        ctx = context()
        with self.assertRaises(review.Stale):
            ctx.locate(MASTER, 5, 9, "0" * 8)
        self.assertEqual(ctx.locate(MASTER, 5, 9, review.block_hash(MERGED[4:9]))["head_start"], 4)


class ApiAnswersTests(Flow):
    """What the preview's script asks the site is always answered in JSON: a "not found" or an error is something
    the page can show, not a page of HTML it can't read."""

    def test_not_found_is_json(self):
        with mock.patch.object(review, "_context_for", side_effect=lambda pr: context()):
            blank = self.client.get("/pr-preview/pr-7/api/review/source/", {"path": MASTER, "start": 4, "end": 4})
            other = self.client.get("/pr-preview/pr-7/api/review/master/", {"path": "infrastructure/chapters/x/master_9_9.py"})
        for resp in (blank, other):
            self.assertEqual(resp.status_code, 404)
            self.assertEqual(resp["Content-Type"], "application/json")
            self.assertTrue(resp.json()["error"])

    def test_an_error_is_json(self):
        with mock.patch.object(review, "_context_for", side_effect=RuntimeError("boom")), self.assertLogs(review.logger, "ERROR"):
            for url in ("source", "before", "master", "comments"):
                resp = self.client.get(f"/pr-preview/pr-7/api/review/{url}/", {"path": MASTER, "start": 5, "end": 9})
                self.assertEqual((resp.status_code, resp["Content-Type"]), (500, "application/json"), url)
                self.assertNotIn("boom", resp.content.decode(), "what went wrong is logged, not shown")


class SourcesKeptTests(SimpleTestCase):
    """Every click on Edit asks where a block is in the pull request: what that needs of a master file (its lines,
    the pull request's, and which match) is worked out once for a build of the preview, not on each request."""

    def setUp(self):
        review._sources.clear()
        self.merged = "\n".join(MERGED)
        self.fetched = []
        get = mock.patch.object(review, "_github_get", side_effect=lambda path, **kw: self.fetched.append(path) or "\n".join(HEAD))
        get.start()
        self.addCleanup(get.stop)
        self.addCleanup(review._sources.clear)

    def ctx(self):
        made = review.ReviewContext({"pr": 7, "head_sha": HEAD_SHA, "masters": [MASTER]}, lambda path: self.merged)
        made._files = {}  # (the pull request's diff isn't what is kept here)
        return made

    def test_the_second_request_reuses_the_first(self):
        with mock.patch.object(review, "_LineMap", wraps=review._LineMap) as mapped:
            first = self.ctx().sources(MASTER)
            again = self.ctx().sources(MASTER)
            self.assertIs(again[2], first[2])
            self.assertEqual((mapped.call_count, len(self.fetched)), (1, 1))
            self.assertEqual(self.ctx().locate(MASTER, 5, 9)["head_start"], 4)
            # the preview is rebuilt: its master file is another text, so nothing kept for the old one is used
            self.merged = "\n".join(["# a line more"] + MERGED)
            self.assertEqual(self.ctx().locate(MASTER, 6, 10)["head_start"], 4)
            self.assertEqual(mapped.call_count, 2)

    def test_only_so_many_are_kept(self):
        for k in range(review._SOURCES_KEPT + 5):
            self.merged = "\n".join(MERGED + [f"# {k}"])
            self.ctx().sources(MASTER)
        self.assertEqual(len(review._sources), review._SOURCES_KEPT)


class LineMapTests(SimpleTestCase):
    def test_lines_are_matched_where_the_text_is_the_same_in_order(self):
        import random

        rng = random.Random(0)
        for _ in range(300):
            merged = [rng.choice(["", "a", "b", "c", "# %%", "x = 1"]) for _ in range(rng.randint(0, 40))]
            head = list(merged)
            for _ in range(rng.randint(0, 4)):
                k = rng.randint(0, len(head))
                head[k : k + rng.randint(0, 2)] = [rng.choice(["", "new", "a"]) for _ in range(rng.randint(0, 2))]
            to_head = review._LineMap(merged, head).to_head
            pairs = sorted(to_head.items())
            self.assertTrue(all(merged[m - 1] == head[h - 1] for m, h in pairs))
            self.assertEqual([h for _, h in pairs], sorted({h for _, h in pairs}), "in order, each line of the head once")
            if merged == head:
                self.assertEqual(len(pairs), len(merged))

    def test_a_long_file_is_quick(self):
        import time

        merged = [line for k in range(20000) for line in (f"line {k}", "")]
        head = list(merged)
        head[10] = "changed"
        head[-10] = "changed too"
        began = time.monotonic()
        mapped = review._LineMap(merged, head)
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(len(mapped.to_head), len(merged) - 2)


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class MathsTests(Flow):
    """The confirmation pages draw the $...$ in a change as maths, with a tick box to see it as typed. The renderer
    is a copy that is part of the site, since nothing from another site runs on the pages that sign in to GitHub."""

    MATHS = {**EDIT, "replacement": "# Rays\n\nLight travels $c \\cdot t$ in straight lines."}
    SCRIPTS = ["previews/vendor/katex-0.16.9/katex.min.js", "previews/vendor/katex-0.16.9/auto-render.min.js", "previews/js/maths.js"]

    def test_a_change_with_maths_in_it_gets_the_renderer_and_the_tick_box(self):
        html = self.start([self.MATHS]).content.decode()
        self.assertIn('<input type="checkbox" id="review-maths-typed">', html)
        at = [html.index(f'<script src="/static/{script}"></script>') for script in self.SCRIPTS]
        self.assertEqual(at, sorted(at), "the renderer, then what uses it")
        self.assertIn('<div class="review-diff review-diff-prose">', html)
        self.assertIn('<span class="review-diff-text">Light travels $c \\cdot t$ in straight lines.</span>', html,
                      "the line as typed is on the page: the script adds the drawn one beside it")
        self.assertEqual([src for src in re.findall(r"<script[^>]*\ssrc=[\"']([^\"']+)", html) if not src.startswith("/static/")], [])

    def test_a_change_without_maths_loads_none_of_it(self):
        html = self.start([EDIT]).content.decode()
        self.assertNotIn("katex.min.js", html)
        self.assertNotIn("review-maths-typed", html)

    def test_the_commit_page_shows_maths_as_typed(self):
        """It shows whole files' changes, code and prose together, and a $ in code isn't maths."""
        html = self.start([self.MATHS], url="/review/pr-7/commit/").content.decode()
        self.assertIn("Light travels $c \\cdot t$ in straight lines.", html)
        self.assertNotIn("katex.min.js", html)
        self.assertNotIn("review-maths-typed", html)

    def test_a_dollar_in_a_code_cell_is_not_maths(self):
        code = {"kind": "suggestion", "path": MASTER, "start": 15, "end": 16, "replacement": 'def ray(x):\n    return f"${x} and $5"'}
        resp = self.start([code])
        self.assertFalse(resp.context["maths"])
        html = resp.content.decode()
        self.assertIn('<div class="review-diff">', html)
        self.assertNotIn("katex.min.js", html)

    def test_the_renderer_is_the_copy_that_was_checked(self):
        """KaTeX 0.16.9 as its authors published it: these are the hashes their documentation gives for the two
        files (and the files are the ones in the npm package, which was checked against the registry's own hash)."""
        import base64
        import hashlib

        from django.contrib.staticfiles import finders

        published = {
            "katex.min.js": "sha384-XjKyOOlGwcjNTAIQHIpgOno0Hl1YQqzUOEleOLALmuqehneUG+vnGctmUb0ZY0l8",
            "auto-render.min.js": "sha384-+VBxd3r6XgURycqtZ117nYw44OOcIax56Z4dCRWbxyPt0Koah1uHoK0o4+/RRE05",
        }
        for name, expected in published.items():
            with open(finders.find(f"previews/vendor/katex-0.16.9/{name}"), "rb") as f:
                self.assertEqual("sha384-" + base64.b64encode(hashlib.sha384(f.read()).digest()).decode(), expected, name)


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class ReportTests(Flow):
    """A page that says nothing was posted shows what the preview sent, in a box to copy into a report of a fault
    (the review that was refused with "an edit needs a change" had to be dug out of the browser by hand)."""

    REMOVAL = {"kind": "suggestion", "path": MASTER, "start": 5, "end": 9}  # no "replacement": refused

    def test_a_refused_review_shows_what_was_sent_and_the_way_back(self):
        resp = self.start([self.REMOVAL, {**COMMENT, "body": "Is <b>this</b> right? τ"}])
        self.assertContains(resp, "an edit needs a change", status_code=400)
        self.assertContains(resp, "What you were submitting", status_code=400)
        self.assertContains(resp, 'data-copy="review-report-text"', status_code=400)
        self.assertContains(resp, 'href="/pr-preview/pr-7/x/"', status_code=400)
        self.assertEqual(json.loads(resp.context["report"]), {"items": [self.REMOVAL, {**COMMENT, "body": "Is <b>this</b> right? τ"}]})
        html = resp.content.decode()
        self.assertIn("Is &lt;b&gt;this&lt;/b&gt; right? τ", html, "as text: its markup escaped, its letters as they are")
        self.assertNotIn("<b>this</b>", html)

    def test_a_preview_that_is_gone_gives_the_work_back(self):
        """Its pull request was merged since the page was opened, say: then the preview, with the draft, is a 404 too."""
        for url in ("/review/pr-7/start/", "/review/pr-7/patch/", "/review/pr-7/commit/"):
            with mock.patch.object(review, "_context_for", side_effect=review.Http404("gone")):
                resp = self.start([EDIT], url=url)
            self.assertContains(resp, "This preview is gone", status_code=400)
            self.assertContains(resp, "Copy this before you leave the page", status_code=400)
            self.assertEqual(json.loads(resp.context["report"]), {"items": [EDIT]})
            for wrong in ("still in your browser", "Back to the preview"):
                self.assertNotContains(resp, wrong, status_code=400)

    def test_what_was_sent_is_shown_with_nothing_hidden_in_it(self):
        """Characters that don't show (here one that reverses the text after it, and an invisible tag letter) are
        written as escapes: the box reads as what it is, and is still the same JSON."""
        sent = {"items": [self.REMOVAL, {**COMMENT, "body": "safe\u202eevil \U000e0041"}]}
        resp = self.client.post("/review/pr-7/start/", {"draft": json.dumps(sent, ensure_ascii=False)})
        report = resp.context["report"]
        self.assertIn("safe\\u202eevil \\udb40\\udc41", report)
        self.assertIsNone(review._HIDDEN_RE.search(report))
        self.assertEqual(json.loads(report), sent)

    def test_what_cannot_be_read_is_shown_as_it_came_cut_to_a_length(self):
        for raw, expect in [("not json <script>alert(1)</script>", "not json &lt;script&gt;alert(1)&lt;/script&gt;"),
                            ('{"items": [{"kind": "comment", "body": "\\ud800"', "\\ud800"),
                            ("x\u202ey", "x⟦U+202E RIGHT-TO-LEFT OVERRIDE⟧y")]:
            resp = self.client.post("/review/pr-7/start/", {"draft": raw})
            self.assertContains(resp, expect, status_code=400)
            self.assertNotIn("<script>alert", resp.content.decode())
        half = '{"items":[{"kind":"comment","path":"%s","start":5,"end":9,"body":"\\ud800"}]}' % MASTER
        resp = self.client.post("/review/pr-7/start/", {"draft": half})
        self.assertEqual(resp.status_code, 400, "half a surrogate pair can't be sent as it is: it is shown as an escape")
        self.assertIn("\\ud800", resp.context["report"])
        resp.content.decode("utf-8")
        long = review.report_of("z" * (review.MAX_REPORT + 500))
        self.assertTrue(long.endswith("(500 more characters, not shown)") and len(long) < review.MAX_REPORT + 100)
        self.assertEqual(review.report_of(""), "")

    def test_a_review_that_can_be_posted_has_no_such_box(self):
        self.assertNotContains(self.start(), "What you were submitting")

    def test_the_confirmation_pages_have_copy_my_edits(self):
        """The same text as "Copy my edits" on a preview gives, to keep or to paste into "Restore…" elsewhere: what
        the preview sent, with all a draft needs (each edit's id and the kind of cell it is in go along for this)."""
        sent = {"kind": "suggestion", "path": MASTER, "start": 5, "end": 9, "id": "e1", "cellType": "markdown",
                "original": "# Rays\n\nLight travels in **straight** lines.", "replacement": "# Rays\n\nLight <b>bends</b>."}
        for url in ("/review/pr-7/start/", "/review/pr-7/commit/"):
            page = self.start([sent], url=url)
            html = page.content.decode()
            self.assertEqual(page.status_code, 200, url)
            self.assertIn('data-copy="review-draft-text"', html, url)
            self.assertIn("<span>Copy my edits</span>", html, url)
            self.assertIn('<script src="/static/previews/js/copy.js"></script>', html, url)
            held = re.search(r'<pre id="review-draft-text" hidden>(.*?)</pre>', html, re.S)
            self.assertIsNotNone(held, url)
            self.assertNotIn("<b>bends</b>", held.group(1))
            self.assertEqual(json.loads(page.context["report"]), {"items": [sent]})
        # ...and on the review's page each card can be copied by itself (copy.js takes it out of the same text)
        two = self.start([sent, COMMENT]).content.decode()
        self.assertEqual(re.findall(r'class="review-copy review-copy-one" data-copy="review-draft-text" data-copy-item="(\d+)"', two), ["0", "1"])

    def test_a_review_github_refuses_shows_it_too(self):
        confirm = self.start([COMMENT])
        auth = self.client.post(f"/review/{confirm.context['review_id']}/authorize/")
        state = parse_qs(urlsplit(auth["Location"]).query)["state"][0]
        cancelled = self.client.get("/review/github/callback/", {"error": "access_denied", "state": state})
        self.assertContains(cancelled, "GitHub sign-in was cancelled")
        self.assertContains(cancelled, "What you were submitting")
        self.assertEqual(json.loads(cancelled.context["report"]), {"items": [COMMENT]})
        self.assertContains(cancelled, 'href="/pr-preview/pr-7/x/"')

    def test_a_review_that_was_posted_has_none(self):
        landed, _ = self.finish(self.start([COMMENT]))
        done = self.client.get(landed["Location"])
        self.assertContains(done, "Posted 1 comment")
        self.assertNotContains(done, "What you were submitting")
        self.assertContains(done, 'href="/pr-preview/pr-7/x/#rv-posted="', msg_prefix="with the way back to the preview")

    def test_what_was_posted_is_named_in_the_way_back_to_the_draft(self):
        items = [{**COMMENT, "id": "c1"}, {**EDIT, "id": "e1"}]
        landed, _ = self.finish(self.start(items))
        self.assertContains(self.client.get(landed["Location"]), 'href="/pr-preview/pr-7/x/#rv-posted=c1.e1"')
        # ...and not when something wasn't posted: then all of it stays in the draft
        with mock.patch.object(review, "_post_review", return_value={"posted": 1, "errors": ["no"], "url": "", "summary": False}):
            landed, _ = self.finish(self.start(items))
        partly = self.client.get(landed["Location"])
        self.assertContains(partly, 'href="/pr-preview/pr-7/x/"')
        self.assertNotContains(partly, "rv-posted")

    def test_a_file_the_pull_request_does_not_change_is_said_before_the_sign_in(self):
        ctx = context()
        ctx._files = {"infrastructure/core/x.py": {"filename": "infrastructure/core/x.py", "patch": "@@ -1 +1 @@"}}
        with mock.patch.object(review, "_context_for", return_value=ctx):
            self.assertContains(self.start([COMMENT]), "doesn&#x27;t change master_0_1.py", status_code=400)


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class DraftTests(Flow):
    def test_inputs_that_used_to_crash_are_refused(self):
        surrogate = '{"items":[{"kind":"comment","path":"%s","start":5,"end":9,"body":"\\ud800"}]}' % MASTER
        for name, raw in [("nested", "[" * 100_000), ("nested object", '{"items":' + "[" * 100_000), ("half a surrogate pair", surrogate)]:
            resp = self.client.post("/review/pr-7/start/", {"draft": raw})
            self.assertEqual(resp.status_code, 400, name)

    def test_an_edit_that_changes_nothing_is_not_an_empty_comment(self):
        nothing = {"kind": "suggestion", "path": MASTER, "start": 5, "end": 9}
        self.assertEqual(self.start([nothing]).status_code, 400)
        unchanged = {**nothing, "replacement": "# Rays\n\nLight travels in **straight** lines."}
        resp = self.start([unchanged])
        self.assertContains(resp, "doesn&#x27;t change anything", status_code=400)
        self.assertEqual(self.start([{**unchanged, "body": "Why bold?"}]).status_code, 200, "with a comment, it is one")

    def test_size_limits(self):
        big = "x" * (review.MAX_TEXT + 1)
        self.assertEqual(self.start([{**COMMENT, "body": big}]).status_code, 400)
        self.assertEqual(self.start([{**EDIT, "replacement": "# Rays\n\n" + big}]).status_code, 200,
                         "an edit can be as long as the longest block of the course")
        self.assertEqual(self.start([{**EDIT, "replacement": "x" * (review.MAX_EDIT + 1)}]).status_code, 400)
        many = [{**EDIT, "replacement": "y" * 50_000}] * 7
        self.assertContains(self.start(many), "too much text", status_code=400)

    def test_a_comment_longer_than_github_takes_is_refused_before_sign_in(self):
        long_lines = "\n".join("z" * 100 for _ in range(590))  # 59,000 characters, every line of the block changed
        with mock.patch.object(review, "MAX_COMMENT", 1000):
            resp = self.start([{**EDIT, "replacement": long_lines}])
        self.assertContains(resp, "changes too much to post as one comment", status_code=400)


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class MovedBlockTests(Flow):
    """A draft written before the pull request's last push has the line numbers its blocks had then."""

    TEXT = "Light travels in **straight** lines."  # line 8 of the preview's master now
    HASH = review.block_hash([TEXT])

    def test_an_edit_follows_its_block_to_its_new_lines(self):
        stale = {"kind": "suggestion", "path": MASTER, "start": 6, "end": 6, "hash": self.HASH, "original": self.TEXT,
                 "replacement": "Light travels in straight lines."}
        resp = self.start([stale])
        self.assertEqual(resp.status_code, 200)
        planned = resp.context["planned"][0]
        self.assertEqual(planned["diff"], [("-", self.TEXT), ("+", "Light travels in straight lines.")],
                         "the edit replaces its own paragraph, not the heading that is on line 6 now")
        _, calls = self.finish(resp)
        posted = next(c for c in calls if c[1].endswith("/reviews"))[2]["json"]["comments"][0]
        self.assertEqual(posted["line"], 6, "line 8 of the preview's master is line 6 of the PR's head")
        self.assertIn("```suggestion\nLight travels in straight lines.\n```", posted["body"])

    def test_a_comment_follows_its_block_by_the_markers_hash_alone(self):
        resp = self.start([{"kind": "comment", "path": MASTER, "start": 6, "end": 6, "hash": self.HASH, "body": "Why bold?"}])
        self.assertEqual(resp.context["planned"][0]["lines"], (6, 6))
        _, calls = self.finish(resp)
        self.assertEqual(next(c for c in calls if c[1].endswith("/reviews"))[2]["json"]["comments"][0]["line"], 6)

    def test_by_its_text_when_an_older_draft_has_no_hash(self):
        ctx = context()
        self.assertEqual(ctx.anchor({"path": MASTER, "start": 6, "end": 6, "original": self.TEXT}), (8, 8))
        self.assertEqual(ctx.anchor({"path": MASTER, "start": 5, "end": 9, "original": "# Rays\n\n" + self.TEXT}), (5, 9),
                         "a whole cell, with its wrapper lines, as older previews marked them")
        self.assertEqual(ctx.anchor({"path": MASTER, "start": 6, "end": 6}), (6, 6), "nothing to go by: as it says")

    def test_nothing_is_posted_when_the_block_is_gone(self):
        gone = {"kind": "suggestion", "path": MASTER, "start": 8, "end": 8, "hash": review.block_hash(["Light bends."]),
                "original": "Light bends.", "replacement": "Light never bends."}
        for url in ("/review/pr-7/start/", "/review/pr-7/commit/"):
            resp = self.start([COMMENT, gone], url=url)
            self.assertContains(resp, "has changed the text under one of your comments", status_code=409)
            self.assertContains(resp, "master_0_1.py near line 8", status_code=409)
            self.assertNotIn("review_id", resp.context)

    def test_two_copies_of_a_block_are_not_guessed_between(self):
        twice = ["x", self.TEXT, "y", self.TEXT, "z"]
        ctx = review.ReviewContext({"pr": 7, "head_sha": HEAD_SHA, "masters": [MASTER]}, lambda path: "\n".join(twice))
        ctx._maps[MASTER] = (twice, twice, review._LineMap(twice, twice))
        self.assertEqual(ctx.anchor({"path": MASTER, "start": 4, "end": 4, "hash": self.HASH}), (4, 4), "still where it says")
        with self.assertRaises(review.Moved):
            ctx.anchor({"path": MASTER, "start": 3, "end": 3, "hash": self.HASH})

    def test_two_copies_are_told_apart_by_the_heading_above(self):
        """Two exercises' difficulty boxes: an edit of one never goes to the other."""
        first, second = [i + 1 for i in review._find(TWINS, BOX)]
        item = {**harder(2), "hash": review.block_hash(BOX), "original": "\n".join(BOX)}
        for by in (item, {**item, "hash": None}):
            for name, start in (("MLP", first), ("GatedMLP", second)):
                draft = review.parse_draft(json.dumps({"items": [{**by, "under": f"### Exercise - implement `{name}`"}]}))
                self.assertEqual(twins().anchor(draft["items"][0]), (start, start + 5))
            with self.assertRaises(review.Moved):  # (its own has changed: not on the one that is on its old lines now)
                twins().anchor({**by, "start": first, "end": first + 5, "under": "### Exercise - implement `ReLU`"})
            with self.assertRaises(review.Moved):  # (nor on the only one left)
                twins(TWINS[:17]).anchor({**by, "under": "### Exercise - implement `GatedMLP`"})


class NewFileTests(SimpleTestCase):
    """A new day's master is a file the PR adds. GitHub's API sends no patch for one as long as that (checked on a
    5,000-line file: no patch, and line comments and suggestions accepted on any line)."""

    def test_every_line_of_an_added_file_is_in_the_diff(self):
        ctx = context()
        ctx._files = {MASTER: {"filename": MASTER, "status": "added"}}  # no "patch"
        where = ctx.locate(MASTER, 5, 9)
        self.assertTrue(where["in_diff"])
        self.assertEqual(where["hunks"], [(where["head_start"], where["head_end"])], "the whole block")
        planned = review.build_comment({**EDIT}, where)
        self.assertEqual((planned["mode"], planned["is_suggestion"]), ("line", True), "a one-click suggestion")

    def test_a_changed_file_without_a_patch_is_not_assumed_to_be(self):
        ctx = context()
        ctx._files = {MASTER: {"filename": MASTER, "status": "modified"}}
        self.assertFalse(ctx.locate(MASTER, 5, 9)["in_diff"])
        self.assertEqual(review.build_comment({**EDIT}, ctx.locate(MASTER, 5, 9))["mode"], "file")


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class InvisibleCharacterTests(Flow):
    def test_reveal(self):
        self.assertEqual(review.reveal("a\u202eb"), "a⟦U+202E RIGHT-TO-LEFT OVERRIDE⟧b")
        self.assertEqual(review.reveal("zero\u200bwidth"), "zero⟦U+200B ZERO WIDTH SPACE⟧width")
        self.assertIn("⟦U+0000", review.reveal("nul\u0000"))
        for kept in ("1\ufe0f\u20e3 First", "👨\u200d💻", "tab\tand\nnewline", "naïve café — “quotes”", "数学 𝛼"):
            self.assertEqual(review.reveal(kept), kept)

    def test_the_confirmation_page_shows_them(self):
        resp = self.start([{**EDIT, "replacement": "# Rays\n\nLight \u202etravels in straight lines.", "body": "ok\u200b"}])
        self.assertContains(resp, "⟦U+202E RIGHT-TO-LEFT OVERRIDE⟧")
        self.assertContains(resp, "⟦U+200B ZERO WIDTH SPACE⟧")
        self.assertContains(resp, "invisible characters")
        self.assertNotContains(resp, "\u202e")
        self.assertNotContains(self.start(), "invisible characters")

    def test_the_commit_page_shows_them(self):
        resp = self.start([{**EDIT, "replacement": "# Rays\n\nLight \u2066travels."}], url="/review/pr-7/commit/")
        self.assertContains(resp, "⟦U+2066 LEFT-TO-RIGHT ISOLATE⟧")
        self.assertContains(resp, "invisible characters")


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class SignInTests(Flow):
    def test_sign_in_needs_the_sites_own_form(self):
        strict = Client(enforce_csrf_checks=True)
        confirm = self.start(client=strict)
        review_id = confirm.context["review_id"]
        self.assertEqual(strict.post(f"/review/{review_id}/authorize/").status_code, 403, "no token")
        token = confirm.context["csrf_token"]
        url = f"/review/{review_id}/authorize/"
        self.assertEqual(strict.post(url, {"csrfmiddlewaretoken": token}, HTTP_ORIGIN="https://evil.example").status_code, 403)
        self.assertEqual(strict.post(url, {"csrfmiddlewaretoken": token}).status_code, 302)

    def test_a_review_id_is_no_use_in_another_browser(self):
        theirs, mine = Client(), Client()
        confirm = self.start(client=theirs)
        self.start(client=mine)
        self.assertEqual(mine.post(f"/review/{confirm.context['review_id']}/authorize/").status_code, 400)

    def test_someone_elses_callback_link_does_nothing(self):
        attacker, victim = Client(), Client()
        confirm = self.start(client=attacker)
        auth = attacker.post(f"/review/{confirm.context['review_id']}/authorize/")
        state = parse_qs(urlsplit(auth["Location"]).query)["state"][0]
        self.start(client=victim)
        calls, mocks, fakes = self.github()
        with mocks as m:
            for name, fn in fakes.items():
                m[name].side_effect = fn
            resp = victim.get("/review/github/callback/", {"code": "attackers-code", "state": state})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(calls, [], "nothing was sent to GitHub")

    def test_pages_that_sign_in_cannot_be_framed_and_load_no_outside_scripts(self):
        confirm = self.start()
        self.assertEqual(confirm["X-Frame-Options"], "DENY")
        self.assertIn("no-store", confirm["Cache-Control"])
        for page in (confirm, self.start([EDIT], url="/review/pr-7/commit/"),
                     self.client.get("/review/github/callback/", {"state": "x"})):
            html = page.content.decode()
            for outside in ("statcounter", "mermaid", "autofocus"):
                self.assertNotIn(outside, html)
            # Every script is the site's own. (The maths renderer, from a CDN, used to load here: it also drew
            # the $...$ in an edit as maths, on a page that says it shows exactly what will be posted.)
            sources = re.findall(r"<script[^>]*\ssrc=[\"']([^\"']+)", html)
            self.assertEqual([src for src in sources if not src.startswith("/static/")], [])
        with mock.patch("pages.views.get_all_chapters", return_value=[]):
            faq = self.client.get("/faq/")
            self.assertContains(faq, "statcounter", msg_prefix="the site's own pages are as before")
            self.assertContains(faq, "katex.min.js", msg_prefix="the site's own pages are as before")

    def test_the_result_has_its_own_address_without_githubs_code(self):
        landed, _ = self.finish(self.start())
        self.assertEqual(landed.status_code, 302)
        self.assertRegex(landed["Location"], r"^/review/done/[\w-]{20,}/$")
        self.assertNotIn("c0de", landed["Location"])
        page = self.client.get(landed["Location"])
        self.assertContains(page, "Posted 1 comment to pull request #7")
        self.assertContains(self.client.get(landed["Location"]), "Posted 1 comment", msg_prefix="a reload shows it again")
        self.assertEqual(Client().get(landed["Location"]).status_code, 404, "only in the browser that posted it")

    def test_the_authorization_is_removed_not_just_the_token(self):
        _, calls = self.finish(self.start())
        deletes = [c for c in calls if c[0] == "DELETE"]
        self.assertEqual([c[1].rsplit("/", 1)[-1] for c in deletes], ["grant"])
        self.assertEqual(deletes[0][2]["json"], {"access_token": "ghu_token"})
        self.assertEqual(deletes[0][2]["auth"], ("Iv1.test", "s3cret"))

    def test_the_token_is_revoked_if_the_authorization_cannot_be(self):
        _, calls = self.finish(self.start(), grant_status=404)
        self.assertEqual([c[1].rsplit("/", 1)[-1] for c in calls if c[0] == "DELETE"], ["grant", "token"])

    def test_nothing_of_the_token_is_kept_or_logged(self):
        with self.assertLogs("pages", level="DEBUG") as logs:
            landed, _ = self.finish(self.start(), grant_status=500)
        stored = repr([cache.get(k) for k in list(getattr(cache, "_cache", {}))])
        for secret in ("ghu_token", "ghr_refresh", "s3cret"):
            self.assertNotIn(secret, stored)
            self.assertNotIn(secret, "\n".join(logs.output))
            self.assertNotIn(secret, self.client.get(landed["Location"]).content.decode())

    def test_https_behind_herokus_router(self):
        """As on Heroku: the app is reached over http, and the router's header says the visitor used https."""
        def sign_in():
            strict = Client(enforce_csrf_checks=True, headers={"X-Forwarded-Proto": "https", "Host": "learn.example"})
            confirm = strict.post("/review/pr-7/start/", {"draft": json.dumps({"items": [COMMENT]})})
            resp = strict.post(f"/review/{confirm.context['review_id']}/authorize/",
                               {"csrfmiddlewaretoken": confirm.context["csrf_token"]}, HTTP_ORIGIN="https://learn.example")
            return confirm, resp

        with self.settings(SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https")):
            confirm, resp = sign_in()
            cookie = confirm.cookies[f"__Host-arena-review-{confirm.context['review_id']}"]
            self.assertTrue(cookie["secure"] and cookie["httponly"])
            self.assertEqual((cookie["samesite"], cookie["path"], cookie["domain"]), ("Lax", "/", ""))
            self.assertEqual(resp.status_code, 302, "the sign-in form passes the same-origin check")
        with self.settings(SECURE_PROXY_SSL_HEADER=None):
            confirm, resp = sign_in()
            self.assertNotIn("__Host-", confirm.cookies.output())
            self.assertEqual(resp.status_code, 403, "without the setting Django takes the visitor's https page for another origin")

    def test_settings_trust_the_routers_header_and_ask_for_https_on_heroku_only(self):
        import importlib
        import warnings

        from config import settings as module

        def load(**env):
            keep = {k: os.environ.get(k) for k in ("DYNO", "DEBUG", "SECRET_KEY")}
            try:
                for k in keep:
                    os.environ.pop(k, None)
                os.environ.update(env)
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    importlib.reload(module)
                    return module.SECURE_PROXY_SSL_HEADER, module.SECURE_SSL_REDIRECT
            finally:
                for k, v in keep.items():
                    os.environ.pop(k, None)
                    if v is not None:
                        os.environ[k] = v
                importlib.reload(module)

        self.assertEqual(load(DYNO="web.1"), (("HTTP_X_FORWARDED_PROTO", "https"), True))
        self.assertEqual(load(), (None, False), "a visitor could forge the header where no router sets it")


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class CommitBranchTests(Flow):
    def commit_to(self, ref):
        review._github_get.return_value = {"head": {"ref": ref, "sha": HEAD_SHA, "repo": {"full_name": "o/r"}}}
        confirm = self.start([EDIT], url="/review/pr-7/commit/")
        return self.finish(confirm, ref=ref)[1]

    def test_a_branch_name_cannot_point_the_commit_at_another_branch(self):
        """git allows # and % in a branch's name; in a URL, "main#x" unquoted is the branch main."""
        for ref, quoted in [("main#x", "main%23x"), ("a%2Fb", "a%252Fb"), ("fix/rays", "fix/rays"), ("x?ref=main", "x%3Fref%3Dmain")]:
            calls = self.commit_to(ref)
            touched = [c[1] for c in calls if "/git/ref" in c[1]]
            self.assertEqual(len(touched), 2, ref)
            for url in touched:
                self.assertTrue(url.endswith("/heads/" + quoted), (ref, url))


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class LimitTests(Flow):
    def test_budget(self):
        budget = review._Budget(3, 60)
        for _ in range(3):
            self.assertGreater(budget.left("a"), 0)
            budget.spend("a")
        self.assertLessEqual(budget.left("a"), 0)
        self.assertEqual(budget.left("b"), 3, "each address has its own")
        with mock.patch.object(review.time, "monotonic", return_value=review.time.monotonic() + 61):
            self.assertEqual(budget.left("a"), 3, "and gets it back after the period")

    def test_one_address_cannot_flood_the_reviews_waiting_to_be_posted(self):
        first = self.start()
        for _ in range(int(review._STARTS.limit) - 1):
            self.assertEqual(self.start().status_code, 200)
        self.assertEqual(self.start().status_code, 429)
        self.assertEqual(self.start(url="/review/pr-7/commit/").status_code, 429)
        self.assertEqual(self.client.post("/review/pr-7/start/", {"draft": "{"}, REMOTE_ADDR="10.9.9.9").status_code, 400,
                         "another address is not held up")
        self.assertIsNotNone(cache.get(review._pending_key(first.context["review_id"])), "the first review is still there")

    def test_the_address_is_the_one_herokus_router_adds(self):
        request = mock.Mock(META={"HTTP_X_FORWARDED_FOR": "1.1.1.1, 2.2.2.2,203.0.113.7", "REMOTE_ADDR": "10.0.0.1"})
        self.assertEqual(review._client(request), "203.0.113.7", "what a client sends in the header comes before it")
        self.assertEqual(review._client(mock.Mock(META={"REMOTE_ADDR": "10.0.0.1"})), "10.0.0.1")

    def test_rendering_is_rationed_by_the_time_it_takes(self):
        slow = mock.Mock(_render_markdown=lambda text: review._RENDERING.spend("127.0.0.1", 6) or "<p>x</p>")
        with mock.patch.object(review, "_site", return_value=slow):
            post = lambda: self.client.post("/pr-preview/pr-7/api/review/render/", {"text": "x"}, content_type="application/json")
            self.assertEqual([post().status_code, post().status_code, post().status_code], [200, 200, 429])


class ConverterApiTests(Flow):
    """The page is handed the content repo's converter (main's), to run in the reader's browser: an edit to a code
    cell shown as the website will show it (convert-worker.js). Nothing of it runs on the site."""

    URL = "/pr-preview/pr-7/api/review/converter/"
    MODULES = ["__init__.py", "cell.py", "master_file.py"]

    def ask(self, preview=None, listing=None, local=(), gone=()):
        preview = preview or {"pr": 7, "masters": [MASTER], "config": False}
        listed = listing if listing is not None else [{"type": "file", "name": n} for n in self.MODULES]
        fetched = []

        def content(path, *a):
            fetched.append(path)
            if path in gone:
                raise Http404(path)
            return f"# {path}"

        with mock.patch.object(review.previews, "get_preview", return_value=preview), \
             mock.patch.object(review, "_github_get", return_value=listed) as github, \
             mock.patch("pages.views.LOCAL_ARENA_PATHS", list(local)), \
             mock.patch("pages.views._fetch_content", side_effect=content), \
             mock.patch.object(review.previews, "fetch_text", side_effect=lambda pr, path: f"# the preview's {path}"):
            resp = self.client.get(self.URL)
        self.github, self.fetched = github, fetched
        return resp

    def test_the_converter_and_what_it_reads(self):
        resp = self.ask()
        self.assertEqual(resp.status_code, 200)
        files = resp.json()["files"]
        self.assertEqual(sorted(files), sorted(
            [f"infrastructure/core/conversion/{n}" for n in self.MODULES]
            + ["infrastructure/core/main.py", "infrastructure/core/templates/streamlit_template.py",
               "infrastructure/core/system_requirements.yaml", "infrastructure/core/config.yaml"]))
        self.assertEqual(files["infrastructure/core/conversion/cell.py"], "# infrastructure/core/conversion/cell.py")
        self.assertIn("max-age=300", resp["Cache-Control"])
        self.assertIn("/contents/infrastructure/core/conversion?ref=main", self.github.call_args[0][0])

    def test_the_old_streamlit_template_may_be_gone(self):
        """The converter only needs it as long as it writes the old Streamlit pages. Any other missing file is an error."""
        template = "infrastructure/core/templates/streamlit_template.py"
        self.assertIn(template, self.ask().json()["files"])
        resp = self.ask(gone=[template])
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn(template, resp.json()["files"])
        self.assertIn("infrastructure/core/main.py", resp.json()["files"])
        self.assertEqual(self.ask(gone=["infrastructure/core/main.py"]).status_code, 404)

    def test_only_python_modules_of_that_folder(self):
        listing = [{"type": "file", "name": "cell.py"}, {"type": "dir", "name": "sub.py"}, {"type": "file", "name": "notes.md"},
                   {"type": "file", "name": "../../../secrets.py"}, {"type": "file", "name": "a b.py"}, "junk", {"type": "file"}]
        files = self.ask(listing=listing).json()["files"]
        self.assertEqual([f for f in files if "/conversion/" in f], ["infrastructure/core/conversion/cell.py"])
        self.assertTrue(all(path.startswith("infrastructure/core/") and ".." not in path for path in self.fetched))

    def test_a_previews_own_list_of_days_is_the_one_used(self):
        files = self.ask(preview={"pr": 7, "masters": [MASTER], "config": True}).json()["files"]
        self.assertEqual(files["infrastructure/core/config.yaml"], "# the preview's infrastructure/core/config.yaml")
        self.assertEqual(self.ask().json()["files"]["infrastructure/core/config.yaml"], "# infrastructure/core/config.yaml")

    def test_a_local_checkout_is_read_instead_of_github(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "infrastructure" / "core" / "conversion"
            folder.mkdir(parents=True)
            (folder / "cell.py").write_text("x")
            (folder / "notes.txt").write_text("x")
            files = self.ask(local=[Path(tmp)]).json()["files"]
        self.assertEqual([f for f in files if "/conversion/" in f], ["infrastructure/core/conversion/cell.py"])
        self.github.assert_not_called()

    def test_github_not_answering_is_json(self):
        with mock.patch.object(review.previews, "get_preview", return_value={"pr": 7, "masters": [MASTER]}), \
             mock.patch("pages.views.LOCAL_ARENA_PATHS", []), \
             mock.patch.object(review, "_github_get", side_effect=review.requests.ConnectionError("down")):
            resp = self.client.get(self.URL)
        self.assertEqual((resp.status_code, resp["Content-Type"]), (502, "application/json"))
        self.assertNotIn("max-age", resp.get("Cache-Control", ""), "or browsers keep the failure too")
        self.assertEqual(self.client.post(self.URL).status_code, 405)

    def test_the_page_is_told_where_the_converter_and_its_worker_are(self):
        from django.contrib.staticfiles import finders

        self.assertTrue(finders.find("previews/js/convert-worker.js"), "the worker is one of the site's static files")
        request = RequestFactory().get("/")
        with mock.patch.object(review, "static", return_value="/static/previews/js/convert-worker.js"):
            config = review.page_config({"pr": 7, "masters": [MASTER], "pr_url": "x"}, request)
        self.assertEqual(config["converterUrl"], self.URL)
        self.assertEqual(config["converterWorker"], "/static/previews/js/convert-worker.js")
        with mock.patch.object(review, "static", side_effect=ValueError("Missing staticfiles manifest entry")):
            off = review.page_config({"pr": 7, "masters": [MASTER], "pr_url": "x"}, request)
        self.assertEqual(off["converterWorker"], "", "without the file the view is off, and the page still loads")
