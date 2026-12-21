# Per-PR website previews

Every pull request to the content repo (`ARENA-education/ARENA_materials`) that
changes a page of this site gets its own rendered copy of that page, with a
side-by-side **diff vs main** view:

```
https://learn.arena.education/pr-preview/pr-<N>/
```

A bot comments that URL on the PR. Everything of the previews' on this site is in this folder,
`pages/previews/` (paths below are from it unless they start with `pages/`). The idea and the diff view are ported from
[iliad-team/iliad-intensive](https://github.com/iliad-team/iliad-intensive)
(`docs/PR-PREVIEWS.md`, `public/diff.js`); the plumbing is different because
the two sites are built differently.

## How it works

ILIAD's site is a static export, so a preview there is a second build of the
whole site under a path prefix. This site is not built at all: it fetches
markdown from the content repo at request time and renders it. So a preview
here is **the same app, rendering the same URL from different markdown** — no
second deploy, no build step.

The catch is *which* markdown. A content PR edits master files
(`infrastructure/chapters/**/master_*.py`); the pages this site renders
(`chapterX/instructions/pages/*.md`) are regenerated from them only after
merge. A PR's own branch therefore still holds the old pages. Two halves:

**Content repo** (`.github/workflows/` there, documented in its own
`.github/PR-PREVIEWS.md`): the PR check already regenerates the changed sections;
it now uploads the regenerated pages, and a second workflow copies them to a
`pr-preview` branch:

```
pr-preview branch
  pr-407/preview.json                                  {pr, title, head_sha, pages: [...], notebooks: [...]}
  pr-407/chapter0_fundamentals/instructions/pages/03_[0.3]_Optimization.md
  pr-407/chapter0_fundamentals/exercises/part3_optimization/0.3_Optimization_exercises.ipynb
  pr-407/chapter0_fundamentals/exercises/part3_optimization/tests.py
  pr-412/...
```

**This repo**:

| Piece | Where |
|---|---|
| `/pr-preview/pr-<N>/…` routes — the chapter pages and the section API again, with a `pr` argument | `urls.py` |
| `get_preview()` reads `pr-<N>/preview.json` (404 → no such preview); `fetch_content()` serves a page from the preview if the manifest lists it, otherwise from main as usual | `preview.py` |
| `mark_changed_subsections()` flags the subsections whose rendered HTML differs from main's (`changed`), after giving main's text the same Colab-link rewrite; the sidebar tints those, and the sections the PR changes, green | `preview.py`, `pages/templates/chapter.html`, `pages/static/js/chapter-nav.js` |
| `colab_links()` points the Colab links of the notebooks the manifest lists at the PR's copies | `preview.py` |
| `preview_index` — landing page listing the pages the PR changes | `preview.py`, `templates/previews/preview_index.html` |
| Banner, `noindex`, `window.ARENA_BASE_PATH` (included by `pages/templates/base.html` when the view passes a `preview`); `{{ base_path }}` on in-site links so navigation stays inside the preview | `templates/previews/head.html`, `banner.html`, `scripts.html`; `pages/templates/chapter.html` |
| `BASE_PATH` on the URLs chapter-nav builds, and an `arena:content-rendered` event after each client-side render | `pages/static/js/chapter-nav.js` |
| The diff view | `static/previews/js/diff.js`, `static/previews/css/previews.css` |

Outside `/pr-preview/` none of it is active: `base_path` renders as an empty
string, and the banner, the script tag and `diff.js` itself are only emitted
when the view passes a `preview`.

### The diff view

Tick **diff vs main** in the banner. `diff.js` fetches the current section
from the section API twice — `/pr-preview/pr-<N>/api/<chapter>/<section>/` and
`/api/<chapter>/<section>/` — and takes the current subsection from each. Both
are this origin and both return rendered HTML, so there is nothing to scrape.

From there it is ILIAD's algorithm unchanged: split both articles into leaf
blocks, sequence-diff them (LCS), pair removed+added blocks that share enough
words into edits with word-level marks inside (an inline formula is one
token; KaTeX's MathML annotation supplies the TeX source), then pad matched
blocks into shared rows so the two columns scroll together. Solutions
(`<details>`) that contain a change are opened. **sync scroll** off gives each
column its own scrollbar.

The banner is pinned to the top of the window (sticky, above the sticky nav),
so the controls stay in reach while scrolling. Its height varies with
wrapping, so a script in `base.html` measures it into `--banner-height`, and
the nav, sidebars, the diff view's column headers and anchor jumps offset by
`--header-height` (nav + banner; just the nav on the live site).

The two checkboxes are independent, and the view is on when either is ticked.
With **diff vs main** off and **hide unchanged** on, only this PR's version
shows, at the usual width: its changes stay tinted and the unchanged runs
fold as below. Main is still fetched and diffed — that is how "unchanged" is
known — but its column is hidden and nothing is aligned. Untick both for the
plain page.

**hide unchanged** (off by default, so a preview opens as the plain page; remembered per browser) folds the
article's top-level blocks that match on both sides — paragraphs, headings,
whole exercise boxes, lists — keeping one block of context beside each
change. Each run collapses to a strip, one per heading, that names it and
says how many blocks it holds; clicking a strip opens that run and clicking
it again folds it back. Untick the box to see everything. This is ILIAD's
`foldUnchanged`, ported as is.

The site navigates client-side, so the view listens for
`arena:content-rendered` and rebuilds itself for each subsection. The status
readout (`−1 +4 ~1 blocks`) is per subsection; a subsection that does not
exist on main reports "subsection is new on this PR".

### Colab links

A page's Colab links open the notebooks on main, which do not have the PR's
changes: like the pages, notebooks are regenerated only after merge. So the
content repo publishes the PR's notebooks next to its pages and lists them in
the manifest's `notebooks`. Inside a preview, a link to a listed notebook

```
https://colab.research.google.com/github/<owner>/<repo>/blob/main/<path>.ipynb?t=20260928
```

is rewritten in the markdown, before rendering, to

```
https://colab.research.google.com/github/<owner>/<repo>/blob/pr-preview/pr-<N>/<path>.ipynb?t=<head sha>
```

Links to notebooks the PR did not regenerate are left alone, as is every link
when the manifest has no `notebooks` (a preview published before this
existed). The `?t=` is there because Colab keeps a copy of a notebook it has
opened; the PR's head commit makes each push a new URL.

The published notebooks are not main's with a different URL: each has a
banner cell, and a cell after the setup cell that fetches the PR's exercise
files. That is the content repo's doing, see its `.github/PR-PREVIEWS.md`.
The diff view compares text, so the rewritten links do not show up in it.

## Comments and suggested edits

A reviewer can comment on any part of a preview page, or suggest an edit to it,
and the result lands on the pull request as a GitHub review. A suggestion is a
```` ```suggestion ```` block, which the PR's author applies with **Commit
suggestion**; the PR's existing review comments show up on the preview, under
the paragraphs they are about.

On a preview page (`static/previews/js/review.js`):

- **Hover** any paragraph, list, heading or code block: it is tinted, and
  **Comment** / **Suggest edit** appear at its top right. **Select text** to
  comment on just that (the selection goes in as a quote).
- **Suggest edit** opens the *master file's* text for that block (markdown, or
  Python for a code block), not the rendered HTML. A chip says, as you type,
  whether the edit can be a one-click suggestion: GitHub only allows those (and
  line comments) on lines in the PR's diff. Code blocks show the file's line
  numbers, the PR's changed lines in green.
- What you write is kept in this browser (localStorage, per PR) and shown
  inline as **Pending**, until you submit it from the **Review** button at the
  bottom: that opens a confirmation page on the main site, then GitHub sign-in,
  then posts. The PR's comments are shown under the blocks they're on.

How a block finds its lines: the content repo builds each preview page with a
marker before every block (a paragraph, a list, a code block, a dropdown),
`<!-- arena-src: <master>#L<a>-L<b> h=<hash> -->`, giving the exact master lines
that block came from, or `<!-- arena-src: generated -->` before a block the
converter made (page links, learning objectives, a solution dropdown). The
markers are HTML comments, so they survive rendering. It publishes the master
files next to the pages (`preview.json`'s `masters`). review.js takes each
marker and the elements up to the next one as one block: no text matching. A
drafted edit keeps its block's hash, which finds the block again after the PR
moves it. Those are the lines of the
PR *merged into main*; GitHub wants the PR head's, so `review.py` maps the two
by content (`_LineMap`). A comment goes on as few lines as it is about: a
suggestion on the lines its edit changes, a quote on the quoted lines. Lines
outside the PR's diff get a file-level comment that names them (with the
change as a diff, for a suggestion).

| Piece | Where |
|---|---|
| Source-map markers, master files in the preview | content repo: `master_file.py`, `check-master.yml`, `publish-pr-preview.sh` |
| `…/api/review/master/`, `…/source/`, `…/comments/` (preview origin, read-only, the site's `GH_TOKEN`) | `review.py` |
| `/review/pr-<N>/start/` → confirm page; `/review/<id>/authorize/` → GitHub; `/review/github/callback/` → post | `review.py`, `templates/previews/review_confirm.html`, `review_result.html` |
| Markers left out when comparing with main | `strip_source_markers()` in `preview.py` |
| Split preview origin | `hosts.py` |

### Credentials: a GitHub App, used once per review

Posting is done **as the reviewer**, with a GitHub App's user-to-server token,
and nothing keeps that token:

1. The confirm page is on the main site; "Sign in with GitHub and post" sends
   the browser to GitHub with a random `state` and a PKCE challenge. The
   pending review is kept server-side (Django's file cache) for 15 minutes,
   tied to a cookie set by the confirm page.
2. The callback checks `state` and the cookie, exchanges the code for a token
   (the only use of the client secret), posts **one** review with `event:
   COMMENT` (it can't approve), then **revokes the token** straight away
   (`DELETE /applications/{client_id}/token`) and drops it. Nothing goes in a
   database, a log or a browser.

The App needs only **Pull requests: Read and write**, installed on the
content repo only: no other permission, no webhook, no private key. A token
can do only what both the App and the reviewer may, so an outside reviewer
can still only comment.

### The preview gets its own origin

A preview renders a PR author's HTML. With GitHub sign-in on the same origin,
a script in a preview could act with it, so `hosts.py` keeps them apart
when `MAIN_SITE_URL` and `PREVIEW_SITE_URL` are both set: the preview origin
serves only `/pr-preview/…` (plus static files and the public JSON APIs) and
redirects everything else to the main site; the main site redirects
`/pr-preview/…` to the preview origin. The only thing a preview can do is
submit a draft to the confirm page, which shows exactly what will be posted
and needs a click there. Make the preview origin a different *site*, not a
subdomain of the main one (a subdomain can still set cookies on the parent
domain): another registrable domain, or the app's `<name>.herokuapp.com`
address, which is on the public suffix list.

### Setting it up

As an owner of ARENA-education, with `gh` signed in and the Heroku CLI:

```sh
pages/previews/setup-review-app.sh <heroku-app>
```

It creates the App from a manifest (you click *Create GitHub App* on GitHub, with
the settings filled in), sets the four config vars below on the Heroku app, has
you install the App on `ARENA_materials`, and checks the installation's
permissions. By hand, it is:

1. **Create the GitHub App** (an org owner: ARENA-education → Settings →
   Developer settings → GitHub Apps → New):
   - name e.g. *ARENA preview reviews*; homepage the site;
   - **Callback URL** `https://learn.arena.education/review/github/callback/`;
     leave *Expire user authorization tokens* on; *Request user authorization
     during installation* off; *Enable Device Flow* off;
   - **Webhook**: untick *Active*;
   - **Repository permissions**: *Pull requests: Read and write*, to post
     reviews; nothing else (Metadata: read is automatic). Only if you also turn
     on **Commit** (`REVIEW_COMMITS=1`, which pushes a reviewer's edits to the
     PR's branch) does it need *Contents: Read and write* too. Either way, a
     user's token can only do what that user could do themselves;
   - *Only on this account*. Create it, then **Generate a new client secret**.
     Don't generate a private key: nothing uses one.
   - **Install** it on ARENA-education, *Only select repositories*:
     `ARENA_materials`. With commits on, committing to a PR opened from a fork
     also needs the App installed on that fork (by its owner).
2. **Heroku config vars**: `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET`,
   `MAIN_SITE_URL=https://learn.arena.education`,
   `PREVIEW_SITE_URL=https://<app>.herokuapp.com` (or another domain added
   with `heroku domains:add`), and `DEBUG=0` if it isn't already.
3. The content repo's `SITE_URL` variable can stay the main site: its links to
   `/pr-preview/…` are redirected.

Without the App's credentials everything but posting works: the confirm page
says posting isn't set up.

## Configuration

Previews themselves need nothing in production: they are read from the
`pr-preview` branch of the repo that `GH_OWNER` / `GH_REPO` already name.
Comments need the GitHub App, above.

| Env var | Default | |
|---|---|---|
| `PR_PREVIEW_BRANCH` | `pr-preview` | branch of the content repo holding previews |
| `PR_PREVIEW_RAW_BASE` | *(unset)* | full base URL to read previews from instead, e.g. a local server |
| `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET` | *(unset)* | the review GitHub App; posting is off without them |
| `MAIN_SITE_URL`, `PREVIEW_SITE_URL` | *(unset)* | the two origins; unset, one origin serves both (development only) |
| `REVIEW_COMMITS` | *(unset)* | `1` adds **Commit** to the review panel (needs the App's *Contents* permission); off, edits go only into reviews, as suggestions |
| `REVIEW_CACHE_DIR` | `/tmp/arena-review-cache` | where reviews wait between "Submit" and GitHub's redirect back |
| `GITHUB_API_URL`, `GITHUB_WEB_URL` | GitHub's | only to point at a stand-in GitHub in development |

### Trying it locally

Serve a fake `pr-preview` branch and point the app at it:

```sh
mkdir -p fake/pr-1/chapter0_fundamentals/instructions/pages
# ...put an edited copy of a page in there, plus fake/pr-1/preview.json:
#   {"pr": 1, "title": "test", "pages": ["chapter0_fundamentals/instructions/pages/01_[0.1]_Ray_Tracing.md"]}
python3 -m http.server 8901 --directory fake &
PR_PREVIEW_RAW_BASE=http://127.0.0.1:8901 python3 manage.py runserver
# open http://127.0.0.1:8000/pr-preview/pr-1/
```

`http.server` sends `.md` without a charset, which turns non-ASCII text into
mojibake (GitHub sends UTF-8); if that matters, serve with
`Content-Type: text/plain; charset=utf-8`.

Tests: `python3 manage.py test pages`.

## Security

A preview is PR-author-controlled markdown — which may contain raw HTML —
rendered on this site's origin. That is why the app reads previews **only**
from the `pr-preview` branch, which only the content repo's workflow writes,
and only for authors it trusts (members and collaborators, or any PR a
maintainer has given the `preview` label). Do not "simplify" this to reading `refs/pull/<N>/head`
directly: raw.githubusercontent.com does serve it, but that would render
markdown from anyone who opens a PR.

PR titles reach the page through Django's autoescaping; keep them out of
`|safe`.

A previewed notebook is the PR author's code, run by whoever opens it, in
their own Colab session. It is published under the same gate as the pages,
and the Colab links are only ever rewritten to the `pr-preview` branch of the
content repo, never to a fork.

## Known limitations

- **Comments find their lines by matching text.** A block whose text can't be
  found in its master cell (mostly display maths) joins the block before it;
  a solution dropdown, whose source is another cell, gets no tools. A PR that
  is pushed between opening the confirm page and posting can make GitHub
  refuse a comment whose lines moved: the result page says which.
- **Pending reviews live in one web dyno's file cache**, so with more than one
  dyno the GitHub redirect can land on another and find nothing ("expired").
  Move `CACHES` to Redis or Postgres before scaling out.
- **In the diff view**, comment cards sit in the PR's column and take part in
  its alignment spacers, so the columns can drift a little.

- **The chapter list comes from main.** `config.yaml` is not previewed, so a PR
  that adds, renames or reorders sections shows main's navigation.
- **Only the pages and the Colab links.** The right sidebar's download /
  copy-context / chat features read `/api/raw/…`, i.e. main's files, even
  inside a preview.
- **Freshness.** raw.githubusercontent.com caches for about five minutes, and
  this app's responses carry `max-age=300`; a push can take that long to show.
  Each process also keeps what it fetched (`pages/github_cache.py`) and
  revalidates it at most once a minute. When the content repo removes a
  preview (PR closed, or no changed page left), the next revalidation gets a
  404 and drops it, so the preview 404s here too. Other fetch errors (GitHub
  down, rate limited) keep serving the last copy.
- **Blocks are matched by content**, so inserting an exercise mid-section shows
  later renumbered headings as edited (true, but noisy). A solution with a
  removed sentence opens on the left only.
- **Alignment is measured, not computed**: a very late-loading image can leave
  a few px of drift; there is a second pass after 1.5 s.
