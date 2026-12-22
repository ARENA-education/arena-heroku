"""The runner for `manage.py test`: the tests give the same result wherever they run.

On Heroku the tests run in the release phase, with the app's config vars set. Some of those change what a request
does (with MAIN_SITE_URL and PREVIEW_SITE_URL set, a preview page asked for on another host is a redirect), and some
are real credentials. So the runner takes the site's config out of the environment for the run. A test which needs
one of these sets it for itself.
"""

import os

from django.test.runner import DiscoverRunner

# Everything the site reads from the environment while it handles a request (not what settings.py reads at start-up)
SITE_CONFIG = (
    "MAIN_SITE_URL",
    "PREVIEW_SITE_URL",
    "GITHUB_APP_CLIENT_ID",
    "GITHUB_APP_CLIENT_SECRET",
    "REVIEW_COMMITS",
    "GH_TOKEN",
    "GH_OWNER",
    "GH_REPO",
    "GH_BRANCH",
    "GITHUB_API_URL",
    "GITHUB_WEB_URL",
    "PR_PREVIEW_RAW_BASE",
    "PR_PREVIEW_BRANCH",
    "HEROKU_SLUG_COMMIT",
    "HEROKU_RELEASE_CREATED_AT",
    "OPENAI_API_KEY",
)
# Read once, when the site starts (settings.py, and where a local checkout of the materials is)
AT_START_UP = ("SECRET_KEY", "DEBUG", "REVIEW_CACHE_DIR", "ARENA_MATERIALS_DIR")


class Runner(DiscoverRunner):
    def setup_test_environment(self, **kwargs):
        self._site_config = {name: os.environ.pop(name) for name in SITE_CONFIG if name in os.environ}
        super().setup_test_environment(**kwargs)

    def teardown_test_environment(self, **kwargs):
        super().teardown_test_environment(**kwargs)
        os.environ.update(self._site_config)
