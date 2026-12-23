"""The routes of PR previews: the preview's pages and APIs (/pr-preview/...) and the main site's review pages
(/review/...). pages/urls.py puts these before its own catch-all chapter routes."""

import functools

from django.urls import path

from .. import views as site
from . import audit, preview, review, status

def fresh(view):
    """A page of a preview isn't kept by the browser (the site's own pages are, for five minutes): a preview is
    rebuilt on every push, and a reviewer who reloads must get the build the banner says is there."""

    @functools.wraps(view)
    def answered(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        response["Cache-Control"] = "no-cache"
        return response

    return answered


urlpatterns = [
    # Comments and suggested edits (review.py): read on the preview, posted from the main site. Before the
    # section API, whose <chapter_id>/<section_id> would match api/review/....
    # Whether the preview is of the pull request's latest commit, for the banner (status.py)
    path("pr-preview/pr-<int:pr>/api/status/", status.status_api, name="preview_status"),
    path("pr-preview/pr-<int:pr>/api/review/source/", review.source_api, name="review_source"),
    path("pr-preview/pr-<int:pr>/api/review/before/", review.before_api, name="review_before"),
    path("pr-preview/pr-<int:pr>/api/review/comments/", review.comments_api, name="review_comments"),
    path("pr-preview/pr-<int:pr>/api/review/master/", review.master_api, name="review_master"),
    path("pr-preview/pr-<int:pr>/api/review/where/", review.where_api, name="review_where"),
    path("pr-preview/pr-<int:pr>/api/review/render/", review.render_api, name="review_render"),
    path("pr-preview/pr-<int:pr>/api/review/converter/", review.converter_api, name="review_converter"),
    # An audit on this machine (audit.py): the preview's edits are a checkout's files
    path("pr-preview/pr-<int:pr>/api/audit/edits/", audit.edits_api, name="audit_edits"),
    path("pr-preview/pr-<int:pr>/api/audit/patch/", audit.patch, name="audit_patch"),
    path("review/pr-<int:pr>/start/", review.start, name="review_start"),
    path("review/pr-<int:pr>/commit/", review.commit_start, name="review_commit"),
    path("review/pr-<int:pr>/patch/", review.patch, name="review_patch"),
    path("review/<str:review_id>/authorize/", review.authorize, name="review_authorize"),
    path("review/github/callback/", review.github_callback, name="review_callback"),
    path("review/done/<str:result_id>/", review.result, name="review_result"),
    # The preview itself: the same chapter pages, rendered from the content repo's `pr-preview` branch
    path("pr-preview/pr-<int:pr>/", fresh(preview.preview_index), name="preview_index"),
    path("pr-preview/pr-<int:pr>/api/<str:chapter_id>/<str:section_id>/", fresh(site.section_api), name="preview_section_api"),
    path("pr-preview/pr-<int:pr>/<str:chapter_id>/", fresh(site.chapter_view), name="preview_chapter"),
    path("pr-preview/pr-<int:pr>/<str:chapter_id>/<str:section_id>/", fresh(site.chapter_view), name="preview_section"),
    path(
        "pr-preview/pr-<int:pr>/<str:chapter_id>/<str:section_id>/<str:subsection_id>/",
        fresh(site.chapter_view),
        name="preview_subsection",
    ),
]
