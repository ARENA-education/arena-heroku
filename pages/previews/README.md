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
| `mark_changed_subsections()` flags the subsections whose rendered HTML differs from main's (`changed`), after giving main's text the same Colab-link rewrite and requirements card, and adds the parts only main has, as such; the sidebar tints those, and the sections the PR changes, green | `preview.py`, `pages/templates/chapter.html`, `pages/static/js/chapter-nav.js` |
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

**in one column** (offered while *diff vs main* is ticked) shows the same diff
as a git diff reads, in the PR's column alone at the page's usual width:

- a block the PR adds is green, as in two columns;
- a block it edits is one block, with the words it lost struck out in red in
  front of the green ones that replaced them (`mergeWords`). A phrase that was
  rewritten is one red run and one green, not word by word: a space between
  two changes belongs to the change;
- a block it removes is put back where it was, in red (`unify`): a list item
  in its list, a whole list or dropdown between its neighbours;
- an edited table, figure or display equation is shown whole, the old one in
  red above the new one in green.

What is red there is main's, not the PR's: it isn't selected with the text
around it, and the review tools don't take it for a block of the PR
(`diff-from-main`). The column minus the green is main's text, and minus the
red is the PR's. **hide unchanged** folds it like the two columns.

A paragraph that goes on after a display equation is, in the page's HTML,
bare text directly in the article. Both views wrap such runs to compare them
(`wrapInlineRuns` with `top`); before, that text was never compared.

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
banner cell, and a cell next to the setup cell that fetches the PR's exercise
files. That is the content repo's doing, see its `.github/PR-PREVIEWS.md`.
The diff view leaves Colab links out, so the rewritten ones do not show up in it.

Links in the text to the course's other pages are full addresses of the live
site; inside a preview they lead to the same page of the preview.

## The banner: is this the latest build?

Every page of a preview has a yellow bar saying it is a preview. It also says
whether the page is of the pull request's **latest commit**, since a preview is
rebuilt a couple of minutes after each push and a tab can stay open for hours:

| In the bar | Means |
|---|---|
| Up to date with the PR | the preview is of the latest commit |
| Rebuilding for `abc1234` | a newer commit was pushed and its check is queued, running, or has just passed (the preview follows within minutes) |
| Newer build ready, **Reload** | the site's preview is newer than the page in this tab |
| Latest commit didn't build, **Why** | the check that builds the pages failed for the newer commit; the link is its run |
| Behind the PR | a newer commit, and nothing building: no check ran for it (it changes nothing a page is built from), or one passed long ago and no preview came. In an audit: any newer commit |
| Conflicts with main | the pull request doesn't merge, so GitHub runs no check for it |
| This preview has been taken down | the pull request was merged or closed, conflicts with main, or changes no page any more |
| Couldn't check | GitHub didn't answer |

The page asks `/pr-preview/pr-<N>/api/status/` (`status.py`) twice a minute
while its tab is in view, every ten seconds while a build is on its way. The
site asks GitHub for the pull request's head commit and, if that isn't the
preview's, for the workflow runs of that commit; each answer is kept 20
seconds (two minutes without `GH_TOKEN`: GitHub allows a site with no token 60
questions an hour, enough for about one open preview), and every open tab shares
them.

The bar says the same of **the site itself**, since a change to the preview
and review tools is only there once this repo's main has been deployed, and a
tab opened before a deploy still runs the older scripts:

| In the bar | Means |
|---|---|
| Site `abc1234` ✓ | the site runs the latest commit of its main |
| Site `abc1234` · deploying `def5678` | a newer commit was merged in the last ten minutes: Heroku is building and releasing it |
| Site `abc1234` · behind main by 2 | main has had newer commits for longer than that and the site doesn't run them: the release failed (its tests gate it), or nothing deploys main here |
| Site updated to `def5678`, **Reload** | the site was deployed after the page in this tab was loaded |
| Site `abc1234` · not a build of main | a branch, or a commit GitHub doesn't have (a checkout on your own machine) |
| Site `abc1234` · couldn't check main | GitHub didn't say where main is; hovering says how (`GitHub answered 403`, say) |

The site's commit is the one in the home page's footer (`build_info.py`), and
main's is asked of GitHub in the same status call (`site_status`) and kept a
minute (15 minutes without `GH_TOKEN`, when GitHub's 60 questions an hour are
for the pull requests). The repository is public, so if GitHub refuses the
site's token there (one made for the content repo only), the question is asked
again without it.

If the API still won't say (from Heroku's shared addresses a question without
a token is usually answered 429), main is asked of git instead: the list of
branches a fetch begins with (`<repo>.git/info/refs`, `_main_by_git`), which
needs no token and isn't counted against the API's allowance. That tells "up
to date" from not. How far behind and since when are then unknown, and
"deploying" is the first ten minutes after the site first saw that commit of
main. The status API's `site.api` says how the API failed. With neither, the
bar names the running commit alone ("couldn't check main"), and after a
question that got no answer GitHub isn't asked again for that long.

The chevron at the bar's right folds it to a thin strip, which keeps "Preview
of PR #N, not the live site" and the status in a few words; a click on the
strip opens it. Folded or not is remembered in the browser. Folded, the site
is only mentioned when it isn't running main's latest.

A preview's pages are sent with `Cache-Control: no-cache` (`fresh` in
`urls.py`), unlike the site's own, which a browser keeps five minutes: Reload
must show the build the bar says is there.

## Comments and suggested edits

A reviewer can comment on any part of a preview page, or suggest an edit to it,
and the result lands on the pull request as a GitHub review. A suggestion is a
```` ```suggestion ```` block, which the PR's author applies with **Commit
suggestion**; the PR's existing review comments show up on the preview, under
the paragraphs they are about.

On a preview page (`static/previews/js/review.js`):

- **Hover** any paragraph, list, heading or code block: it is tinted, and
  **Comment** / **Edit** appear at its top right. **Select text** to
  comment on just that (the selection goes in as a quote).
- **Edit** turns the block into an editor, in place and at its full height
  (`static/previews/js/editor.js`). It holds the *master file's* text for that
  block (markdown, or Python for a code cell), not the rendered HTML, coloured
  as code is on the page. The lines the PR changes are tinted; what you change
  is marked more strongly as you type: your lines in green with the changed
  characters darker, and a red bar with a count where you removed lines (click
  it, or a changed line's number, to see what was there and put it back). The
  **Changes** tab lists only what you changed. A chip says whether the edit can
  be a one-click suggestion: GitHub only allows those (and line comments) on
  lines in the PR's diff.
- **Undo the PR's change**, in the editor's header when the pull request
  changes lines of the block, fills the editor with the block as it was before
  the pull request. It is then an edit of yours like any other: change it
  further, add it to the review, and it is posted as a suggestion. The site
  reads the old text back from GitHub's diff of the file
  (`review.before_the_pr`): lines the PR added go, lines it removed come back,
  including ones it removed from right above or below the block. A block the
  PR adds has nothing before it, so undoing it empties the editor (the edit
  then removes the block). A change the PR made to the block and its neighbour
  in one go can't be undone for one of them, and the button says so.
- Emptying the editor is an edit too: it removes the block. The block stays on
  the page, struck out, and it is posted as a suggestion with nothing in it
  (GitHub then removes the lines it is on).
- A saved edit stands in for its block: prose as it will read, a code cell as
  its source, each with your changes marked. With "Show my edits on the page"
  off (the Review panel), the block stays and the edit's card shows the whole
  of the block's source instead, in a box that drags taller or shorter by its
  corner.
- What you write is kept in this browser (localStorage, per PR) and shown
  inline as **Pending** (so is what is still in an open box when you leave the
  page), until you submit it from the **Review** button at the
  bottom: that opens a confirmation page on the main site, then GitHub sign-in,
  then posts. The PR's comments are shown under the blocks they're on.
- The confirmation page draws the maths in a change, as it will look, with a
  tick box, **Show maths as typed**, for the text itself
  (`static/previews/js/maths.js`). A changed line with its own `$...$` is drawn
  where it is. A change inside display maths that takes several lines (`$$` on
  lines of their own) has no `$` on the changed line, so `review.display` gives
  the page the whole formula as it was and as it will be, and those are drawn in
  place of its lines. Only changes to prose are drawn (a `$` in a code cell
  isn't maths, and the diff of a commit, which is of whole files, has none
  drawn); the rest of the page stays text. The renderer is KaTeX 0.16.9, the version the site's other
  pages load from a CDN, kept in `static/previews/vendor/katex-0.16.9/` so that
  the pages which sign in to GitHub run nothing from another site. Its two
  files are the ones in the npm package (checked against the registry's hash),
  and a test pins them to the hashes KaTeX publishes. To move to another
  version: put its `katex.min.js`, `contrib/auto-render.min.js` and `LICENSE`
  in a folder named for it, and change the folder's name in
  `templates/previews/maths.html` and the hashes in the test.
- The confirmation page has **Copy my edits**: the review as the preview
  sent it, as text, to keep or to paste into **Restore…** on a preview (in
  another browser, or at another address of the site). Each card there, and
  each pending card on a preview, has a **Copy** for that one edit. The text is
  JSON, `{"items": [...], "summary": "..."}`; an item has `kind` (`suggestion`
  or `comment`), `path` and `start`/`end` (the block's lines in the preview's
  master file), `hash` and `original` (the block's lines when the edit was
  made, to find it again after the PR moves), `under` (the heading above it, if
  the file has copies of the block), `replacement` (an edit's text; empty
  removes the block), `body`, `quote`, `line` (the whole line the quote begins
  on), `id` and `cellType`. Restore… adds the items whose `id` the draft
  doesn't have yet, and the overall comment.
- A review is of the whole pull request, so the Review panel lists its
  comments and edits on every page of the preview. One that is on this page
  is scrolled to when clicked. One that is on another page is marked ↗, and a
  click goes to that page, to the edit itself: the site says which page and
  block it belongs to (`/api/review/where/`, `preview.page_of`, read from the
  pages' source maps), and the page it opens scrolls to the card named in its
  address (`#rv-item=<id>`, `arrive` in review.js). The block is looked for by
  its hash and text, so a push to the pull request doesn't lose it: unchanged
  wherever it moved to, or else the block most like it, or else the nearest to
  its old lines. Its card is always shown there, to settle a conflict on.
- **Download as .patch**, in the Review panel and on the confirmation page,
  gives the review's edits as a patch file against the pull request's head
  (`review.patch`): apply it on the PR's branch with `git apply`. It holds
  edits only (a comment isn't a change to a file), and it applies to the
  commit it names in its first line. An edit is found in the file by its own
  lines and the unchanged ones around them, as many as it takes to tell them
  from other copies of the same text (`plan_edit`): two exercises' difficulty
  boxes are the same six lines, and an edit to one is told from the other by
  the heading above it.
- In an edit shown as it will read, the words that changed are marked. A
  sentence that was rewritten is one stretch struck out and one added, not
  single words in turn: an unchanged stretch between two changes that is no
  longer than either joins them (`tidyDiff` in review.js).
- If the site can't post a review, the page that says so also shows what the
  preview sent, in a box with a **Copy** button (to put in a report of a
  fault), and a link back to the preview (unless the preview itself is gone).
  The draft is still in the browser. Once all of a review is posted, the link
  back takes it out of the draft (`#rv-posted=…`), except what you changed
  after you submitted it. After a commit it takes out what was committed or
  posted (`#rv-committed=…`), and the rest stays.

How a block finds its lines: next to each preview page the content repo
publishes the same page with a marker before every block (a paragraph, a list,
a code block, a dropdown), as `<page>.srcmap.md`. A marker is
`<!-- arena-src: <master>#L<a>-L<b> h=<hash> -->`, the exact master lines that
block came from and a hash of them, or `<!-- arena-src: generated -->` before a
block the converter made (page links, learning objectives, a solution
dropdown). It also publishes the master files (`preview.json`'s `source_maps`
and `masters`). The markers are HTML comments, so they survive rendering, and
review.js takes each marker and the elements up to the next one as one block:
no text matching.

Two checks keep that honest:

- **A preview shows the page, whatever the markers do.** `parse_subsections()`
  in `preview.py` renders the page as the PR makes it, and uses the marked
  copy's rendering of a subsection only if it is identical, markers aside. A
  marker that would change the rendering (the converter reads markdown with
  another parser than this site's) costs that subsection its comment tools,
  never its content.
- **A comment or edit goes on its block, not on line numbers.** A draft waits
  in the reviewer's browser, and the PR can be pushed to meanwhile. Each item
  carries its block's hash and text; `ReviewContext.anchor()` in `review.py`
  puts it where that block is now, and refuses to post if the block is gone
  (the preview shows it in red, to redo). An item on a block with copies in its
  file (two exercises' difficulty boxes) carries the heading above it too.

Those are the lines of the
PR *merged into main*; GitHub wants the PR head's, so `review.py` maps the two
by content (`_LineMap`). A comment goes on as few lines as it is about: a
suggestion on the lines its edit changes, a quote on the quoted lines. Lines
outside the PR's diff get a file-level comment that names them (with the
change as a diff, for a suggestion).

| Piece | Where |
|---|---|
| Source-map markers, master files in the preview | content repo: `master_file.py`, `check-master.yml`, `publish-pr-preview.sh` |
| `…/api/review/master/`, `…/source/`, `…/comments/` (preview origin, read-only, the site's `GH_TOKEN`) | `review.py` |
| `/review/pr-<N>/start/` → confirm page; `/review/<id>/authorize/` → GitHub; `/review/github/callback/` → post, or commit and post | `review.py`, `templates/previews/review_confirm.html`, `review_result.html`, `review_commit_result.html` |
| Markers left out when comparing with main | `strip_source_markers()` in `preview.py` |
| Split preview origin | `hosts.py` |

### A code edit, as the website will show it

An edit to prose is shown in place as it will read. An edit to a **code cell**
is shown as the master file's lines with the changes marked, because what such a
cell becomes on a page is not its text: the lines of an `# EXERCISE` block are
uncommented, a `# SOLUTION` goes to a dropdown, `# HIDE` and filters decide what
is on the page at all. That is the content repo's converter's to say.

So each code edit's card has **Show as on the website**. It runs the converter
itself on the master file with the edit in it, and shows the part of the page
that comes of the cell, rendered as any page is. **Show as a diff** switches
back; the choice is per edit, and kept when the edit is edited again. If the
converter can't build the cell (an `# EXERCISE` never closed, say), its own
message is shown instead, which is what the pull request's check would say after
a commit.

Where it runs is the reader's browser, not this site:

- `GET /pr-preview/pr-<N>/api/review/converter/` gives the page main's
  `infrastructure/core/conversion/*.py`, `main.py`, the page template, and the
  two lists (`config.yaml`, the preview's own if it has one, and
  `system_requirements.yaml`): about 230 KB, read as the site reads a page of
  main. The site executes none of it.
- `convert-worker.js`, a web worker, loads [Pyodide](https://pyodide.org)
  (Python built for browsers, from jsDelivr) with `pyyaml`, `tabulate` and
  `markdown-it-py` (the last two from PyPI), writes those files and the edited
  master file into its own in-memory disk, and runs `main.py --chapters=<day>`
  with the source map on, as the content repo's check does. Nothing is loaded
  until the view is first asked for: about five seconds then, one to two after.
- The page cuts out of the result the blocks whose markers are the cell's
  lines, and has the site render that markdown (`/api/review/render/`).

It is main's converter: a pull request that changes the converter itself is
shown with main's. A day that a pull request adds isn't in main's
`system_requirements.yaml`, so its cells can't be shown this way until it is.

### When the pull request changes under a pending edit

A draft can outlive the build it was made on: the author pushes, the preview is
rebuilt, and the reviewer comes back with edits still pending. Each edit knows
what its part's text was when it was made, so on the new build it is one of:

- **Pending, as before.** The part is unchanged, wherever it has moved to: the
  edit follows it.
- **In the PR now.** The pull request has the edit's text (it was committed, or
  the author made the same change). Nothing is left to post: it isn't sent with
  a review, and the panel offers to clear it.
- **Conflict: your edit still fits.** The author changed the part too, in
  another place. The card shows the edit as it would be on the new text, and one
  click ("Keep my edit on the new text") makes it an ordinary pending edit again.
- **Conflict: the same lines.** "Resolve…" opens the editor on the merge, with
  each conflict written as git writes one:

  ```
  <<<<<<< The pull request now
  the lines as the pull request has them
  =======
  the lines as your edit had them
  >>>>>>> Your edit
  ```

  The two sides are tinted apart, and on the conflict's first line are **Take
  the PR's**, **Take mine** and **Take both**. It is text like the rest: it can
  be rewritten by hand, and undo takes a choice back. Saving waits until no
  marker is left.
- **Conflict, to redo by hand.** No part of the page is enough like what the
  edit was made on (the author rewrote or removed it): the card gives the edit's
  text to copy from, as before.

The merge is `merge.js`, a three-way merge as git does one: whatever the edit
changed in the part's old text is applied to its new text, wherever the commit
didn't change the same lines. In prose, where a paragraph is one line, the same
is tried on words before giving up, and taken only if the two changes are at
least three words apart: two rewordings that touch are for a person to read.
Which part an edit's part has become is the block that shares at least half its
words with it (`placeItem` in `review.js`). A page has only its own subsection's
blocks, so when an edit's part isn't in the file as it was, or is there more than
once, the site is asked, which has them all (`preview.page_of`): an edit is never
put on a block of the page you are on because its own isn't there. Two blocks
with the same lines (exercises' difficulty boxes) are told apart by the heading
above them; if that was renamed, the edit goes to the nearer one as a conflict,
to confirm. Nothing a page works out about an edit this way is written to the
draft until the reviewer acts on it.

### Suggestions, or a commit

Off by default. Switched on (below), the confirmation page of a review with
edits asks what should happen to them:

- **Post them as suggestions**, as above. This is always what is chosen when
  the page opens.
- **Commit them directly**: one commit, by the reviewer, on the pull request's
  branch. Nobody reviews it first, and the page says so, with the branch and
  the pull request's author, the diff of each file against the branch *as it is
  now*, and the commit's message to change. What was typed under an edit ("Why
  (optional)") is in the message, since it isn't posted anywhere else.

Comments and the overall comment are posted either way.

A commit isn't possible, and the page says why, if the pull request comes from
a fork (the App is private, so it can only be installed on ARENA-education's own
repos), isn't open, or has the repo's default branch as its branch, and if the
text of an edit isn't in the branch's file (main wrote it, or it has changed) or
the edit is there already. An edit that couldn't be a suggestion either (to a
file the pull request doesn't change, or too long for one comment) isn't taken
here at all; *Download as .patch* takes it. Only `master_*.py` files under
`infrastructure/chapters` are ever written.

After the sign-in, with the reviewer's token (`_commit` in `review.py`): may
they push to the repo; is the pull request still open and on the same branch;
the edits are put in the branch's files as they are at that moment; the commit;
and then the comments. If the commit is refused, nothing is posted either, and
the page that says so can post the edits as suggestions instead. The branch is
only ever moved forward, never forced: if somebody pushed in between, it is
tried once more on top of their push. If GitHub doesn't answer the last step,
the site looks at the branch and says what is there. The same edits are never
committed twice.

**Switching it on**, all three:

1. Previews at an address of their own: `MAIN_SITE_URL` and `PREVIEW_SITE_URL`
   both set, on different hosts ([below](#the-preview-gets-its-own-origin)).
   Without that `REVIEW_COMMITS` does nothing, except on a developer's own
   machine (`DEBUG`, and not on Heroku).
2. The App's permission *Contents: Read and write*: ARENA-education → Settings
   → Developer settings → GitHub Apps → Edit → Permissions & events →
   Repository permissions. It counts once an owner of the organisation has
   accepted it: GitHub sends them an email. *Pull requests: Read and write*
   stays.
3. `REVIEW_COMMITS=1` in the config vars. To switch it off again, unset it, and
   take the permission away.

**What it changes for safety.** A token with *Contents* can do more, for the
moment it exists (it is revoked straight after, as below): push to any branch of
the content repo, merge a pull request, make or delete branches and releases,
each only where that reviewer may do it themselves. The site uses it for the one
commit alone. The choice is read only from the main site's own form, never from
what a preview sends, and what is committed is the plan the server made and
showed: of the browser's form, only the commit's message is used.

Whoever commits this way is the last to have pushed to the pull request: where
a branch's rules ask that the last push be approved by somebody else ("Require
approval of the most recent reviewable push"), their own approval doesn't count.

### Credentials: a GitHub App, used once per review

Posting is done **as the reviewer**, with a GitHub App's user-to-server token,
and nothing keeps that token:

1. The confirm page is on the main site; "Sign in with GitHub and post" sends
   the browser to GitHub with a random `state` and a PKCE challenge. The
   pending review is kept server-side (Django's file cache) for 15 minutes,
   tied to a cookie set by the confirm page.
2. The callback checks `state` and the cookie, exchanges the code for a token
   (the only use of the client secret), posts **one** review with `event:
   COMMENT` (it can't approve), then **removes the reviewer's authorization of
   the App** straight away (`DELETE /applications/{client_id}/grant`, which
   revokes the token and its refresh token; if that fails, the token alone)
   and drops it. Nothing goes in a database, a log or a browser. It then sends
   the browser on to `/review/done/<id>/`, so the address with GitHub's code in
   it is not the page that stays open.

Because the authorization is removed each time, **GitHub asks the reviewer
again for every review**. That is on purpose: a page that sends a reviewer's
browser to the confirm page (a hostile preview can; so could a script from
another site, if one ever ran on the main site) gets no further than GitHub's
own consent screen, which only the reviewer can click. If an authorization is
left standing all the same (say GitHub didn't answer when it was to be removed),
a commit still meets a page of GitHub's own first: the one to choose the account
on, which the site asks for (`prompt=select_account`).

The App needs only **Pull requests: Read and write**, installed on the
content repo only: no other permission, no webhook, no private key. A token
can do only what both the App and the reviewer may, so an outside reviewer
can still only comment. The most a token could ever do, if this site were
taken over while a reviewer signed in, is what that permission covers on that
one repo in that reviewer's name (comment, review, open or edit a pull
request) until it expires in 8 hours: not push or merge, and nothing in any
other repo. With [commits](#suggestions-or-a-commit) switched on the App has
*Contents* too, and a token could then also push and merge there, where that
reviewer may.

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
domain): another registrable domain, or the app's own `herokuapp.com`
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
     reviews; nothing else (Metadata: read is automatic), unless you also
     switch on commits ([above](#suggestions-or-a-commit)). Either way, a
     user's token can only do what that user could do themselves;
   - *Only on this account*. Create it, then **Generate a new client secret**.
     Don't generate a private key: nothing uses one.
   - **Install** it on ARENA-education, *Only select repositories*:
     `ARENA_materials`.
2. **Heroku config vars**: `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET`,
   `MAIN_SITE_URL=https://learn.arena.education`,
   `PREVIEW_SITE_URL=https://<app>-<12 characters>.herokuapp.com` (the
   *Web URL* that `heroku apps:info -a <app>` gives, or another domain added
   with `heroku domains:add`), and `DEBUG=0` if it isn't already.
3. The content repo's `SITE_URL` variable can stay the main site: its links to
   `/pr-preview/…` are redirected.

This moves the previews to another address, and drafts are kept by address:
reviewers should submit theirs first, or take them along (**Copy my edits**,
then **Restore…** there).

Without the App's credentials everything but posting works: the confirm page
says posting isn't set up.

## Auditing a pull request on your own machine

`git audit-pr <N>`, in a checkout of the content repo, checks the pull request
out and opens its preview from a copy of this site on your machine. There, the
preview's edits and your checkout's master files are the same thing:

- **Change a master file in your editor**, and within a second the page shows
  the change as a pending edit on the part it is in, as if you had made it on
  the page.
- **Edit a part on the page** ("Save to file"), and the master file in your
  checkout is changed: an unstaged change, as git sees it. **Revert** on an
  edit's card puts that part back as the pull request has it.
- **Comments** are kept in the browser, as on the live site: a file has nowhere
  to put one. Nothing is posted from an audit. To send your work to the pull
  request, commit and push the files; or use **Copy my edits**, then
  **Restore…** on the live preview, to post it as suggestions and comments.
  (**Restore…** in an audit does the reverse: it writes a draft copied from
  the live preview into your files.)

### Setting it up, once per machine

```sh
git clone https://github.com/ARENA-education/arena-heroku     # anywhere
arena-heroku/pages/previews/tools/audit-preview install-alias
```

That puts two aliases in your global git config, and notes where this site is
(`arena.website`). It needs `git`, the `gh` command signed in, Python 3, and a
full clone of the course (one made with `--depth 1` has only main:
`git remote set-branches origin '*' && git fetch --unshallow` completes it); the
first audit makes a virtualenv in the site's folder for the site's and the
converter's requirements (or set `ARENA_AUDIT_PYTHON` to a Python that has them).

```sh
cd ARENA_materials
git audit-pr 1217     # check it out, its changes unstaged; build its preview; start the site
#   http://127.0.0.1:8717/pr-preview/pr-1217/
git audit-pr 1283 --unsafe   # the same for a pull request that changes the build scripts, once you have read them
git audit-done        # stop the site; the branch is the pull request's again, your edits unstaged
```

`git audit-pr` moves the branch back to where the pull request left main, so that
everything the pull request changes shows as unstaged changes in your editor;
it notes the pull request's commit in `refs/audit/<branch>`, and `git audit-done`
puts the branch back on it. Your own edits are whatever the files change
*since that commit*, whether you made them on the page or in the editor.
`audit-preview` can also be run by itself in a checkout (`start`, `stop`,
`status`; `--help` lists the rest).

On a machine you reach over ssh, forward the port it prints (VS Code does when
you click the address).

### What is built, and where

Nothing is written to your checkout by the build. In `~/.cache/arena-audit`
(or `$ARENA_AUDIT_HOME`) the tool builds the pages of the days whose master
files the pull request changes, twice:

- from **main as it is now, with the pull request's files**: what the site will
  show once it is merged, and what the check on GitHub builds. A file that main
  has also changed since is merged (the list of days and their requirements,
  typically); a master file never is, it is the pull request's line for line,
  because your edits are measured against it;
- from **main with those master files as they were before the pull request**:
  what "diff vs main" compares against, so that it shows the pull request's
  changes and nothing main has done since.

Both are built with **main's build scripts** (`infrastructure/core`). If the
pull request changes those, the tool names the files and stops; when you have
read them, `git audit-pr <N> --unsafe` builds with the pull request's.

So a branch from before source maps existed can be audited without updating
it, and so can one that no longer merges cleanly into main's list of days. A
day that doesn't build is reported with the converter's error, and the others
are served. The preview is of one commit: after the pull request is pushed to,
`git audit-done` and `git audit-pr <N>` again (with
`git pull --rebase --autostash` in between if its branch was rebased).

### How a file's changes become edits

`audit.py` compares each master file in the checkout with the same file at the
pull request's commit, line by line, and reads the result against the source
map (which lines each part of a page came from):

- a change inside one part's lines is **that part's edit**, shown in its place
  on the page. Blank lines around a part count as its own, so a paragraph
  added under one, or removed together with the blank line below it, is an
  edit of that part;
- anything else (a cell's `# ! CELL TYPE` lines, a new cell, two parts
  rewritten in one go, a blank line taken out between two parts) is shown as
  the **file's own lines**, as a diff beside the nearest part. The page can
  revert such a change; to rewrite it, edit the file.

Two details follow from a file not recording *how* it was edited. A paragraph
added between two parts belongs to the one above it, wherever you typed it.
And saving a part on the page while the same part has changed in your editor
is refused, with your text kept in the box: the file is never overwritten with
something written against an older version of it.

### What the page can do to your machine

The site started for an audit listens on 127.0.0.1 only. Its pages can write
**the master files the preview is of, in the checkout being audited, and
nothing else**: not another file, not a master file that is a link to
somewhere else. A write needs a token that only this audit's pages are given,
and a request addressed to `127.0.0.1` or `localhost`, so a page of another
website open in the same browser can neither write nor read
(`AuditApiTests`). A preview does run the pull request's own HTML, and that
runs with the token; it is the HTML of a branch you have checked out, which has
already written those files. Whatever it did would show on the page as a
pending edit, and in `git diff`.

None of this exists on the live site: without `ARENA_AUDIT` in the environment
there is no audit, and on Heroku (where `DYNO` is set) there is none whatever
the environment says.

## Configuration

Previews themselves need nothing in production: they are read from the
`pr-preview` branch of the repo that `GH_OWNER` / `GH_REPO` already name.
Comments need the GitHub App, above.

| Env var | Default | |
|---|---|---|
| `PR_PREVIEW_BRANCH` | `pr-preview` | branch of the content repo holding previews |
| `PR_PREVIEW_RAW_BASE` | *(unset)* | full base URL to read previews from instead, e.g. a local server |
| `PR_PREVIEW_DIR` | *(unset)* | a directory on this machine to read previews from instead (laid out as the branch is); set by `tools/audit-preview` |
| `ARENA_AUDIT` | *(unset)* | the audit being served on this machine (a JSON file written by `tools/audit-preview`); ignored on Heroku |
| `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET` | *(unset)* | the review GitHub App; posting is off without them |
| `MAIN_SITE_URL`, `PREVIEW_SITE_URL` | *(unset)* | the two origins; unset, one origin serves both (development only) |
| `REVIEW_COMMITS` | *(unset)* | `1` lets reviewers commit their edits to the PR's branch ([what it needs](#suggestions-or-a-commit)); off, edits go only into reviews, as suggestions |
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

### What was attacked, and what holds

From an audit of the review tool (`tests/test_hardening.py` and
`tests/test_commit.py` keep each of these shut):

| Attack | What stops it |
|---|---|
| A preview page's script posts as the reviewer | Previews are another origin: it can't read or frame the confirm page, and the sign-in form needs the main site's CSRF token and a same-origin request. It can send the browser to the confirm page; nothing is posted without the reviewer clicking there and then on GitHub's consent screen |
| Someone else's review id, or their callback link | A review is tied to the browser that started it by a `__Host-` cookie; `state` and PKCE tie the callback to it; each is used once |
| A draft with script, a `javascript:` back link | Everything on the confirm page is escaped; the back link must be a preview address |
| An edit with invisible or text-reordering characters | Written out on the confirm page (`⟦U+202E RIGHT-TO-LEFT OVERRIDE⟧`), with a warning |
| A draft from before the PR's last push | Placed by its block's hash and text, or refused (above) |
| A path like `infrastructure/chapters/../../…` | A master's path can't contain `.` or `..` folders, and must be one the preview lists |
| A PR branch named `main#x` (with commits on) | The branch's name is quoted in every URL |
| A preview that asks for a commit, or changes what is committed (with commits on) | The choice, like the sign-in, is in the main site's own form, and always starts at suggestions; no address (`#…`) can put the keyboard on it; the files, the edits and the branch come from what the server stored when it showed them |
| Flooding "Submit", or slow markdown to the render API | Each address gets 60 submits in 10 minutes and 10 seconds of rendering a minute (in each worker) |
| A GitHub comment whose code block the site would draw as a diagram and run | Comments' code blocks are never given to the diagram renderer |
| Scripts from other sites on the sign-in pages | The confirm and result pages load none: no analytics, no diagram renderer, and the maths in a change is drawn by a copy of KaTeX that is part of the site (below). A test checks that every script there is the site's own |

What is left, knowingly: a preview page can change the draft kept in the
reviewer's browser (it is the same origin), so the confirm page is where a
reviewer sees what they are about to post; previews are only published for
authors the content repo trusts. The limits are per worker and in memory. The
main site's other pages still load scripts from other sites.

## Known limitations

- **One element, one block.** A dropdown or a table is a single block however
  long it is; a solution dropdown, whose source is a code cell, gets no tools.
  A PR that is pushed between opening the confirm page and posting can make
  GitHub refuse a comment whose lines moved: the result page says which.
- **GitHub's answer isn't always what it did.** It ends a request it has
  worked on for ten seconds with 502 "Server Error", and a review of many
  comments on a long diff takes it longer: the review is posted all the same.
  So after a server error, or no answer, the site looks at the pull request
  for the comments it sent (for up to about ten seconds) and reports what is
  there: posted, or "GitHub didn't confirm your review", with how many of the
  comments are there and a link to look (`_see_what_was_posted`). And before
  posting anything it reads the pull request's comments of the last month, and
  leaves out those it already has (the same file and text, on the same lines
  or where a push has moved them, `_on_the_pr`; a comment on the whole file
  names its lines in its text): a review submitted twice is posted once, and a
  second submit after a partial failure posts only what is missing. The whole
  of it is kept inside the 30 seconds Heroku gives a request (`POSTING_FOR`).
- **A very long change.** GitHub's API lists a changed file without its lines
  when it, or the whole change, is long (3,000 changed lines were too many),
  but it takes comments and suggestions on them all the same. The lines then
  come from the change's `.diff` (`ReviewContext.files`).
- **One unfinished review each.** GitHub keeps one unsubmitted review for each
  person on a pull request, and takes no other comment from them until it is
  submitted or discarded. A reviewer who started one on GitHub itself ("Start
  a review") and left it gets "You have an unfinished review" here, with a
  link to finish it there; their draft stays in the browser to post after.
- **Pending reviews live in one web dyno's file cache**, so with more than one
  dyno the GitHub redirect can land on another and find nothing ("expired").
  Move `CACHES` to Redis or Postgres before scaling out.
- **In the diff view**, comment cards sit in the PR's column and take part in
  its alignment spacers, so the columns can drift a little.

- **A PR's own `config.yaml` is used only if it changes it.** Then the preview
  takes its chapters and days from the PR's copy (`chapters()` in `preview.py`),
  so a new day or a new chapter has its pages; a copy that can't be parsed
  falls back to main's list. Header images and the system-requirements table
  are main's either way.
- **Only the pages and the Colab links.** The right sidebar's download /
  copy-context / chat features read `/api/raw/…`, i.e. main's files, even
  inside a preview.
- **Freshness.** Previews are read at the commit the `pr-preview` branch is at,
  which GitHub is asked for at most every 20 seconds (`_published()` in
  `preview.py`), so a new build is here within half a minute of being
  published, all its files together, and a preview that the content repo
  removed (PR closed, or no changed page left) is a 404 as soon. Without
  `GH_TOKEN`, or while GitHub's API doesn't answer, they are read by the
  branch's name: raw.githubusercontent.com keeps each file for about five
  minutes, so a new build can take that long, and a page can be older than the
  commit the banner names. Each process also keeps what it fetched
  (`pages/github_cache.py`) and revalidates it at most once a minute; fetch
  errors other than a 404 (GitHub down, rate limited) keep serving the last
  copy.
- **Blocks are matched by content**, so inserting an exercise mid-section shows
  later renumbered headings as edited (true, but noisy). A solution with a
  removed sentence opens on the left only.
- **Alignment is measured, not computed**, and measured again whenever a column
  changes height (a late image, an opened solution, a comment box), 0.1 s later.
