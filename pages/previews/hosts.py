"""
Keep PR previews on their own origin (PREVIEW_SITE_URL), apart from the main site (MAIN_SITE_URL).

A preview renders a pull request author's markdown, raw HTML included, so it is untrusted content. The main site
is where reviewers sign in with GitHub to post comments (review.py): if both were one origin, a script in a
preview could act with that sign-in. So, when both URLs are set:
  - the preview origin serves /pr-preview/... (and the static files and public JSON APIs its pages use), and
    redirects everything else to the main site;
  - the main site redirects /pr-preview/... to the preview origin.
Pick a preview origin that is a different *site*, not a subdomain of the main one (a subdomain can still set
cookies for the parent domain): another registrable domain, or the app's own herokuapp.com address, which is
on the public suffix list. With either URL unset, one origin serves everything (development).
"""

import os
from urllib.parse import urlsplit

from django.http import HttpResponseRedirect

PREVIEW_PREFIXES = ("/pr-preview/", "/static/", "/api/")


def _host(url: str) -> str:
    return urlsplit(url).netloc.lower()


class SplitPreviewOriginMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        main_url = os.environ.get("MAIN_SITE_URL", "").rstrip("/")
        preview_url = os.environ.get("PREVIEW_SITE_URL", "").rstrip("/")
        if main_url and preview_url:
            host = request.get_host().lower()
            path = request.get_full_path()
            on_preview = host == _host(preview_url)
            if on_preview and not request.path.startswith(PREVIEW_PREFIXES):
                return HttpResponseRedirect(main_url + path)
            if not on_preview and request.path.startswith("/pr-preview/"):
                return HttpResponseRedirect(preview_url + path)  # (browsers keep a permanent one, even a wrong one)
        return self.get_response(request)
