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
  removed    there is no preview any more: the pull request was merged or closed, conflicts with main, or changes no
             page now
  unknown    GitHub didn't answer
The page adds one of its own, "ready": the site's preview is newer than the page it is showing.

The banner says the same of the site itself, since a change to how previews work is only there once this repo's
main has been deployed (`site_status`):
  current    the site is running main's latest commit
  deploying  main has a newer commit, merged in the last few minutes: Heroku is building and releasing it
  behind     main has had a newer commit for a while: its release may have failed (the tests gate it), or nothing
             deploys main here
  other      the site is running a commit that isn't one of main's (a branch, a checkout with changes)
  unknown    GitHub didn't say where main is, by its API or to git: the banner still names the commit that is running
and the page adds "reload": the site has been deployed since the page was loaded, so its scripts are the older ones.

It asks GitHub with the site's read token (GH_TOKEN), and keeps each answer for some seconds: every open tab of a
preview asks the site twice a minute, and all of them share those answers.
"""

import datetime
import logging
import os
import re
import time

import requests
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from ..build_info import REPO_URL, get_build_info
from . import audit
from . import preview as previews
from . import review

logger = logging.getLogger(__name__)

CHECK_WORKFLOW = "check-master.yml"  # the content repo's workflow whose run builds a pull request's pages
PUBLISHING = 10 * 60  # seconds from that run's end within which the preview it built is still on its way (it is
# published by a second workflow, then GitHub's file servers and this site each keep the old one a few minutes)
STARTING = 3 * 60  # seconds from a push within which its check may not have started yet
DEPLOYING = 10 * 60  # seconds from a merge into this site's main within which Heroku is still building and releasing it
SITE_BRANCH = "main"  # what is deployed


def _keep() -> float:
    """How long an answer from GitHub is kept: without a token GitHub allows the site's address 60 questions an hour."""
    return 20 if os.environ.get("GH_TOKEN") else 120


def _keep_site() -> float:
    """How long what GitHub says of this site's main is kept. A merge there is rare, and without a token the site's
    60 questions an hour are for the pull requests: the site then asks about itself four times an hour."""
    return 60 if os.environ.get("GH_TOKEN") else 15 * 60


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
        if audit.audit_for(preview["pr"]):  # (built once, from a checkout: a push doesn't renew it)
            return {**said, "state": "behind", "audit": True}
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


_site_answers: dict[str, tuple[float, object]] = {}  # what GitHub said of this site's repository, asked without a token
_site_unknown = {"at": 0.0, "why": ""}  # the last time its API didn't say, and how
_first_seen: dict[str, float] = {}  # when this process first saw each commit of main that it isn't running


class _NoAnswer(Exception):
    """GitHub's API didn't say. The message is how, for the banner's tooltip and the status API."""


def _code(error) -> int | None:
    return getattr(getattr(error, "response", None), "status_code", None)


def _ask_about_site(path: str):
    """GitHub's API's answer about this site's own repository. The repository is public, and the site's token may
    be one made for the content repository alone, which GitHub then refuses here: if it does, the question is asked
    once more without the token. Raises _NoAnswer with how each went, or the 404 if what was asked about isn't
    there for anyone."""
    token = bool(os.environ.get("GH_TOKEN"))
    try:
        return review._github_get(path, keep=_keep_site())
    except requests.HTTPError as e:
        first = _code(e)
        if first == 404 and not token:
            raise
        if not token or first not in (401, 403, 404):
            raise _NoAnswer(f"GitHub's API answered {first}") from e
    except requests.RequestException as e:
        raise _NoAnswer(f"no answer from GitHub's API ({type(e).__name__})") from e
    kept = _site_answers.get(path)
    if kept and time.time() - kept[0] < _keep_site():
        return kept[1]
    try:
        resp = requests.get(f"{review.api_url()}{path}", timeout=10,
                            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
        resp.raise_for_status()
    except requests.HTTPError as e:
        if first == 404 and _code(e) == 404:
            raise
        raise _NoAnswer(f"GitHub's API answered {first} with the site's token and {_code(e)} without one") from e
    except requests.RequestException as e:
        raise _NoAnswer(f"GitHub's API answered {first} with the site's token and didn't answer without one "
                        f"({type(e).__name__})") from e
    _site_answers[path] = (time.time(), resp.json())
    return _site_answers[path][1]


def _main_by_git() -> str | None:
    """Where the site's main is, as GitHub tells git itself: the list of branches a fetch begins with. It needs no
    token and isn't counted against the API's allowance, so it still answers when the API won't (a token made for
    another repository, and none of the allowance left for those who ask without one: 429). Kept like the API's
    answers, also when it didn't say (None)."""
    kept = _site_answers.get("git")
    if kept and time.time() - kept[0] < _keep_site():
        return kept[1]
    main = None
    try:
        resp = requests.get(f"{REPO_URL}.git/info/refs", params={"service": "git-upload-pack"}, timeout=10)
        resp.raise_for_status()
        found = re.search(rb"([0-9a-f]{40}) refs/heads/" + re.escape(SITE_BRANCH.encode()) + rb"\n", resp.content)
        main = found.group(1).decode() if found else None
    except requests.RequestException as e:
        logger.warning("site status: git didn't say where main is either (%s)", type(e).__name__)
    _site_answers["git"] = (time.time(), main)
    return main


def _by_the_api(said: dict, now: datetime.datetime) -> dict:
    repo = REPO_URL.removeprefix("https://github.com/")
    head = _ask_about_site(f"/repos/{repo}/commits/{SITE_BRANCH}")
    main = head["sha"]
    if main == said["commit"]:
        return {**said, "main": main, "state": "current"}
    since = head["commit"]["committer"]["date"]
    # Is main ahead of what is running (the usual: a merge not deployed yet), or is this something else?
    try:
        compared = _ask_about_site(f"/repos/{repo}/compare/{said['commit']}...{main}")
    except requests.HTTPError as e:
        if _code(e) == 404:  # GitHub has no such commit: a local one
            return {**said, "main": main, "since": since, "state": "other"}
        raise
    if compared.get("status") != "ahead":
        return {**said, "main": main, "since": since, "state": "other"}
    merged = _age(since, now)
    return {**said, "main": main, "since": since, "behind": compared.get("ahead_by"),
            "state": "deploying" if merged is not None and merged < DEPLOYING else "behind"}


def site_status(now: datetime.datetime | None = None) -> dict:
    """The site's own state against its repository: {"state", "commit", "main", "since", "behind"} (see above).
    `commit` is what is running, `main` the branch's latest, `since` when that was committed (merged), `behind` how
    many commits the site lacks.

    When GitHub's API won't say, "api" is how it failed, and main is asked of git instead (_main_by_git): that
    tells current from not. `since` and `behind` are then unknown, and "deploying" is the first ten minutes after
    this process first saw that commit of main. With neither, "unknown", and "why".
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    build = get_build_info()
    said = {"state": "unknown", "commit": build["commit"] if build else None, "main": None, "since": None, "behind": None}
    if not said["commit"]:
        return said
    # After a question the API didn't answer, it isn't asked again for a while: every open tab asks the site twice
    # a minute, and a site without a token has 60 questions an hour for everything
    if time.time() - _site_unknown["at"] >= _keep_site():
        try:
            return _by_the_api(said, now)
        except (_NoAnswer, requests.RequestException, KeyError, TypeError, ValueError) as e:
            why = str(e) if isinstance(e, _NoAnswer) else f"GitHub's API answered {_code(e) or 'with ' + type(e).__name__}"
            logger.warning("site status: %s", why)
            _site_unknown.update(at=time.time(), why=why)
    api = _site_unknown["why"]
    main = _main_by_git()
    if main is None:
        return {**said, "why": api, "api": api}
    if main == said["commit"]:
        return {**said, "main": main, "state": "current", "api": api}
    seen = time.time() - _first_seen.setdefault(main, time.time())
    return {**said, "main": main, "state": "deploying" if seen < DEPLOYING else "behind", "api": api}


@require_GET
@never_cache
def status_api(request, pr: int):
    """GET /pr-preview/pr-<N>/api/status/ : see `status`, with `site_status` as "site". (JSON whatever happens: a
    script reads it.)"""
    try:
        preview = previews.get_preview(pr)
    except Http404 as e:
        # (get_preview says the same when GitHub doesn't answer: the preview may well be there then)
        gone = e.__cause__ is None or _code(e.__cause__) == 404
        return JsonResponse({"error": f"No preview for PR #{pr}", "state": "removed" if gone else "unknown"}, status=404)
    return JsonResponse({**status(preview), "site": site_status()})
