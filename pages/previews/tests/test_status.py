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
