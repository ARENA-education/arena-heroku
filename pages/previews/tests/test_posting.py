"""Posting a review when GitHub doesn't answer as it acts (review._post_review): a server error for a review it
posted, no answer at all, and the same review submitted twice."""

import json
import os
import re
import time as real_time
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import requests
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from pages.previews import review

from .test_review import HEAD_SHA, MASTER, PLAIN_STATIC, context

PR = "https://api.github.com/repos/ARENA-education/ARENA_materials/pulls/7"
SERVER_ERROR = {"message": "Server Error"}  # what GitHub says of a request it worked on for more than ten seconds


def line(n: int, body: str = "", first: int | None = None) -> dict:
    comment = {"path": MASTER, "line": n, "side": "RIGHT", "body": body or f"```suggestion\nline {n}\n```"}
    if first is not None:
        comment.update(start_line=first, start_side="RIGHT")
    return {"mode": "line", "comment": comment}


def whole_file(body: str) -> dict:
    return {"mode": "file", "comment": {"path": MASTER, "subject_type": "file", "body": body}}


def pending(*comments, summary="", head=HEAD_SHA) -> dict:
    return {"pr": 7, "head_sha": head, "summary": summary, "comments": list(comments)}


class Clock:
    """review.py's `time`, with a clock that only moves when the code sleeps (or a request is said to take time)."""

    def __init__(self):
        self.now, self.slept = 1_800_000_000.0, []

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def __getattr__(self, name):
        return getattr(real_time, name)


class GitHub:
    """One pull request on GitHub: it keeps what is posted to it, and answers each review as `answers` says, in turn
    ("ok" when they run out):
      ok          posts it, 200
      error       posts it, and answers 502 "Server Error"
      later       answers 502, and the review is there from the second look at the PR's comments after that
      lost        answers 502 and posts nothing
      half        answers 502, having posted the first of its comments only
      timeout     posts it, and no answer comes (requests.Timeout)
      unfinished  writes it without publishing it (a pending review), and answers 502
      refused     422, nothing posted
    """

    def __init__(self, clock: Clock, *answers: str):
        self.clock, self.answers = clock, list(answers)
        self.comments, self.reviews, self.waiting, self.posts, self.looks = [], {}, [], [], 0
        self.unreadable = False

    def answer(self, status=200, body=None):
        resp = mock.Mock(ok=status < 400, status_code=status)
        resp.json.return_value = body if body is not None else {}
        resp.raise_for_status = mock.Mock(side_effect=None if status < 400 else requests.HTTPError(str(status)))
        return resp

    def keep(self, sent: dict, comments: list, state="COMMENTED") -> int:
        review_id = 9000 + len(self.reviews)
        self.reviews[review_id] = {"id": review_id, "state": state, "body": sent.get("body", ""), "commit_id": sent["commit_id"],
                                   "html_url": f"https://github.com/ARENA-education/ARENA_materials/pull/7#pullrequestreview-{review_id}"}
        for c in comments:
            whole = c.get("subject_type") == "file"
            self.comments.append({
                "id": 100 + len(self.comments), "path": c["path"], "body": c["body"], "pull_request_review_id": review_id,
                "original_commit_id": sent["commit_id"], "commit_id": sent["commit_id"],
                "subject_type": "file" if whole else "line",
                "line": 1 if whole else c["line"], "original_line": 1 if whole else c["line"],
                "start_line": c.get("start_line"), "original_start_line": c.get("start_line"),
                "html_url": f"https://github.com/ARENA-education/ARENA_materials/pull/7#discussion_r{100 + len(self.comments)}",
                "created_at": real_time.strftime("%Y-%m-%dT%H:%M:%SZ", real_time.gmtime(self.clock.now)),
            })
        return review_id

    def post(self, url, json=None, timeout=None, **kwargs):
        self.posts.append((url, json))
        how = self.answers.pop(0) if self.answers else "ok"
        comments = json.get("comments", [json]) if url.endswith("/reviews") else [json]
        if how == "refused":
            return self.answer(422, {"message": "Validation Failed", "errors": ["line must be part of the diff"]})
        if how == "lost":
            self.clock.now += 10
            return self.answer(502, SERVER_ERROR)
        if how == "half":
            comments = comments[:1]
        if how == "later":
            self.waiting.append((self.looks + 2, json, comments))
            self.clock.now += 10
            return self.answer(502, SERVER_ERROR)
        review_id = self.keep(json, comments, "PENDING" if how == "unfinished" else "COMMENTED")
        if how == "ok":
            self.clock.now += 2
            return self.answer(200, self.reviews[review_id] if url.endswith("/reviews") else self.comments[-1])
        self.clock.now += 10 if how != "timeout" else timeout
        if how == "timeout":
            raise requests.Timeout("read timed out")
        return self.answer(502, SERVER_ERROR)

    def get(self, url, params=None, **kwargs):
        if (m := re.search(r"/reviews/(\d+)$", url)):
            return self.answer(200, self.reviews[int(m.group(1))])
        if url == f"{PR}/reviews":
            return self.answer(200, list(self.reviews.values()))
        assert url == f"{PR}/comments", url
        if self.unreadable:
            raise requests.ConnectionError("down")
        self.looks += 1
        for due, sent, comments in [w for w in self.waiting if w[0] <= self.looks]:
            self.keep(sent, comments)
            self.waiting.remove((due, sent, comments))
        since = params["since"]
        rows = [c for c in reversed(self.comments) if c["created_at"] >= since]
        page = params.get("page", 1)
        return self.answer(200, rows[(page - 1) * 100 : page * 100])


class Posting(SimpleTestCase):
    def setUp(self):
        self.clock = Clock()
        patcher = mock.patch.object(review, "time", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def github(self, *answers) -> GitHub:
        github = GitHub(self.clock, *answers)
        patcher = mock.patch.multiple(review.requests, post=github.post, get=github.get)
        patcher.start()
        self.addCleanup(patcher.stop)
        return github

    def send(self, what: dict) -> dict:
        with self.assertLogs(review.logger, "WARNING") if self.logs else mock.MagicMock():
            return review._post_review("ghu_token", what)

    logs = False


class ServerErrorTests(Posting):
    """GitHub ends a request it has worked on for ten seconds with 502 "Server Error", and posts the review anyway."""

    logs = True

    def test_a_server_error_for_a_review_that_was_posted_is_a_posted_review(self):
        github = self.github("error")
        result = self.send(pending(line(6), line(9, first=7), summary="Thanks"))
        self.assertEqual((result["posted"], result["errors"], result["unsure"], result["unfinished"]), (2, [], False, False))
        self.assertEqual(result["url"], "https://github.com/ARENA-education/ARENA_materials/pull/7#pullrequestreview-9000")
        self.assertEqual(len(github.posts), 1, "and it isn't sent again")
        self.assertEqual(self.clock.slept, [], "it is there at the first look: no waiting")

    def test_no_answer_at_all_is_looked_into_the_same_way(self):
        github = self.github("timeout")
        result = self.send(pending(line(6), line(9)))
        self.assertEqual((result["posted"], result["errors"], result["unsure"]), (2, [], False))
        self.assertEqual(len(github.posts), 1)

    def test_a_review_that_appears_a_little_after_the_error(self):
        github = self.github("later")
        result = self.send(pending(line(6), line(9)))
        self.assertEqual((result["posted"], result["errors"], result["unsure"]), (2, [], False))
        self.assertEqual(self.clock.slept, [review.CHECKED_EVERY], "one look that finds nothing, a wait, and it is there")
        self.assertEqual(len(github.posts), 1)

    def test_an_error_and_nothing_on_the_pull_request_is_not_called_either_way(self):
        github = self.github("lost")
        started = self.clock.now
        result = self.send(pending(line(6), line(9)))
        self.assertEqual((result["posted"], result["unsure"], result["unfinished"]), (0, True, False))
        self.assertEqual(len(result["errors"]), 1)
        self.assertRegex(result["errors"][0], r"GitHub gave a server error \(502\) while posting the review: \d+ seconds on, "
                                              r"0 of its 2 comments are on the pull request\.")
        self.assertLessEqual(self.clock.now - started, review.POSTING_FOR + 1, "inside the time a request has on Heroku")
        self.assertLess(review.POSTING_FOR + 2 * 3, 30, "with the sign-in before and the token's return after")
        self.assertGreaterEqual(len(self.clock.slept), 2, "it looks more than once before it gives up")
        self.assertEqual(len(github.posts), 1, "never sent a second time by the site itself")

    def test_part_of_it_there(self):
        github = self.github("half")
        result = self.send(pending(line(6), line(9)))
        self.assertEqual((result["posted"], result["unsure"], len(github.posts)), (1, True, 1))
        self.assertIn("1 of its 2 comments are on the pull request", result["errors"][0])
        again = review._post_review("ghu_token", pending(line(6), line(9)))  # the way out the page gives
        self.assertEqual((again["posted"], again["already"], again["errors"]), (1, 1, []))
        self.assertEqual([c["line"] for c in github.posts[-1][1]["comments"]], [9], "only the one that is missing")

    def test_written_and_not_published(self):
        self.github("unfinished")
        result = self.send(pending(line(6), line(9)))
        self.assertEqual((result["posted"], result["unfinished"], result["unsure"]), (0, True, False))
        self.assertIn("left it unfinished", result["errors"][0])

    def test_when_the_pull_request_cant_be_read_after_the_error(self):
        github = self.github("error")
        github.unreadable = True
        result = self.send(pending(line(6)))
        self.assertEqual((result["posted"], result["unsure"]), (0, True))
        self.assertIn("couldn't be seen whether it was posted", result["errors"][0])
        self.assertEqual(self.clock.slept, [], "no waiting for what can't be read")

    def test_a_review_that_is_only_a_summary(self):
        self.github("error")
        result = self.send(pending(summary="Looks good"))
        self.assertEqual((result["posted"], result["unsure"]), (0, True))

    def test_a_comment_on_a_whole_file(self):
        github = self.github("error")
        result = self.send(pending(whole_file("Split this file")))
        self.assertEqual((result["posted"], result["errors"], result["unsure"]), (1, [], False))
        self.assertTrue(github.posts[0][0].endswith("/comments"))

    def test_a_refusal_is_still_a_refusal(self):
        self.logs = False
        github = self.github("refused")
        result = review._post_review("ghu_token", pending(line(6)))
        self.assertEqual((result["posted"], result["unsure"], len(github.posts)), (0, False, 1))
        self.assertIn("refused by GitHub (422)", result["errors"][0])
        self.assertEqual(github.looks, 1, "what a refusal means is known: only the look before posting")


class TwiceTests(Posting):
    """The same review submitted again posts nothing that is there already."""

    def test_submitted_again_nothing_is_posted(self):
        github = self.github()
        review_ = pending(line(6), line(9, first=7), whole_file("Split this file"), summary="Thanks")
        first = self.send(review_)
        self.assertEqual((first["posted"], first["already"], len(github.posts)), (3, 0, 2))
        again = self.send(review_)
        self.assertEqual((again["posted"], again["already"], again["errors"], again["unsure"]), (0, 3, [], False))
        self.assertEqual(len(github.posts), 2, "no request that writes")
        self.assertEqual(len(github.comments), 3)
        self.assertEqual(again["url"], "https://github.com/ARENA-education/ARENA_materials/pull/7#pullrequestreview-9000")

    def test_the_overall_comment_once_and_a_new_one_too(self):
        github = self.github()
        github.keep({"body": "Fine", "commit_id": HEAD_SHA}, [])  # (somebody else's, in the same words)
        for summary in ("Fine", "Fine", "On second thoughts"):
            self.send(pending(whole_file("Split this file"), summary=summary))
        self.assertEqual([r["body"] for r in github.reviews.values() if r["body"] != "Split this file"], ["Fine", "Fine", "On second thoughts"])
        self.assertEqual(len(github.comments), 1)

    def test_only_what_changed_is_posted(self):
        github = self.github()
        self.send(pending(line(6), line(9), line(12)))
        result = self.send(pending(line(6), line(9, body="reworded"), line(12)))
        self.assertEqual((result["posted"], result["already"]), (1, 2))
        self.assertEqual([c["body"] for c in github.posts[-1][1]["comments"]], ["reworded"])
        self.assertEqual(result["url"], "https://github.com/ARENA-education/ARENA_materials/pull/7#pullrequestreview-9001")

    def test_the_same_text_elsewhere_is_another_comment(self):
        github = self.github()
        self.send(pending(line(9, body="typo", first=7)))
        for other in (pending(line(9, body="typo")),  # one line, not three
                      pending(line(10, body="typo", first=7)),
                      pending(line(9, body="typo", first=7), head="b" * 40),  # the same lines of a later commit
                      pending(whole_file("typo"))):
            self.assertEqual(self.send(other)["posted"], 1, other)
        self.assertEqual(len(github.comments), 5)
        same = pending({"mode": "line", "comment": {**line(9, body="typo\r\n", first=7)["comment"]}})
        self.assertEqual(self.send(same)["already"], 1, "(GitHub's line ends and outer space aren't a difference)")

    def test_what_is_there_already_is_known_after_a_push(self):
        github = self.github()
        self.send(pending(line(6, "why?"), whole_file("**Line 90**\n\nb")))
        github.comments[0].update(commit_id="b" * 40, line=9)  # (GitHub moves a line comment along; not one on the whole file)
        result = self.send(pending(line(9, "why?"), whole_file("**Line 90**\n\nb"), head="b" * 40))
        self.assertEqual((result["posted"], result["already"]), (0, 2))
        self.assertEqual(self.send(pending(line(6, "why?"), head="b" * 40))["posted"], 1, "the line it was on is another now")

    def test_a_comment_from_long_ago_isnt_this_review(self):
        github = self.github()
        self.send(pending(line(6)))
        self.clock.now += review.LOOKED_BACK + 60
        self.assertEqual(self.send(pending(line(6)))["posted"], 1)

    def test_after_an_error_that_was_a_success_a_second_submit_adds_nothing(self):
        """(what happened on a real pull request: 34 suggestions, a 502 each time, posted three times)"""
        github = self.github("error", "error")
        review_ = pending(*[line(n) for n in range(1, 35)])
        with self.assertLogs(review.logger, "WARNING"):
            first = review._post_review("ghu_token", review_)
        again = review._post_review("ghu_token", review_)
        self.assertEqual((first["posted"], again["posted"], again["already"], len(github.comments)), (34, 0, 34, 34))

    def test_what_is_on_the_pull_request(self):
        """After a commit the preview drops these from its draft, so one that isn't there must not be among them."""
        a, b, f = line(6), line(9), whole_file("Split this file")
        for answers, there in ((("ok", "ok"), [a, b, "summary", f]), (("ok", "refused"), [a, b, "summary"]), (("refused", "ok"), [f]),
                               (("error", "refused"), [a, b, "summary"]), (("half", "refused"), [a]), (("lost", "error"), [f])):
            self.github(*answers)
            self.logs = bool(set(answers) - {"ok", "refused"})
            result = self.send(pending(a, b, f, summary="Thanks"))
            self.assertEqual(result["there"], [w if w == "summary" else w["comment"] for w in there], answers)
        self.github()
        self.logs = False
        for _ in range(2):  # and what was there already
            self.assertEqual(len(self.send(pending(a, b, f, summary="Thanks"))["there"]), 4)

    def test_if_the_pull_request_cant_be_read_first_it_is_posted_as_asked(self):
        github = self.github()
        github.unreadable = True
        with self.assertLogs(review.logger, "WARNING"):
            result = review._post_review("ghu_token", pending(line(6)))
        self.assertEqual((result["posted"], result["already"], len(github.posts)), (1, 0, 1))

    def test_a_pull_request_with_hundreds_of_comments(self):
        github = self.github()
        github.keep({"commit_id": HEAD_SHA}, [line(n)["comment"] for n in range(1, 251)])
        result = self.send(pending(line(250), line(3), line(999)))
        self.assertEqual((result["posted"], result["already"]), (1, 2), "the first look reads page after page")
        self.assertEqual(github.looks, 3)


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}, STORAGES=PLAIN_STATIC)
class ResultPageTests(Posting):
    """What the reviewer is told, through the sign-in and back."""

    ENV = {"GITHUB_APP_CLIENT_ID": "Iv1.test", "GITHUB_APP_CLIENT_SECRET": "s3cret", "MAIN_SITE_URL": "", "PREVIEW_SITE_URL": ""}

    def setUp(self):
        super().setUp()
        cache.clear()
        review._STARTS._spent.clear()
        for patcher in (mock.patch.dict(os.environ, self.ENV),
                        mock.patch.object(review, "_context_for", side_effect=lambda pr: context())):
            patcher.start()
            self.addCleanup(patcher.stop)

    def submit(self, github: GitHub, summary="", edits=1, start=5, end=9):
        draft = {"summary": summary, "items": edits * [{"kind": "suggestion", "path": MASTER, "start": start, "end": end,
                                                        "replacement": "# Rays\n\nLight travels in straight lines."}]}
        resp = self.client.post("/review/pr-7/start/", {"draft": json.dumps(draft), "back": "/pr-preview/pr-7/x/"})
        resp = self.client.post(f"/review/{resp.context['review_id']}/authorize/")
        state = parse_qs(urlsplit(resp["Location"]).query)["state"][0]

        def post(url, **kwargs):
            if url.endswith("/login/oauth/access_token"):
                return github.answer(200, {"access_token": "ghu_token"})
            return github.post(url, **kwargs)

        with mock.patch.multiple(review.requests, post=post, get=github.get, delete=mock.Mock(return_value=mock.Mock(status_code=204))):
            return self.client.get("/review/github/callback/", {"code": "c0de", "state": state}, follow=True)

    def test_an_error_for_a_posted_review_reads_as_posted(self):
        github = GitHub(self.clock, "error")
        with self.assertLogs(review.logger, "WARNING"):
            page = self.submit(github)
        self.assertContains(page, "Posted 1 comment to pull request #7")
        self.assertContains(page, "#pullrequestreview-9000")
        self.assertNotContains(page, "Nothing was posted")
        self.assertNotContains(page, "What you were submitting")

    def test_submitted_twice_the_second_says_it_is_there_already(self):
        github = GitHub(self.clock)
        self.submit(github)
        page = self.submit(github)
        self.assertContains(page, "Already posted")
        self.assertContains(page, "This comment is already on pull request #7")
        self.assertContains(page, "nothing was posted a second time")
        self.assertContains(page, "#pullrequestreview-9000")
        self.assertEqual(len(github.comments), 1)

    def test_submitted_again_with_an_overall_comment(self):
        github = GitHub(self.clock)
        self.submit(github)
        page = self.submit(github, summary="One more thing")
        self.assertContains(page, "Posted your overall comment to pull request #7")
        self.assertContains(page, "were there already")
        self.assertEqual(([r["body"] for r in github.reviews.values()], len(github.comments)), (["", "One more thing"], 1))

    def test_only_an_overall_comment(self):
        page = self.client.post("/review/pr-7/start/", {"draft": json.dumps({"summary": "Looks good", "items": []})})
        self.assertContains(page, "Post your overall comment to")
        page = self.submit(GitHub(self.clock), summary="Looks good", edits=0)
        self.assertContains(page, "Posted your overall comment to pull request #7")

    def test_the_overall_comment_got_through_and_nothing_else(self):
        """(An edit outside the pull request's diff is a comment on the whole file, posted by itself after the review.)"""
        page = self.submit(GitHub(self.clock, "ok", "refused"), summary="Looks good", start=14, end=16)
        self.assertContains(page, "Posted your overall comment and 0 of 1 comment to pull request #7")
        self.assertNotContains(page, "Nothing was posted")

    def test_not_confirmed_says_to_look_first_and_that_submitting_again_is_safe(self):
        github = GitHub(self.clock, "lost")
        with self.assertLogs(review.logger, "WARNING"):
            page = self.submit(github)
        self.assertContains(page, "Check the pull request")
        self.assertContains(page, "GitHub didn't confirm your review of pull request #7")
        self.assertContains(page, "0 of its 1 comment is on the pull request")
        self.assertContains(page, "never posted a second time")
        self.assertContains(page, 'href="https://github.com/ARENA-education/ARENA_materials/pull/7/files">Open the pull request')
        self.assertContains(page, "What you were submitting")
        for wrong in ("The usual cause", "Nothing was posted", "Partly posted", "Try again", "try again"):
            self.assertNotContains(page, wrong)
