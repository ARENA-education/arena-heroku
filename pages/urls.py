from django.urls import path

from . import review
from .views import (
    SPLIT_SECTION_REDIRECTS,
    chapter_view,
    chat_api,
    dev_page,
    download_papers_api,
    faq,
    home,
    legacy_section_redirect,
    planner_view,
    preview_index,
    raw_content_api,
    section_api,
    setup,
    split_section_redirect,
    static_context_api,
    system_requirements,
    token_count_api,
    version_view,
)

# Old section IDs that were moved from chapter1 to chapter4
_OLD_SECTION_IDS = [
    "41_emergent_misalignment",
    "42_science_misalignment",
    "43_reasoning_models",
    "44_persona_vectors",
    "45_investigator_agents",
    "1_6_overview",
]

urlpatterns = [
    path("", home, name="home"),
    path("version/", version_view, name="version"),
    path("planner/", planner_view, name="planner"),
    path("setup/", setup, name="setup"),
    path("faq/", faq, name="faq"),
    path("dev/", dev_page, name="dev"),
    path("system-requirements/", system_requirements, name="system_requirements"),
    # API endpoint for fetching section content (used by JavaScript)
    path("api/<str:chapter_id>/<str:section_id>/", section_api, name="section_api"),
    # API endpoint for token counting
    path("api/token-count/", token_count_api, name="token_count_api"),
    # API endpoint for chat
    path("api/chat/", chat_api, name="chat_api"),
    # API endpoint for static page context (for chat on non-chapter pages)
    path("api/static-context/", static_context_api, name="static_context_api"),
    # API endpoint for downloading papers
    path("api/download-papers/", download_papers_api, name="download_papers_api"),
    # API endpoint for raw file content (local-first, then GitHub)
    path("api/raw/<path:file_path>", raw_content_api, name="raw_content_api"),
]

# Redirects for old chapter1 alignment science section URLs → chapter4
for _old_id in _OLD_SECTION_IDS:
    urlpatterns.append(
        path(f"chapter1_transformer_interp/{_old_id}/", legacy_section_redirect, {"section_id": _old_id}, name=f"redirect_{_old_id}")
    )
    urlpatterns.append(
        path(f"chapter1_transformer_interp/{_old_id}/<str:subsection_id>/", legacy_section_redirect, {"section_id": _old_id}, name=f"redirect_{_old_id}_sub")
    )

# Redirects for old subsection URLs of sections that were split into a group (e.g. 0.5 -> 0.5.1 / 0.5.2)
for _chapter_id, _section_id in SPLIT_SECTION_REDIRECTS:
    urlpatterns.append(
        path(
            f"{_chapter_id}/{_section_id}/<str:subsection_id>/",
            split_section_redirect,
            {"chapter_id": _chapter_id, "section_id": _section_id},
            name=f"redirect_split_{_section_id}",
        )
    )

# Per-PR previews: the same chapter pages, rendered from the content repo's
# `pr-preview` branch instead of main. See docs/PR-PREVIEWS.md.
urlpatterns += [
    # Comments and suggested edits (review.py): read on the preview, posted from the main site. Before the
    # section API, whose <chapter_id>/<section_id> would match api/review/....
    path("pr-preview/pr-<int:pr>/api/review/source/", review.source_api, name="review_source"),
    path("pr-preview/pr-<int:pr>/api/review/comments/", review.comments_api, name="review_comments"),
    path("pr-preview/pr-<int:pr>/api/review/master/", review.master_api, name="review_master"),
    path("review/pr-<int:pr>/start/", review.start, name="review_start"),
    path("review/pr-<int:pr>/commit/", review.commit_start, name="review_commit"),
    path("pr-preview/pr-<int:pr>/api/review/render/", review.render_api, name="review_render"),
    path("review/<str:review_id>/authorize/", review.authorize, name="review_authorize"),
    path("review/github/callback/", review.github_callback, name="review_callback"),
    path("pr-preview/pr-<int:pr>/", preview_index, name="preview_index"),
    path("pr-preview/pr-<int:pr>/api/<str:chapter_id>/<str:section_id>/", section_api, name="preview_section_api"),
    path("pr-preview/pr-<int:pr>/<str:chapter_id>/", chapter_view, name="preview_chapter"),
    path("pr-preview/pr-<int:pr>/<str:chapter_id>/<str:section_id>/", chapter_view, name="preview_section"),
    path(
        "pr-preview/pr-<int:pr>/<str:chapter_id>/<str:section_id>/<str:subsection_id>/",
        chapter_view,
        name="preview_subsection",
    ),
]

urlpatterns += [
    # Chapter overview (no section selected)
    path("<str:chapter_id>/", chapter_view, name="chapter"),
    # Section view (with optional subsection)
    path("<str:chapter_id>/<str:section_id>/", chapter_view, name="section"),
    path("<str:chapter_id>/<str:section_id>/<str:subsection_id>/", chapter_view, name="subsection"),
]
