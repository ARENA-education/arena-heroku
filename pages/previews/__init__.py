"""
PR previews: every pull request on the content repo gets a copy of the site's pages as it would change them, at
/pr-preview/pr-<N>/, where reviewers can comment on a page or edit it and post that to the pull request.

Everything of theirs is in this folder (README.md explains how it works and how to set it up):

  preview.py    reading a preview from the content repo's `pr-preview` branch
  review.py     comments and edits from a preview, posted to the pull request on GitHub as the reviewer
  hosts.py      keeps previews on their own origin, apart from the main site, where reviewers sign in
  urls.py       their routes
  templates/    the banner and scripts a preview adds to the site's pages, and the main site's review pages
  static/       diff.js (compare with main), review.js (comment and edit) and their styles
  tests/        `python manage.py test pages` runs them with the rest
  setup-review-app.sh   creates the GitHub App that posting needs

The pages themselves are rendered by pages/views.py, the same as the live site's.
"""
