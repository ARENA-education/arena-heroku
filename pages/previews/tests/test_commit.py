"""Committing a review's edits to the pull request's branch: what the submit page offers (review._plan_commit), what is
sent to GitHub (review._commit), and what is said when it goes wrong."""

import html
import json
import os
import re
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

import requests
from django.core.cache import cache
from django.test import Client, SimpleTestCase, override_settings

from pages.previews import review

from .test_hardening import ENV, LOCMEM
from .test_posting import SERVER_ERROR, Clock
from .test_review import HEAD, HEAD_SHA, MASTER, PATCH, PLAIN_STATIC, context

BACK = "https://previews.example/pr-preview/pr-7/x/"
ON = {**ENV, "REVIEW_COMMITS": "1", "MAIN_SITE_URL": "http://testserver", "PREVIEW_SITE_URL": "https://previews.example"}
EDIT = {"id": "e1", "kind": "suggestion", "path": MASTER, "start": 5, "end": 9,
        "replacement": "# Rays\n\nLight travels in straight lines."}
COMMENT = {"id": "c1", "kind": "comment", "path": MASTER, "start": 5, "end": 9, "body": "Which rays?"}
OLD, NEW = "\n".join(HEAD), "\n".join(HEAD).replace("**straight**", "straight")


class GitHub:
    """The repo and its pull request 7, in memory, for all that the site asks of GitHub. What a test can set:
      pull, push   GitHub's answer about the pull request, and whether the person may push (None: it doesn't say)
      before       {method and start of a path: what to do when such a request comes in, once}
      last_step    how the branch is moved, in turn: "ok", or it is moved with the answer lost ("error": a 502, "silent":
                   none, "late": a 502, and moved only later, "under": a 502, and somebody pushes on top of it at once),
                   or it isn't ("lost": a 502), or a refusal's status
      refuses      {method and start of a path: the status it is refused with}
      pace         the seconds an answer takes (never quite as long as the site waits for it)
      hangs        the number of the first request that gets no answer, as all after it
    """

    API = "https://api.github.com/repos/ARENA-education/ARENA_materials"

    def __init__(self, clock, ref="fix-rays"):
        self.clock = clock
        self.commits = {HEAD_SHA: {"parent": None, "text": OLD}, "f" * 40: {"parent": None, "text": "main's"}}
        self.branches, self.trees = {ref: HEAD_SHA, "main": "f" * 40}, {}
        repo = {"full_name": "ARENA-education/ARENA_materials", "default_branch": "main"}
        self.pull = {"state": "open", "user": {"login": "ada"}, "head": {"ref": ref, "repo": dict(repo)}, "base": {"repo": repo}}
        self.push, self.before, self.last_step, self.refuses = True, {}, [], {}
        self.pace, self.hangs, self.late = 0.2, None, None
        self.asked, self.sent, self.comments, self.reviews = [], [], [], []

    def commit(self, text, parent, **more) -> str:
        sha = f"{len(self.commits):07x}" + "0" * 33
        self.commits[sha] = {"parent": parent, "text": text, **more}
        return sha

    def pushed(self, text=None, ref="fix-rays"):
        """Somebody else pushes to the branch."""
        at = self.branches[ref]
        self.branches[ref] = self.commit(self.commits[at]["text"] if text is None else text, at)

    def history(self, sha) -> list:
        return [] if sha is None else [sha] + self.history(self.commits[sha]["parent"])

    def answer(self, status=200, body=None, text=""):
        resp = requests.Response()
        resp.status_code = status
        resp._content = text.encode() if body is None else json.dumps(body).encode()
        return resp

    def request(self, method, url, timeout, headers=None, json=None, **kwargs):
        path = url.removeprefix(self.API).split("?")[0]
        self.asked.append((f"{method} {path}", (headers or {}).get("Authorization"), url))
        if self.hangs and len(self.asked) >= self.hangs:
            self.clock.now += timeout
            raise requests.Timeout("read timed out")
        self.clock.now += min(self.pace, timeout - 0.01)
        for what in [w for w in self.before if f"{method} {path}".startswith(w)]:
            self.before.pop(what)()
        if method != "GET" and path != url:
            self.sent.append((f"{method} {path}", json))
        for what, status in self.refuses.items():
            if f"{method} {path}".startswith(what):
                return self.answer(status, {"message": "Not for you"})
        return self.act(method, unquote(path), url, json)

    def act(self, method, path, url, sent):
        kind, _, rest = path.lstrip("/").partition("/")
        if path.endswith("/login/oauth/access_token"):
            return self.answer(body={"access_token": "ghu_token"})
        if method == "DELETE":
            return self.answer(204)
        if path == "":
            return self.answer(body={"permissions": {"push": self.push}} if self.push is not None else {})
        if path == "/pulls/7":
            head = {**self.pull["head"], "sha": self.branches[self.pull["head"]["ref"]]}
            return self.answer(body={**self.pull, "head": head})
        if kind == "pulls":
            return self.review(method, path, sent)
        if kind == "contents":
            at = self.commits[parse_qs(urlsplit(url).query)["ref"][0]]
            return self.answer(text=at.get("files", {}).get(rest, at["text"]))
        if kind == "compare":
            ours, at = rest.split("...")
            return self.answer(body={"status": "identical" if ours == at else "ahead" if ours in self.history(at) else "diverged"})
        if path == "/git/trees":
            self.trees[tree := f"tree{len(self.trees)}"] = sent
            return self.answer(201, {"sha": tree})
        if path == "/git/commits":
            files = {f["path"]: f["content"] for f in self.trees[sent["tree"]]["tree"]}
            return self.answer(201, {"sha": self.commit(files[MASTER], sent["parents"][0], files=files, message=sent["message"])})
        if path.startswith("/git/commits/"):
            return self.answer(body={"tree": {"sha": f"tree of {rest[8:]}"}})
        ref = rest.split("/heads/")[1] if method == "PATCH" else rest.removeprefix("ref/heads/")
        if method == "GET":
            if self.late and self.late["looks"] == 0:
                self.branches[ref] = self.late["sha"]
            if self.late:
                self.late["looks"] -= 1
            return self.answer(body={"object": {"sha": self.branches[ref]}})
        how = self.last_step.pop(0) if self.last_step else "ok"
        if isinstance(how, int):
            return self.answer(how, {"message": "Not for you"})
        if self.branches[ref] not in self.history(sent["sha"]) and not sent["force"]:
            return self.answer(422, {"message": "Update is not a fast forward"})
        if how == "late":
            self.late = {"sha": sent["sha"], "looks": 1}
        elif how != "lost":
            self.branches[ref] = sent["sha"]
        if how == "under":
            self.pushed(ref=ref)
        if how == "silent":
            raise requests.Timeout("read timed out")
        return self.answer(200, {}) if how == "ok" else self.answer(502, SERVER_ERROR)

    def review(self, method, path, sent):
        if method == "GET":
            return self.answer(body=self.comments if path.endswith("/comments") else [])
        self.reviews.append(sent)
        return self.answer(200, {"html_url": "https://github.com/ARENA-education/ARENA_materials/pull/7#pullrequestreview-1"})


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class Committing(SimpleTestCase):
    """A review on its way through the site, from the submit page on, with commits switched on."""

    def setUp(self):
        cache.clear()
        for budget in (review._STARTS, review._RENDERING):
            budget._spent.clear()
        self.clock = Clock()
        self.use(GitHub(self.clock))
        for patcher in (mock.patch.dict(os.environ, ON), mock.patch.object(review, "time", self.clock),
                        mock.patch.object(review, "_context_for", side_effect=lambda pr: context()),
                        mock.patch.multiple(review.requests, **{
                            name: mock.Mock(side_effect=lambda url, name=name, **kw: self.github.request(name.upper(), url, **kw))
                            for name in ("get", "post", "patch", "delete")})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def use(self, github: GitHub) -> GitHub:
        review._api_cache.clear()  # (each has its own commits, by the same names)
        self.github = github
        return github

    def start(self, *items, client=None, form=(), **draft):
        draft = json.dumps({"items": list(items), **draft})
        return (client or self.client).post("/review/pr-7/start/", {"draft": draft, "back": BACK, **dict(form)})

    def choose(self, page, client=None, **form):
        """Send the submit page's form, sign in, and see the page that says how it went."""
        client = client or self.client
        auth = client.post(f"/review/{page.context['review_id']}/authorize/", form)
        if auth.status_code != 302:
            return auth
        state = parse_qs(urlsplit(auth["Location"]).query)["state"][0]
        self.began, self.github.asked = self.clock.now, []
        landed = client.get("/review/github/callback/", {"code": "c0de", "state": state})
        self.took = self.clock.now - self.began
        self.ended = [what for what, _, _ in self.github.asked]
        return client.get(landed["Location"]) if landed.status_code == 302 else landed

    def commit(self, *items, message=None, **draft):
        page = self.start(*(items or [EDIT]), **draft)
        return self.choose(page, how="commit", message=message or page.context["commit"].get("message", ""))

    def branch(self, ref="fix-rays") -> str:
        return self.github.commits[self.github.branches[ref]]["text"]

    def assertSays(self, page, *texts):
        said = html.unescape(page.content.decode())
        for text in texts:
            self.assertIn(text, said)

    def assertNothingDone(self, page, *said):
        """Nothing is on the pull request, and the person hears so, with a way to post suggestions instead."""
        instead = "Post it as a suggestion instead<" if page.context["n_edits"] == 1 else "Post them as suggestions instead<"
        self.assertSays(page, *said, "Nothing was committed or posted", instead,
                        f'href="{BACK}"')  # (without #rv-…: the draft keeps everything)
        self.assertEqual(self.github.reviews, [])
        self.assertTrue(self.ended[-1].endswith("/grant"), "the token is given back all the same")


class ChoiceTests(Committing):
    """The submit page, before anybody has signed in."""

    def test_suggestions_unless_the_person_chooses_a_commit(self):
        page = self.start(EDIT)
        self.assertSays(page, 'name="how" value="suggest" form="review-form" checked>', "Post it as a suggestion",
                        'name="how" value="commit" form="review-form">', "Commit it directly",
                        "This goes straight onto the branch <code>fix-rays</code> of ada's pull request. Nobody reviews it first.",
                        'name="message"', "Sign in with GitHub and commit<")
        self.assertNotContains(page, "Comments are posted either way")
        page = self.start(EDIT, COMMENT)
        self.assertSays(page, "Comments are posted either way", "Sign in with GitHub, commit and post<")
        self.choose(page, how="suggest", message="Not used")
        self.assertEqual(self.branch(), OLD)
        self.assertEqual(len(self.github.reviews[0]["comments"]), 2, "the edit as a suggestion, as without the choice")

    def test_no_choice_where_there_is_none(self):
        self.assertNotContains(self.start(COMMENT, summary="Thanks"), 'name="how"')
        for off in ({"REVIEW_COMMITS": ""}, {"REVIEW_COMMITS": "0"}, {"PREVIEW_SITE_URL": ""}, {"MAIN_SITE_URL": ""},
                    {"PREVIEW_SITE_URL": "http://testserver:8001"}):
            with mock.patch.dict(os.environ, off):
                page = self.start(EDIT)
                self.assertNotContains(page, 'name="how"', msg_prefix=str(off))
                self.assertNotContains(page, "if-commit", msg_prefix=str(off))
                self.assertEqual(self.choose(page, how="commit").status_code, 400, "nor for one who asks for it anyway")
        self.assertEqual((self.branch(), self.github.sent), (OLD, []))
        with mock.patch.dict(os.environ, {"PREVIEW_SITE_URL": "", "MAIN_SITE_URL": ""}), override_settings(DEBUG=True, ON_HEROKU=False):
            self.assertContains(self.start(EDIT), 'name="how"', msg_prefix="on a developer's own machine")
            with override_settings(ON_HEROKU=True):
                self.assertNotContains(self.start(EDIT), 'name="how"', msg_prefix="where DEBUG can be on as well")

    def test_what_belongs_to_each_choice(self):
        page = self.start(EDIT, COMMENT).content.decode()
        self.assertEqual(re.findall(r'<section class="review-card(.*?)">', page)[-2:], [" if-suggest", ""], "the edit, the comment")
        self.assertRegex(page, r'<form [^>]*action="/review/[^"]+/authorize/"[^>]* id="review-form"')
        for tag in re.findall(r'<(?:input|textarea)[^>]* name="(?:how|message)"[^>]*>', page):
            self.assertIn('form="review-form"', tag)

    def test_no_address_puts_the_keyboard_on_a_button(self):
        """One that ends in #its-id would, and what the person types next then chooses the commit and sends the form."""
        page = self.start(EDIT, COMMENT).content.decode().split('<div class="review-page">')[1].split("</main>")[0]
        for tag in re.findall(r"<(?:input|button|a) [^>]*>", page):
            self.assertNotIn(" id=", tag)

    def test_github_shows_a_page_of_its_own_before_every_commit(self):
        """Also if it still has an authorization that couldn't be taken back."""
        page = self.start(EDIT)
        for how, prompt in (("commit", ["select_account"]), ("suggest", None)):
            auth = self.client.post(f"/review/{page.context['review_id']}/authorize/", {"how": how})
            self.assertEqual(parse_qs(urlsplit(auth["Location"]).query).get("prompt"), prompt)

    def test_the_last_choice_counts(self):
        page = self.start(EDIT)
        self.client.post(f"/review/{page.context['review_id']}/authorize/", {"how": "commit"})  # ...and Back, from GitHub's page
        self.choose(page, how="suggest")
        self.assertEqual((self.branch(), len(self.github.reviews)), (OLD, 1))

    def test_why_a_commit_is_not_possible(self):
        def pull(**change):
            self.github.pull = {**self.github.pull, **change}

        def two_dots():
            self.github.branches["x/../main"] = HEAD_SHA
            pull(head={**head, "ref": "x/../main"})

        head = self.github.pull["head"]
        for change, why in [
            (lambda: pull(head={**head, "repo": {"full_name": "ada/ARENA_materials"}}), "This pull request comes from a fork"),
            (lambda: pull(head={**head, "repo": None}), "This pull request comes from a fork"),  # (one that was deleted)
            (lambda: pull(state="closed"), "This pull request has been merged or closed"),
            (lambda: pull(head={**head, "ref": "main"}), "This pull request's branch is main"),
            (two_dots, "This pull request's branch is x/../main"),  # (in an address, that is main)
            (lambda: self.github.pushed(OLD.replace("travels", "goes")), "master_0_1.py line 6: the text you edited isn't in"),
            (lambda: self.github.refuses.update({"GET /pulls/7": 502}), "The pull request's branch couldn't be read"),
        ]:
            self.use(GitHub(self.clock))
            change()
            before = dict(self.github.branches)
            page = self.start(EDIT)
            self.assertSays(page, 'value="commit" form="review-form" disabled>', f"Not possible: {why}")
            self.assertNotContains(page, "if-commit", msg_prefix="and nothing else on the page speaks of one")
            self.assertEqual(self.choose(page, how="commit").status_code, 400, why)
            self.assertEqual((self.github.branches, self.github.sent), (before, []))
            self.github.refuses = {}
            self.choose(page)
            self.assertEqual(len(self.github.reviews), 1, "as suggestions it can still go")

    def test_the_change_is_shown_against_the_branch_as_it_is_now(self):
        self.github.pushed("# a new first line\n" + OLD.replace("def ray(x):", "def beam(x):"))
        diff = self.start(EDIT).context["commit"]["files"][0]["diff"]
        self.assertEqual([row for row in diff if row[0] in "+-"],
                         [("-", "Light travels in **straight** lines."), ("+", "Light travels in straight lines.")])
        self.assertEqual(diff[0], ("@", "@@ -5,5 +5,5 @@"), "a line further down than on the commit the preview shows")
        self.choose(self.start(EDIT), how="commit")
        self.assertIn("def beam(x):", self.branch(), "and the other change is still there")

    def test_what_is_hidden_and_what_looks_like_maths_is_shown_as_it_is(self):
        page = self.start({**EDIT, "replacement": "# Rays\n\nLight \u2066travels $c \\cdot t$.", "body": "ok\u200b"})
        files = re.search(r'<div class="if-commit">(.*?)<label', page.content.decode(), re.S)[1]
        self.assertIn("Light ⟦U+2066 LEFT-TO-RIGHT ISOLATE⟧travels $c \\cdot t$.", files)
        self.assertNotIn("review-diff-prose", files, "maths.js draws only in those: this shows whole files' changes, code too")
        self.assertIn("ok⟦U+200B ZERO WIDTH SPACE⟧", page.context["commit"]["message"])
        self.assertContains(page, "invisible characters")

    def test_the_reasons_typed_with_the_edits_are_in_the_message(self):
        """They aren't posted anywhere else."""
        code = {"id": "e2", "kind": "suggestion", "path": MASTER, "start": 15, "end": 16, "replacement": "def ray(x):\n    return -x"}
        page = self.start({**EDIT, "body": "Bold isn't needed"}, code)
        self.assertEqual(page.context["commit"]["message"], "Edit master_0_1.py from the website preview\n\n"
                                                            "master_0_1.py line 6: Bold isn't needed")
        self.choose(page, how="commit", message="Rays\r\n\r\nNo bold\r\n")
        self.assertEqual(self.github.sent[1][1]["message"], "Rays\n\nNo bold", "as the person left it")
        self.assertIn("return -x", self.branch(), "both edits, in one commit")

    def test_the_message_box_shows_all_that_is_committed(self):
        """Nothing else on the page shows these reasons, and a script in a preview can change them."""
        page = self.start({**EDIT, "body": "\n".join("abcdefgh")})
        ours = "Edit master_0_1.py from the website preview"
        self.assertContains(page, f'rows="{2 + 8}" class="review-textarea" placeholder="{ours}">{ours}\n\nmaster_0_1.py line 6: a\nb\n')
        self.choose(page, how="commit", message=" \r\n")
        self.assertEqual(self.github.sent[1][1]["message"], ours, "emptied: what the box then shows, without the reasons")

    def test_only_the_main_sites_own_form_chooses(self):
        """The preview is a page of the pull request's author: whatever it sends, a review of suggestions comes of it."""
        page = self.start(EDIT, form={"how": "commit", "message": "Theirs"}, how="commit", committing=True,
                          commit={"branch": "main", "edits": [EDIT]}, message="Theirs")
        self.choose(page)
        self.assertEqual((self.branch(), len(self.github.reviews)), (OLD, 1))
        strict = Client(enforce_csrf_checks=True)
        page = self.start(EDIT, client=strict)
        self.assertEqual(self.choose(page, client=strict, how="commit").status_code, 403, "without the form's own token")

    def test_the_form_only_brings_the_message(self):
        page = self.start(EDIT)
        self.choose(page, how="commit", message="", branch="main", path="README.md", edits="[]", draft="{}")
        self.assertEqual((self.branch(), self.branch("main")), (NEW, "main's"))
        self.assertEqual(self.github.sent[1][1]["message"], "Edit master_0_1.py from the website preview", "an empty one: ours")
        self.assertEqual(self.start({**EDIT, "path": ".github/workflows/x.py"}).status_code, 400, "and only a master file")


class CommitTests(Committing):
    def test_one_commit_on_the_branch_by_the_person(self):
        page = self.commit(message="Fix rays")
        self.assertEqual(self.branch(), NEW)
        self.assertEqual(self.ended, [
            "POST https://github.com/login/oauth/access_token", "GET ", "GET /pulls/7", "GET /git/ref/heads/fix-rays",
            f"GET /contents/{MASTER}", f"GET /git/commits/{HEAD_SHA}", "POST /git/trees", "POST /git/commits",
            "PATCH /git/refs/heads/fix-rays", "DELETE https://api.github.com/applications/Iv1.test/grant"])
        self.assertEqual({who for _, who, _ in self.github.asked[1:-1]}, {"Bearer ghu_token"}, "all of it as the person")
        (_, tree), (_, commit), (_, moved) = self.github.sent
        self.assertEqual(tree, {"base_tree": f"tree of {HEAD_SHA}", "tree": [
            {"path": MASTER, "mode": "100644", "type": "blob", "content": NEW}]})
        self.assertEqual((commit["message"], commit["parents"]), ("Fix rays", [HEAD_SHA]))
        self.assertIs(moved["force"], False)
        self.assertContains(page, "Committed 1 edit to pull request #7")
        self.assertContains(page, f'href="{BACK}#rv-committed=e1-{moved["sha"][:7]}"')
        self.assertContains(page, f'href="https://github.com/ARENA-education/ARENA_materials/pull/7/commits/{moved["sha"]}"')
        self.assertNotContains(page, "comment", msg_prefix="there were none")

    def test_then_the_comments_as_one_review(self):
        page = self.commit(EDIT, COMMENT, summary="Thanks")
        self.assertEqual(self.branch(), NEW)
        (posted,) = self.github.reviews
        self.assertEqual((posted["body"], [c["body"] for c in posted["comments"]]), ("Thanks", ["Which rays?"]), "the edit isn't one")
        self.assertContains(page, "Committed and posted")
        self.assertContains(page, "Your comments are on the pull request too.")
        self.assertRegex(page.content.decode(), r'href="[^"]+#rv-committed=e1\.c1\.summary-[0-9a-f]{7}"')

    def test_two_files_in_one_commit(self):
        """(of the same name, in different chapters)"""
        other = MASTER.replace("chapter0_fundamentals", "chapter1_transformer_interp")

        def with_both(pr):
            ctx = context()
            ctx.masters.append(other)
            ctx._files[other], ctx._maps[other] = {"filename": other, "patch": PATCH}, ctx._maps[MASTER]
            return ctx

        code = {**EDIT, "id": "e2", "path": other, "start": 15, "end": 16, "replacement": "def ray(x):\n    return -x"}
        with mock.patch.object(review, "_context_for", side_effect=with_both):
            page = self.start(EDIT, code)
            self.assertEqual([[line for sign, line in f["diff"] if sign == "+"] for f in page.context["commit"]["files"]],
                             [["Light travels in straight lines."], ["    return -x"]])
            self.assertEqual(re.findall(r'review-card-where">([^<]*)</span>', page.content.decode()), [MASTER, other])
            self.assertSays(self.choose(page, how="commit"), "Committed 2 edits")
            self.assertEqual(self.github.commits[self.github.branches["fix-rays"]]["files"],
                             {MASTER: NEW, other: OLD.replace("return x", "return -x")})
            for theirs in (OLD.replace("travels", "goes"), OLD.replace("return x", "return x + 0")):
                self.use(GitHub(self.clock)).pushed(theirs)
                self.assertSays(self.start(EDIT, code), "Not possible: master_0_1.py line")
                self.use(GitHub(self.clock)).before["GET /git/ref"] = lambda: self.github.pushed(theirs)
                self.assertNothingDone(self.commit(EDIT, code), "doesn't fit any more")  # (neither edit, whichever it is)

    def test_the_token_is_kept_nowhere(self):
        self.github.refuses["DELETE"] = 500  # (so that something is logged, too)
        with mock.patch.object(review.cache, "set", wraps=cache.set) as kept, self.assertLogs(review.logger, "WARNING") as logs:
            page = self.commit(EDIT, COMMENT)
        self.assertGreaterEqual(len(kept.call_args_list), 3)
        for where in (kept.call_args_list, logs.output, page.content.decode(), self.client.cookies):
            self.assertNotIn("ghu_token", str(where))

    def test_refused_and_nothing_is_posted(self):
        def set_pull(**change):
            return lambda: self.github.pull.update(change)

        head = self.github.pull["head"]
        for change, *said in [
            (lambda: setattr(self.github, "push", False), "You don't have permission to push to this pull request's branch."),
            (set_pull(state="closed"), "has been merged or closed"),
            (set_pull(head={**head, "ref": "main"}), "nothing is committed straight to that"),
            (set_pull(head={**head, "ref": "other"}), "has another branch now"),
            (lambda: self.github.pushed(OLD.replace("travels", "goes")), "The branch has changed since you opened the page",
             "line 6: the text you edited isn't in"),
            (lambda: self.github.refuses.update({"POST /git/trees": 403}), "GitHub didn't take the commit (403): Not for you"),
            (lambda: self.github.last_step.append(403), "GitHub didn't take the commit (403): Not for you"),  # (a protected branch)
            (lambda: self.github.last_step.append(422), "GitHub didn't take the commit (422): Not for you"),
        ]:
            self.use(GitHub(self.clock)).branches["other"] = HEAD_SHA
            page = self.start(EDIT, COMMENT, summary="Thanks")
            change()
            before = dict(self.github.branches)
            result = self.choose(page, how="commit")
            self.assertNothingDone(result, *said)
            self.assertEqual(self.github.branches, before, said)
            # "Post it as a suggestion instead" is the submit page again, with the same draft
            form = re.findall(r'<input type="hidden" name="(draft|back)" value="([^"]*)"', result.content.decode())
            again = self.client.post("/review/pr-7/start/", {name: html.unescape(value) for name, value in form})
            self.assertEqual([c["path"] for c in again.context["planned"]], [MASTER, MASTER])

    def test_only_a_clear_no_is_one(self):
        """GitHub leaves the permissions out of some answers. If the person may not push, it refuses the commit itself."""
        self.github.push = None
        self.commit()
        self.assertEqual(self.branch(), NEW)

    def test_no_answer_before_the_last_step(self):
        page = self.start(EDIT, COMMENT)
        self.github.hangs = 7  # (the files)
        with self.assertLogs(review.logger, "WARNING"):
            result = self.choose(page, how="commit")
        self.assertTrue(self.ended[6].startswith("POST /git/trees"))
        self.assertSays(result, "Nothing was committed or posted", "GitHub didn't answer. Try again in a minute.")

    def test_someone_pushes_in_between(self):
        self.github.before["PATCH"] = lambda: self.github.pushed("# theirs\n" + OLD)
        self.assertSays(self.commit(), "Committed 1 edit")
        self.assertEqual(self.branch(), "# theirs\n" + NEW, "on top of theirs, which is still there")

        self.use(GitHub(self.clock)).before["PATCH"] = lambda: self.github.pushed(OLD.replace("travels", "goes"))
        self.assertNothingDone(self.commit(), "The branch has changed since you opened the page, and this doesn't fit any more:")

        def twice():
            self.github.pushed()
            self.github.before["PATCH"] = self.github.pushed

        self.use(GitHub(self.clock)).before["PATCH"] = twice
        self.assertNothingDone(self.commit(EDIT, COMMENT), "Others are pushing to this branch right now")

    def test_an_answer_that_is_lost_is_not_a_commit_that_is(self):
        """GitHub ends what takes it over ten seconds with a 502, and may have done it."""
        for how in ("error", "silent", "late", "under"):
            self.use(GitHub(self.clock)).last_step = [how]
            with self.assertLogs(review.logger, "WARNING") if how == "silent" else mock.MagicMock():
                page = self.commit(EDIT, COMMENT)
            self.assertSays(page, "Committed and posted")
            self.assertEqual((self.branch(), len(self.github.reviews)), (NEW, 1), how)
            self.assertEqual(sum(what.startswith("POST /git/commits") for what in self.ended), 1, "once")

    def test_somebody_elses_push_is_not_this_commit(self):
        """The last step isn't done, its answer says nothing, and then the branch isn't where it was."""
        self.github.last_step = ["lost"]
        self.github.before["PATCH"] = lambda: self.github.before.update(
            {"GET /git/ref": lambda: self.github.pushed("# theirs\n" + OLD)})  # (just before the site looks at the branch)
        self.assertSays(self.commit(), "Committed 1 edit")
        self.assertEqual(self.branch(), "# theirs\n" + NEW, "it was tried again, on top of theirs")

    def test_when_github_doesnt_say(self):
        for how, unreadable, said in (
                ("lost", False, "GitHub gave a server error (502) to the last step of the commit, and after that the commit "
                                "wasn't on the branch yet."),
                ("error", True, "the branch couldn't be read.")):
            self.use(GitHub(self.clock)).last_step = [how]
            if unreadable:
                self.github.before["PATCH"] = lambda: self.github.refuses.update({"GET /git/ref": 502})
            with self.assertLogs(review.logger, "WARNING"):
                page = self.commit(EDIT, COMMENT, summary="Thanks")
            self.assertSays(page, "GitHub didn't confirm your commit to pull request #7", said, "Look at the pull request first",
                            "If the commit is there, wait until the preview has rebuilt from it", "If it isn't there in a minute",
                            f'href="{BACK}"')  # (the draft keeps everything)
            for wrong in (" instead<", "Nothing was committed"):
                self.assertNotContains(page, wrong)
            self.assertEqual(self.github.reviews, [])

    def test_the_same_edits_are_never_committed_twice(self):
        """After a commit that GitHub didn't confirm, the draft still has them."""
        def edit(start, end, text):
            return {**EDIT, "id": f"e{start}", "start": start, "end": end, "replacement": text}

        for edits in ([EDIT],
                      [edit(5, 9, "# Rays\n\nLight travels in **straight** lines.\n\nAlways.")],
                      [edit(15, 16, "# a ray\ndef ray(x):\n    return x")],
                      [edit(15, 16, "def ray(x):\n    return x\n\nray(1)")],
                      [edit(8, 8, "")],
                      [edit(6, 6, HEAD[5]), edit(8, 8, HEAD[3])]):  # (one put in the other's place)
            self.use(GitHub(self.clock))
            self.choose(self.start(*edits), how="commit")
            done = self.branch()
            self.assertNotEqual(done, OLD)
            again = self.start(*edits)
            self.assertIn("the pull request's file has this edit already", again.context["commit"]["why_not"])
            self.assertEqual(self.choose(again, how="commit").status_code, 400)
            self.assertEqual(self.branch(), done)

    def test_comments_that_are_not_posted_are_named_and_stay_in_the_draft(self):
        self.github.refuses["POST /pulls/7/reviews"] = 422
        page = self.commit(EDIT, COMMENT, summary="Thanks")
        self.assertEqual(self.branch(), NEW)
        self.assertSays(page, "Committed 1 edit to pull request #7", "Not posted (2 of 2):", "still in your draft",
                        "The comment on master_0_1.py near line 5 (“Which rays?”)", "Your overall comment", "(422): Not for you")
        self.assertRegex(page.content.decode(), r'href="[^"]+#rv-committed=e1-[0-9a-f]{7}"')

    def test_an_overall_comment_that_github_didnt_confirm(self):
        """It can't be looked for among the comments on lines: submitted again, it would be there twice."""
        self.github.refuses["POST /pulls/7/reviews"] = 502
        page = self.commit(summary="Thanks")
        self.assertSays(page, "Committed, not everything confirmed", "GitHub didn't confirm:", "Your overall comment",
                        "look at the pull request first, and delete from your draft what is there")
        self.assertNotContains(page, "twice")

    def test_a_comment_that_was_refused_stays_in_the_draft_and_only_that(self):
        def refused():
            self.github.refuses["POST /pulls/7/comments"] = 422

        self.github.before["POST /pulls/7/comments"] = lambda: self.github.before.update({"POST /pulls/7/comments": refused})
        files = [{**COMMENT, "id": f"f{n}", "start": 15, "end": 16, "body": f"On the file, {n}"} for n in (1, 2)]
        page = self.commit(EDIT, COMMENT, *files, summary="Thanks")
        self.assertEqual(page.context["not_posted"], ["the comment on master_0_1.py near line 15 (“On the file, 2”)"])
        self.assertNotContains(page, "on the pull request too")
        self.assertRegex(page.content.decode(), r'href="[^"]+#rv-committed=e1\.c1\.f1\.summary-[0-9a-f]{7}"')

    def test_a_slow_commit_leaves_no_time_for_the_comments(self):
        self.github.pace, self.github.last_step = 1.6, ["late"]
        page = self.commit(EDIT, COMMENT)
        self.assertEqual((self.branch(), self.github.reviews), (NEW, []))
        self.assertSays(page, "Committed 1 edit", "Not posted:", "there was no time left to post anything.", "still in your draft")

    def test_a_branch_name_cannot_point_the_commit_at_another_branch(self):
        """git allows # and % in a branch's name; in a URL, "main#x" unquoted is the branch main."""
        for ref, quoted in [("main#x", "main%23x"), ("a%2Fb", "a%252Fb"), ("fix/rays", "fix/rays"), ("x?ref=main", "x%3Fref%3Dmain")]:
            self.use(GitHub(self.clock, ref=ref))
            self.commit()
            self.assertEqual((self.branch(ref), self.branch("main")), (NEW, "main's"))
            named = [url for _, _, url in self.github.asked if "/heads/" in url]
            self.assertEqual({url.split("/heads/")[1] for url in named}, {quoted})

    def test_it_ends_within_the_time_heroku_gives(self):
        """Thirty seconds from the sign-in's end to the outcome page, however slow GitHub is and wherever it stops answering."""
        whole_file = [{**COMMENT, "id": f"f{n}", "start": 15, "end": 16, "body": f"{n}"} for n in range(15)]
        with self.assertLogs(review.logger, "WARNING"):
            for how, pace, hangs, last_step in [
                *((how, 1, hangs, "ok") for how in ("commit", "suggest") for hangs in range(1, 26)),
                *(("commit", 1, hangs, "pushed") for hangs in range(10, 20)),  # (somebody pushes in between: all of it again)
                *(("commit", 99, None, last_step) for last_step in ("ok", "error", "lost", "late", "silent")),
            ]:
                self.use(GitHub(self.clock)).last_step = [last_step]
                if last_step == "pushed":
                    self.github.last_step, self.github.before = [], {"PATCH": self.github.pushed}
                page = self.start(EDIT, COMMENT, *whole_file, summary="Thanks")
                self.github.pace, self.github.hangs = pace, hangs
                self.choose(page, how=how)
                self.assertLess(self.took, 28.5, (how, pace, hangs, last_step))  # (the rest is for what isn't counted here)
