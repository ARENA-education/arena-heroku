"""
Whether a preview is of the pull request's latest commit: for the status in the preview's banner (banner.js).

A preview is built by the content repo's checks a couple of minutes after each push, and a page in a browser is of
whatever build it was loaded from. So the banner says which of these holds:
  current    the preview is of the pull request's latest commit
  building   there is a newer commit, and its preview is being built (or the check that builds it is about to start)
  failed     the check that builds the pages failed for the newer commit
  behind     there is a newer commit and nothing is building: no check ran for it (it changes nothing a page is
             built from), or the build finished without a preview appearing
  conflict   the pull request doesn't merge into main, so GitHub runs no check for it
  unknown    GitHub didn't answer
The page adds one of its own, "ready": the site's preview is newer than the page it is showing.

It asks GitHub with the site's read token (GH_TOKEN), and keeps each answer for some seconds: every open tab of a
preview asks the site twice a minute, and all of them share those answers.
"""

import datetime
import logging
import os

import requests
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from . import preview as previews
from . import review

logger = logging.getLogger(__name__)

CHECK_WORKFLOW = "check-master.yml"  # the content repo's workflow whose run builds a pull request's pages
PUBLISHING = 10 * 60  # seconds from that run's end within which the preview it built is still on its way (it is
# published by a second workflow, then GitHub's file servers and this site each keep the old one a few minutes)
STARTING = 3 * 60  # seconds from a push within which its check may not have started yet


def _keep() -> float:
    """How long an answer from GitHub is kept: without a token GitHub allows the site's address 60 questions an hour."""
    return 20 if os.environ.get("GH_TOKEN") else 120


def _age(stamp: str | None, now: datetime.datetime) -> float | None:
    try:
        return (now - datetime.datetime.fromisoformat((stamp or "").replace("Z", "+00:00"))).total_seconds()
    except ValueError:
        return None


def status(preview: dict, now: datetime.datetime | None = None) -> dict:
    """The state of a preview against its pull request: {"state", "shown", "head", "since", "url"} (see above).
    `since` is when the newer commit was pushed, as GitHub gives times; `url` is the failed check."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    shown = preview["head_sha"]
    said = {"state": "unknown", "shown": shown, "head": None, "since": None, "url": None}
    try:
        pull = review._github_get(f"/repos/{review.repo()}/pulls/{preview['pr']}", keep=_keep())
        head = said["head"] = pull["head"]["sha"]
        if head == shown:
            return {**said, "state": "current"}
        runs = review._github_get(f"/repos/{review.repo()}/actions/runs?head_sha={head}&per_page=30", keep=_keep())
    except (requests.RequestException, KeyError, TypeError, ValueError) as e:
        logger.warning("preview status for PR #%s: %s", preview["pr"], e)
        return said
    runs = [r for r in runs.get("workflow_runs", []) if isinstance(r, dict)]
    # (a push starts the workflows at once: the earliest run for the commit is when it was pushed)
    said["since"] = min((r.get("created_at") for r in runs if r.get("created_at")), default=None)
    checks = sorted((r for r in runs if str(r.get("path", "")).endswith(CHECK_WORKFLOW)), key=lambda r: r.get("created_at") or "")
    if checks:
        check = checks[-1]
        if check.get("status") != "completed":
            return {**said, "state": "building"}
        if check.get("conclusion") != "success":
            return {**said, "state": "failed", "url": check.get("html_url")}
        ended = _age(check.get("updated_at"), now)
        return {**said, "state": "building" if ended is not None and ended < PUBLISHING else "behind"}
    if pull.get("mergeable_state") == "dirty":
        return {**said, "state": "conflict"}
    pushed = _age(said["since"], now)
    return {**said, "state": "building" if pushed is not None and pushed < STARTING else "behind"}


@require_GET
@never_cache
def status_api(request, pr: int):
    """GET /pr-preview/pr-<N>/api/status/ : see `status`. (JSON whatever happens: a script reads it.)"""
    try:
        preview = previews.get_preview(pr)
    except Http404:
        return JsonResponse({"error": f"No preview for PR #{pr}"}, status=404)
    return JsonResponse(status(preview))
