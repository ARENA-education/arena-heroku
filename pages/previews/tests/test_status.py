"""Whether a preview is of the pull request's latest commit (status.py), for the banner."""

import datetime
from unittest import mock

import requests
from django.http import Http404
from django.test import SimpleTestCase, override_settings

from pages import views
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
        self.assertEqual((resp.status_code, resp["Content-Type"]), (404, "application/json"))
        self.assertEqual(self.client.post("/pr-preview/pr-7/api/status/").status_code, 405)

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

    def test_when_github_wont_say_the_commit_is_still_given_with_why(self):
        with mock.patch.object(status, "get_build_info", return_value={"commit": RUNNING}), \
             mock.patch.dict("os.environ", {"GH_TOKEN": "for-the-content-repo"}), \
             mock.patch.object(review, "_github_get", side_effect=self.refusing(403)) as with_token, \
             mock.patch.object(status.requests, "get", side_effect=self.refusing(403)) as without, \
             self.assertLogs(status.logger, "WARNING"):
            said = status.site_status(NOW)
            for _ in range(20):  # twenty tabs asking
                again = status.site_status(NOW)
        self.assertEqual((said["state"], said["commit"], said["main"], said["why"]), ("unknown", RUNNING, None, "GitHub answered 403"))
        self.assertEqual((again["state"], again["why"]), ("unknown", "GitHub answered 403"))
        self.assertEqual((with_token.call_count, without.call_count), (1, 1), "GitHub isn't asked again for a while")

    def test_without_a_token_there_is_nothing_to_leave_out(self):
        with mock.patch.object(status, "get_build_info", return_value={"commit": RUNNING}), \
             mock.patch.dict("os.environ", {"GH_TOKEN": ""}), \
             mock.patch.object(review, "_github_get", side_effect=self.refusing(403)), \
             mock.patch.object(status.requests, "get") as get, self.assertLogs(status.logger, "WARNING"):
            said = status.site_status(NOW)
        self.assertEqual((said["state"], said["why"], get.call_count), ("unknown", "GitHub answered 403", 0))

    def test_after_a_while_it_asks_again(self):
        with mock.patch.object(status, "get_build_info", return_value={"commit": LATEST}), \
             mock.patch.object(review, "_github_get", side_effect=requests.ConnectionError("down")), self.assertLogs(status.logger, "WARNING"):
            said = status.site_status(NOW)
        self.assertEqual((said["state"], said["why"]), ("unknown", "no answer from GitHub (ConnectionError)"))
        status._site_unknown["at"] -= status._keep_site() + 1
        self.assertEqual(self.said(running=LATEST)["state"], "current")

    def test_not_known(self):
        self.assertEqual(self.said(running=None)["state"], "unknown")
        self.assertEqual(self.asked, [], "nothing to ask about")
        with mock.patch.object(status, "get_build_info", return_value={"commit": RUNNING}), \
             mock.patch.object(review, "_github_get", side_effect=requests.ConnectionError("down")), self.assertLogs(status.logger, "WARNING"):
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
