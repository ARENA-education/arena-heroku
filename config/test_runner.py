"""The runner for `manage.py test`: the tests give the same result wherever they run.

On Heroku the tests run in the release phase, with the app's config vars set. Some of those change what a request
does (with MAIN_SITE_URL and PREVIEW_SITE_URL set, a preview page asked for on another host is a redirect), and some
are real credentials. So the runner takes the site's config out of the environment for the run. A test which needs
one of these sets it for itself.

The tests also run without network access. A test which fetches from GitHub passes while GitHub answers and on a
machine with a checkout of ARENA_materials beside this repo (the chapter list is read from it), and would stop a
deploy on the day GitHub doesn't answer. Here it fails everywhere, and says why.
"""

import contextlib
import os
import socket
from unittest import mock

from django.conf import settings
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
    "PR_PREVIEW_DIR",
    "ARENA_AUDIT",
)
# Read once, when the site starts (settings.py, and where a local checkout of the materials is)
AT_START_UP = ("SECRET_KEY", "DEBUG", "REVIEW_CACHE_DIR", "ARENA_MATERIALS_DIR")


def _is_this_machine(address) -> bool:
    if not isinstance(address, tuple):  # a Unix socket
        return True
    host = address[0].decode() if isinstance(address[0], bytes) else address[0]
    return host in ("", "localhost", "::1") or str(host).startswith("127.")


def _refuse(where) -> OSError:
    return OSError(
        f"the tests run without network access (tried {where}): they gate the deploy on Heroku, so they must not "
        "need GitHub or anything else to answer. Fake what this test fetches."
    )


@contextlib.contextmanager
def no_network():
    """Connections to anywhere but this machine fail, as they would with the network down."""
    connect, connect_ex, getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def checked(real):
        def call(sock, address, *args):
            if not _is_this_machine(address):
                raise _refuse(address)
            return real(sock, address, *args)

        return call

    def lookup(host, *args, **kwargs):
        if host is not None and not _is_this_machine((host,)):
            raise _refuse(host)
        return getaddrinfo(host, *args, **kwargs)

    with mock.patch.object(socket.socket, "connect", checked(connect)), \
         mock.patch.object(socket.socket, "connect_ex", checked(connect_ex)), \
         mock.patch.object(socket, "getaddrinfo", lookup):
        yield


class Runner(DiscoverRunner):
    def setup_test_environment(self, **kwargs):
        self._site_config = {name: os.environ.pop(name) for name in SITE_CONFIG if name in os.environ}
        super().setup_test_environment(**kwargs)
        settings.SECURE_SSL_REDIRECT = False  # (the tests ask over http)

    def teardown_test_environment(self, **kwargs):
        super().teardown_test_environment(**kwargs)
        os.environ.update(self._site_config)

    def run_suite(self, suite, **kwargs):
        # (from here on: the test modules are imported by now, and importing the site loads its tokeniser's data)
        with no_network():
            return super().run_suite(suite, **kwargs)
