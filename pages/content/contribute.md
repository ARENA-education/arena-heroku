# Contribute

Fixes for typos and bugs, and new material, are very welcome. The course lives in [ARENA_materials](https://github.com/ARENA-education/ARENA_materials) on GitHub, and this website in [arena-heroku](https://github.com/ARENA-education/arena-heroku).

---

## Where to make a change

Edit the **master Python file** for the day, not the notebooks or the pages of this site. Each day has one, in `infrastructure/chapters/<chapter>/` or one of its `section_*` folders: to change 2.1 (Intro to RL), for example, edit just `infrastructure/chapters/chapter2_rl/master_2_1.py`. Everything else (both Colabs, the page on this site and `solutions.py`) is generated from it once your PR is merged, so you don't need to touch those files.

If you're not sure what to edit, post in the `#errata` channel on [Slack](https://arena-education.github.io/ARENA_img/slack.html), or make your PR on the generated files (e.g. `solutions.py` or a page's markdown) and we'll carry it over to the master file.

How a master file is laid out (exercise and solution blocks, filters, tags) is described in [infrastructure/core/README.md](https://github.com/ARENA-education/ARENA_materials/blob/main/infrastructure/core/README.md).

---

## Developer setup

To work on the course itself, run the developer install after the normal one (it adds to the `.venv` that `install_uv.sh` creates, and stops if there isn't one):

```bash
./install_uv.sh --platform local   # if you haven't already
./install_dev.sh
```

`install_dev.sh` clones this website's code ([arena-heroku](https://github.com/ARENA-education/arena-heroku)) into the gitignored `infrastructure/website/` folder, and installs the packages it needs, plus `ruff`, into `.venv`. Then, with `.venv` activated, in the repo's top folder:

```bash
# regenerate a section's pages, notebooks and solutions from its master file
python infrastructure/core/main.py --chapters=0.1

# serve your checkout at http://127.0.0.1:8000/
infrastructure/core/scripts/preview_site.sh
```

The local preview reads the pages from your checkout rather than from GitHub, so regenerate them from the master file first; edits show up on reload. To change the website itself, open a PR on [arena-heroku](https://github.com/ARENA-education/arena-heroku).

---

## Opening a pull request

When you open a PR that changes a master file:

- **Checks run.** "Check master builds" regenerates the sections you changed, to make sure they still build.
- **A preview appears.** A bot comments a link to the pages you changed, rendered on this site, with a *diff vs main* view. Previews for this repo's collaborators are published automatically; for other contributors, once a maintainer adds the `preview` label.
- **Reviewers comment on the preview.** They can comment on any part of a page, or suggest an edit, and it lands on your PR as a GitHub review: see [Reviewing a PR on its preview](#reviewing-a-pr-on-its-preview), below.

---

## Reviewing a PR on its preview

The bot's link opens the PR's preview, at `learn.arena.education/pr-preview/pr-<N>/`. There you can comment on any part of a page, or suggest an edit to it, and post them to the PR as one GitHub review under your own name.

**Commenting.** Hover over any paragraph, list, heading or code block: it's highlighted, and **Comment** and **Edit** appear at its top right. To comment on just some words, select them and click the **Comment** bubble that appears. Comments already on the PR show up under the parts of the page they're about.

![A paragraph on a PR preview, highlighted on hover with Comment and Edit buttons, and a comment thread from the PR beneath it](/static/images/dev/review-hover.png)

**Suggesting an edit.** **Edit** turns that part of the page into an editor holding the master file's text for it (markdown, or Python for a code block), not the rendered page. The lines the PR changes are tinted, and what you change is marked in a stronger green as you type. Change the text to how it should read, and click **Add to review**. Your edit shows in place on the page, with a tickbox to see it highlighted against the original. A label says how it will land on the PR: as a **one-click suggestion**, which the author applies with GitHub's *Commit suggestion* button, if the lines you changed are ones the PR changes too; otherwise as a comment showing your change, since GitHub only allows suggestions on a PR's own changes.

![A code block being edited in place: the lines the PR changes are tinted, the reviewer's change is a stronger green, and a label says "One-click suggestion"](/static/images/dev/review-suggest.png)

**Submitting.** What you write stays in your browser as *Pending*, across all the pages of the preview. When you're done, open **Review** at the bottom of the page and click **Submit review…**. A page on the main site lists exactly what will be posted; click **Sign in with GitHub and post**. GitHub asks you to let *ARENA preview reviews* comment on pull requests for you: click **Authorize**. That permission is used for this one review and removed straight after, so GitHub asks each time.

![The confirmation page, showing one suggestion as a before-and-after diff and a "Sign in with GitHub and post" button](/static/images/dev/review-confirm.png)

If the PR gets new commits after you open the preview, reload it before you submit: a comment on lines that have since moved can be refused, and the page after posting says which.
