"""Whether a preview is of the pull request's latest commit (status.py), for the banner."""

import datetime
import os
from unittest import mock

import requests
from django.http import Http404
from django.test import SimpleTestCase, override_settings

from pages import github_cache, views
from pages.previews import preview as previews
from pages.previews import review, status

from .test_review import PLAIN_STATIC

SHOWN, NEWER = "a" * 40, "b" * 40
NOW = datetime.datetime(2026, 12, 23, 12, 0, 0, tzinfo=datetime.timezone.utc)
PREVIEW = {"pr": 7, "head_sha": SHOWN}


def at(seconds_ago: int) -> str:
    return (NOW - datetime.timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(workflow: str, state: str, conclusion=None, started=600, ended=500) -> dict:
    return {"path": f".github/workflows/{workflow}", "status": state, "conclusion": conclusion, "created_at": at(started),
            "updated_at": at(ended), "html_url": "https://github.com/x/y/actions/runs/1"}


class PublishedTests(SimpleTestCase):
    """Previews are read at the commit that their branch is at (previews._published)."""

    def setUp(self):
        github_cache.invalidate_cache()
        self.addCleanup(github_cache.invalidate_cache)
        for patcher in (mock.patch.object(previews, "_branch", (0.0, "", None)), mock.patch.dict(os.environ, {"GH_TOKEN": "t"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_previews_are_read_at_the_commit_their_branch_is_at(self):
        tree = {"tree": [{"path": "pr-7"}, {"path": "README.md"}]}
        answers = [{"object": {"sha": SHOWN}}, tree, {"object": {"sha": SHOWN}}, {"object": {"sha": NEWER}}, tree,
                   requests.ConnectTimeout("ten seconds")]
        with mock.patch.object(previews.time, "time", return_value=1000.0) as clock, \
             mock.patch.object(review, "_github_get", side_effect=answers) as github, self.assertLogs(previews.logger, "WARNING"):
            for asked, ref, kept in ((2, SHOWN, 0), (3, SHOWN, 1), (5, NEWER, 0), (6, "refs/heads/pr-preview", 0)):
                for _ in range(3):
                    url = previews.raw_url(7, "preview.json")
                    self.assertTrue(url.endswith(f"/{ref}/pr-7/preview.json"), url)
                self.assertEqual((github.call_count, len(github_cache._cache)), (asked, kept), "asked once; the build before is forgotten")
                github_cache._cache[url] = github_cache.CacheEntry("{}", "", 1000.0)
                clock.return_value += 20

    def test_a_preview_that_the_branch_does_not_have_is_not_asked_for(self):
        answers = [{"object": {"sha": SHOWN}}, {"tree": [{"path": "pr-7"}]}]
        with mock.patch.object(review, "_github_get", side_effect=answers), \
             mock.patch.object(views, "_fetch_text", return_value="{}") as fetched:
            self.assertEqual(previews.get_preview(7)["pr"], 7)
            for pr in (8, 9, 77):
                with self.assertRaises(Http404):
                    previews.get_preview(pr)
        self.assertEqual(fetched.call_count, 1)


class StatusTests(SimpleTestCase):
    def said(self, head=NEWER, runs=(), mergeable="clean"):
        asked = []

        def github(path, **kwargs):
            asked.append(path)
            if "/pulls/7" in path:
                return {"head": {"sha": head}, "mergeable_state": mergeable}
            if f"head_sha={head}" in path:
                return {"workflow_runs": list(runs)}
            raise AssertionError(path)

        with mock.patch.object(review, "_github_get", side_effect=github):
            said = status.status(PREVIEW, NOW)
        self.asked = asked
        return said

    def test_the_preview_is_of_the_latest_commit(self):
        said = self.said(head=SHOWN)
        self.assertEqual((said["state"], said["shown"], said["head"]), ("current", SHOWN, SHOWN))
        self.assertEqual(len(self.asked), 1, "nothing more is asked of GitHub")

    def test_the_check_for_a_newer_commit_is_running(self):
        for state in ("queued", "in_progress"):
            said = self.said(runs=[run("pr-preview.yml", "completed", "success", 60, 40), run("check-master.yml", state, None, 58, 10)])
            self.assertEqual((said["state"], said["head"], said["since"]), ("building", NEWER, at(60)), state)

    def test_the_check_has_passed_and_the_preview_is_being_published(self):
        said = self.said(runs=[run("check-master.yml", "completed", "success", 200, 60)])
        self.assertEqual(said["state"], "building")

    def test_the_check_passed_long_ago_and_no_preview_came(self):
        said = self.said(runs=[run("check-master.yml", "completed", "success", 4000, 3900)])
        self.assertEqual(said["state"], "behind")

    def test_the_check_failed(self):
        for conclusion in ("failure", "cancelled", "timed_out"):
            said = self.said(runs=[run("check-master.yml", "completed", conclusion)])
            self.assertEqual((said["state"], said["url"]), ("failed", "https://github.com/x/y/actions/runs/1"), conclusion)

    def test_the_latest_of_several_checks_counts(self):
        said = self.said(runs=[run("check-master.yml", "completed", "failure", 900, 800), run("check-master.yml", "in_progress", None, 30, 5)])
        self.assertEqual(said["state"], "building", "a check run again after one that failed")

    def test_no_check_ran_for_the_newer_commit(self):
        # just pushed: the check hasn't started
        self.assertEqual(self.said(runs=[run("pr-preview.yml", "completed", "success", 20, 5)])["state"], "building")
        # pushed a while ago, and it changes nothing a page is built from
        self.assertEqual(self.said(runs=[run("pr-preview.yml", "completed", "success", 900, 880)])["state"], "behind")
        self.assertEqual(self.said(runs=[])["state"], "behind")

    def test_the_pull_request_conflicts_with_main(self):
        self.assertEqual(self.said(runs=[], mergeable="dirty")["state"], "conflict")

    def test_an_audit_is_not_rebuilt_by_a_push(self):
        with mock.patch.object(status.audit, "audit_for", return_value=object()):
            said = self.said(runs=[run("check-master.yml", "queued")])
        self.assertEqual((said["state"], said["audit"], said["head"]), ("behind", True, NEWER))
        self.assertEqual(len(self.asked), 1, "what the checks say doesn't matter")

    def test_github_not_answering(self):
        with mock.patch.object(review, "_github_get", side_effect=requests.ConnectionError("down")), self.assertLogs(status.logger, "WARNING"):
            said = status.status(PREVIEW, NOW)
        self.assertEqual((said["state"], said["shown"], said["head"]), ("unknown", SHOWN, None))

    def test_answers_are_kept_longer_without_a_token(self):
        with mock.patch.dict(status.os.environ, {"GH_TOKEN": "t"}):
            with_token = status._keep()
        with mock.patch.dict(status.os.environ, {"GH_TOKEN": ""}):
            self.assertGreater(status._keep(), with_token)
            self.assertLessEqual(2 * 3600 / status._keep(), 60, "two questions a time, within GitHub's 60 an hour")


@override_settings(STORAGES=PLAIN_STATIC)
class StatusApiTests(SimpleTestCase):
    def test_the_api(self):
        with mock.patch.object(previews, "get_preview", return_value={**PREVIEW}), \
             mock.patch.object(review, "_github_get", return_value={"head": {"sha": SHOWN}}):
            resp = self.client.get("/pr-preview/pr-7/api/status/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["state"], "current")
        self.assertIn("no-cache", resp["Cache-Control"])

    def test_no_preview_is_json_too(self):
        with mock.patch.object(previews, "get_preview", side_effect=Http404("gone")):
            resp = self.client.get("/pr-preview/pr-7/api/status/")
        self.assertEqual((resp.status_code, resp["Content-Type"], resp.json()["state"]), (404, "application/json", "removed"))
        self.assertEqual(self.client.post("/pr-preview/pr-7/api/status/").status_code, 405)

    def test_a_preview_is_gone_only_when_github_says_so(self):
        for failed, state in ((requests.HTTPError(response=mock.Mock(status_code=404)), "removed"),
                              (requests.HTTPError(response=mock.Mock(status_code=503)), "unknown"), (requests.ConnectionError("down"), "unknown")):
            with mock.patch.object(views, "fetch_github_text", side_effect=failed):
                resp = self.client.get("/pr-preview/pr-7/api/status/")
            self.assertEqual((resp.status_code, resp.json()["state"]), (404, state), failed)

    def test_a_previews_pages_are_not_kept_by_the_browser(self):
        # (the site's own pages are, for five minutes: a preview is rebuilt on every push)
        with mock.patch.object(views, "get_all_chapters", return_value=[]), \
             mock.patch.object(previews, "get_preview", return_value={"pr": 7, "title": "T", "head_sha": SHOWN, "pages": [], "notebooks": [],
                                                                      "source_maps": [], "masters": [], "config": False,
                                                                      "base_path": "/pr-preview/pr-7", "pr_url": "https://github.com/x/y/pull/7"}):
            index = self.client.get("/pr-preview/pr-7/")
        self.assertEqual(index.status_code, 200)
        self.assertEqual(index["Cache-Control"], "no-cache")
        self.assertContains(index, 'data-status-url="/pr-preview/pr-7/api/status/"')
        self.assertContains(index, 'id="preview-banner-fold"')


RUNNING, LATEST = "c" * 40, "d" * 40


class SiteStatusTests(SimpleTestCase):
    """Which commit of the site is running, and whether it is its main's latest: for the same banner."""

    def setUp(self):
        status._site_answers.clear()
        status._site_unknown.update(at=0.0, why="")
        status._first_seen.clear()

    def said(self, running=RUNNING, main=LATEST, merged=120, compared="ahead", ahead=2):
        asked = []

        def github(path, **kwargs):
            asked.append(path)
            if path.endswith("/commits/main"):
                return {"sha": main, "commit": {"committer": {"date": at(merged)}}}
            if "/compare/" in path:
                if compared is None:
                    response = mock.Mock(status_code=404)
                    raise requests.HTTPError(response=response)
                return {"status": compared, "ahead_by": ahead}
            raise AssertionError(path)

        build = {"commit": running} if running else None
        with mock.patch.object(status, "get_build_info", return_value=build), mock.patch.object(review, "_github_get", side_effect=github):
            said = status.site_status(NOW)
        self.asked = asked
        return said

    def test_running_mains_latest(self):
        said = self.said(running=LATEST)
        self.assertEqual((said["state"], said["commit"], said["main"]), ("current", LATEST, LATEST))
        self.assertEqual(len(self.asked), 1)
        self.assertIn("/repos/ARENA-education/arena-heroku/commits/main", self.asked[0], "this site's own repository")

    def test_a_merge_a_few_minutes_ago_is_being_deployed(self):
        said = self.said(merged=120)
        self.assertEqual((said["state"], said["commit"], said["main"], said["behind"], said["since"]), ("deploying", RUNNING, LATEST, 2, at(120)))
        self.assertIn(f"/compare/{RUNNING}...{LATEST}", self.asked[1])

    def test_a_merge_long_ago_that_isnt_running(self):
        said = self.said(merged=3600, ahead=3)
        self.assertEqual((said["state"], said["behind"]), ("behind", 3))

    def test_running_something_that_isnt_mains(self):
        self.assertEqual(self.said(compared="diverged")["state"], "other")
        self.assertEqual(self.said(compared="behind")["state"], "other", "ahead of main: a branch")
        self.assertEqual(self.said(compared=None)["state"], "other", "a commit GitHub doesn't have")

    def test_it_asks_about_itself_seldom_and_hardly_at_all_without_a_token(self):
        kept = []
        with mock.patch.object(status, "get_build_info", return_value={"commit": RUNNING}), \
             mock.patch.object(review, "_github_get", side_effect=lambda path, keep=0, **kw: kept.append(keep) or (
                 {"sha": LATEST, "commit": {"committer": {"date": at(3600)}}} if path.endswith("/main") else {"status": "ahead", "ahead_by": 1})):
            with mock.patch.dict("os.environ", {"GH_TOKEN": "t"}):
                status.site_status(NOW)
            with mock.patch.dict("os.environ", {"GH_TOKEN": ""}):
                status.site_status(NOW)
        self.assertEqual(kept, [60, 60, 900, 900])
        self.assertLessEqual(2 * 3600 / 900, 8, "without a token: at most 8 of GitHub's 60 questions an hour")

    def refusing(self, code=403):
        """GitHub refusing the site's token for this repository (a token made for the content repo alone)."""
        return requests.HTTPError(response=mock.Mock(status_code=code))

    def test_a_token_refused_for_the_sites_own_repository_is_left_out(self):
        public = mock.Mock(status_code=200)
        public.json.return_value = {"sha": RUNNING, "commit": {"committer": {"date": at(60)}}}
        for code in (403, 401, 404):
            status._site_answers.clear()
            with mock.patch.object(status, "get_build_info", return_value={"commit": RUNNING}), \
                 mock.patch.dict("os.environ", {"GH_TOKEN": "for-the-content-repo"}), \
                 mock.patch.object(review, "_github_get", side_effect=self.refusing(code)), \
                 mock.patch.object(status.requests, "get", return_value=public) as get:
                said = status.site_status(NOW)
                again = status.site_status(NOW)
            self.assertEqual((said["state"], again["state"], said["main"]), ("current", "current", RUNNING), code)
            self.assertEqual(get.call_count, 1, "and that answer is kept too")
            sent = get.call_args
            self.assertTrue(sent.args[0].endswith("/repos/ARENA-education/arena-heroku/commits/main"))
            self.assertNotIn("Authorization", sent.kwargs["headers"])

    def nothing(self, code=403):
        """GitHub saying nothing useful to a question without a token either, by its API or to git."""
        return mock.patch.object(status.requests, "get", side_effect=self.refusing(code))

    def test_when_github_wont_say_the_commit_is_still_given_with_why(self):
        with mock.patch.object(status, "get_build_info", return_value={"commit": RUNNING}), \
             mock.patch.dict("os.environ", {"GH_TOKEN": "for-the-content-repo"}), \
             mock.patch.object(review, "_github_get", side_effect=self.refusing(403)) as with_token, \
             self.nothing(429) as without, self.assertLogs(status.logger, "WARNING"):
            said = status.site_status(NOW)
            for _ in range(20):  # twenty tabs asking
                again = status.site_status(NOW)
        why = "GitHub's API answered 403 with the site's token and 429 without one"
        self.assertEqual((said["state"], said["commit"], said["main"], said["why"]), ("unknown", RUNNING, None, why))
        self.assertEqual((again["state"], again["why"]), ("unknown", why))
        self.assertEqual((with_token.call_count, without.call_count), (1, 2), "the API and git, once each: not again for a while")

    def test_without_a_token_there_is_nothing_to_leave_out(self):
        with mock.patch.object(status, "get_build_info", return_value={"commit": RUNNING}), \
             mock.patch.dict("os.environ", {"GH_TOKEN": ""}), \
             mock.patch.object(review, "_github_get", side_effect=self.refusing(403)), \
             self.nothing() as get, self.assertLogs(status.logger, "WARNING"):
            said = status.site_status(NOW)
        self.assertEqual((said["state"], said["why"]), ("unknown", "GitHub's API answered 403"))
        self.assertEqual([call.args[0] for call in get.call_args_list], ["https://github.com/ARENA-education/arena-heroku.git/info/refs"],
                         "the API isn't asked a second time; git is")

    def test_after_a_while_it_asks_again(self):
        with mock.patch.object(status, "get_build_info", return_value={"commit": LATEST}), \
             mock.patch.object(review, "_github_get", side_effect=requests.ConnectionError("down")), \
             mock.patch.object(status.requests, "get", side_effect=requests.ConnectionError("down")), self.assertLogs(status.logger, "WARNING"):
            said = status.site_status(NOW)
        self.assertEqual((said["state"], said["why"]), ("unknown", "no answer from GitHub's API (ConnectionError)"))
        status._site_unknown["at"] -= status._keep_site() + 1
        self.assertEqual(self.said(running=LATEST)["state"], "current")

    # ---- when the API won't say, git does: the branches a fetch begins with, which need no token
    def by_git(self, main, running=RUNNING, calls=1):
        """site_status() with the API refusing the token (403) and those without one (429), and git saying `main`."""
        advert = (b"001e# service=git-upload-pack\n0000" +
                  b"0153" + b"9" * 40 + b" HEAD\x00multi_ack thin-pack side-band symref=HEAD:refs/heads/main agent=git/github\n" +
                  b"0040" + b"8" * 40 + b" refs/heads/main2\n" +
                  b"003f" + main.encode() + b" refs/heads/main\n" +
                  b"0046" + b"7" * 40 + b" refs/heads/maintenance\n" +
                  b"0044" + b"6" * 40 + b" refs/pull/1/head\n0000")
        asked = []

        def get(url, **kwargs):
            asked.append(url)
            if url.endswith(".git/info/refs"):
                self.assertEqual(kwargs["params"], {"service": "git-upload-pack"})
                self.assertNotIn("headers", kwargs, "no token goes with it")
                return mock.Mock(status_code=200, content=advert)
            raise self.refusing(429)

        with mock.patch.object(status, "get_build_info", return_value={"commit": running}), \
             mock.patch.dict("os.environ", {"GH_TOKEN": "for-the-content-repo"}), \
             mock.patch.object(review, "_github_get", side_effect=self.refusing(403)), \
             mock.patch.object(status.requests, "get", side_effect=get):
            said = [status.site_status(NOW) for _ in range(calls)]
        self.asked = asked
        return said[-1]

    def test_when_the_api_wont_say_git_says_the_site_is_up_to_date(self):
        with self.assertLogs(status.logger, "WARNING"):
            said = self.by_git(main=RUNNING, calls=20)
        self.assertEqual((said["state"], said["commit"], said["main"]), ("current", RUNNING, RUNNING))
        self.assertEqual(said["api"], "GitHub's API answered 403 with the site's token and 429 without one", "and how the API failed is still told")
        self.assertNotIn("why", said)
        self.assertEqual(self.asked, ["https://api.github.com/repos/ARENA-education/arena-heroku/commits/main",
                                      "https://github.com/ARENA-education/arena-heroku.git/info/refs"], "each asked once, for twenty tabs")

    def test_by_git_a_newer_main_is_being_deployed_and_then_isnt(self):
        with self.assertLogs(status.logger, "WARNING"):
            said = self.by_git(main=LATEST)
        self.assertEqual((said["state"], said["main"], said["since"], said["behind"]), ("deploying", LATEST, None, None),
                         "main moved, as far as this process has seen, just now: Heroku is releasing it")
        status._first_seen[LATEST] -= status.DEPLOYING + 1
        said = self.by_git(main=LATEST)
        self.assertEqual((said["state"], said["main"]), ("behind", LATEST), "ten minutes on and still not what runs")

    def test_gits_list_is_read_for_the_branch_itself(self):
        """(main2 and maintenance are other branches, and HEAD's line names main without being its line)"""
        with self.assertLogs(status.logger, "WARNING"):
            self.assertEqual(self.by_git(main=LATEST)["main"], LATEST)
        status._site_answers.clear()
        with mock.patch.object(status.requests, "get", return_value=mock.Mock(status_code=200, content=b"0000")):
            self.assertIsNone(status._main_by_git(), "a list without the branch: not known")

    def test_not_known(self):
        self.assertEqual(self.said(running=None)["state"], "unknown")
        self.assertEqual(self.asked, [], "nothing to ask about")
        with mock.patch.object(status, "get_build_info", return_value={"commit": RUNNING}), \
             mock.patch.object(review, "_github_get", side_effect=requests.ConnectionError("down")), \
             mock.patch.object(status.requests, "get", side_effect=requests.ConnectionError("down")), self.assertLogs(status.logger, "WARNING"):
            self.assertEqual(status.site_status(NOW)["state"], "unknown")

    @override_settings(STORAGES=PLAIN_STATIC)
    def test_the_api_says_both_and_the_banner_knows_the_pages_own_commit(self):
        with mock.patch.object(previews, "get_preview", return_value={**PREVIEW}), \
             mock.patch.object(status, "get_build_info", return_value={"commit": LATEST}), \
             mock.patch.object(review, "_github_get", side_effect=lambda path, **kw: {"sha": LATEST, "head": {"sha": SHOWN}}):
            said = self.client.get("/pr-preview/pr-7/api/status/").json()
        self.assertEqual((said["state"], said["site"]["state"], said["site"]["commit"]), ("current", "current", LATEST))
        with mock.patch.object(views, "get_all_chapters", return_value=[]), mock.patch.object(views, "get_build_info", return_value={
                 "commit": LATEST, "short": LATEST[:7], "commit_url": "x", "built_at": None, "repo_url": "x"}), \
             mock.patch.object(previews, "get_preview", return_value={"pr": 7, "title": "T", "head_sha": SHOWN, "pages": [], "notebooks": [],
                                                                      "source_maps": [], "masters": [], "config": False,
                                                                      "base_path": "/pr-preview/pr-7", "pr_url": "https://github.com/x/y/pull/7"}):
            index = self.client.get("/pr-preview/pr-7/")
        self.assertContains(index, f'id="site-status" class="preview-status site-status" data-commit="{LATEST}"')
