# Contribute

Fixes for typos and bugs, and new material, are very welcome. The course lives in [ARENA_materials](https://github.com/ARENA-education/ARENA_materials) on GitHub, and this website in [arena-heroku](https://github.com/ARENA-education/arena-heroku).

---

## Where to make a change

Edit the **master Python file** for the day, not the notebooks or the pages of this site. Each day has one, in `infrastructure/chapters/<chapter>/`: to change 2.1 (Intro to RL), for example, edit just `infrastructure/chapters/chapter2_rl/master_2_1.py`. Everything else (both Colabs, the page on this site and `solutions.py`) is generated from it once your PR is merged, so you don't need to touch those files.

If you're not sure what to edit, post in the `#errata` channel on [Slack](https://arena-education.github.io/ARENA_img/slack.html), or make your PR on the generated files (e.g. `solutions.py` or a page's markdown) and we'll carry it over to the master file.

How a master file is laid out (exercise and solution blocks, filters, tags) is described in [infrastructure/core/README.md](https://github.com/ARENA-education/ARENA_materials/blob/main/infrastructure/core/README.md).

---

## Developer setup

To work on the course itself, run the developer install after the normal one (it adds to the `.venv` that `install_uv.sh` creates, and stops if there isn't one):

```bash
./install_uv.sh --platform local   # if you haven't already
./install_dev.sh
```

`install_dev.sh` clones this website's code ([arena-heroku](https://github.com/ARENA-education/arena-heroku)) into the gitignored `infrastructure/website/` folder, and installs the packages it needs, plus `ruff`, into `.venv`. Then, with `.venv` activated:

```bash
# regenerate a section's pages, notebooks and solutions from its master file
cd infrastructure/core && python main.py --chapters=0.1

# serve your checkout at http://127.0.0.1:8000/ (run from anywhere in the repo)
infrastructure/core/scripts/preview_site.sh
```

The local preview reads the pages from your checkout rather than from GitHub, so regenerate them from the master file first; edits show up on reload. To change the website itself, open a PR on [arena-heroku](https://github.com/ARENA-education/arena-heroku).

---

## Opening a pull request

When you open a PR that changes a master file:

- **Checks run.** "Check master builds" regenerates the sections you changed, to make sure they still build.
- **A preview appears.** A bot comments a link to the pages you changed, rendered on this site, with a *diff vs main* view. Previews for ARENA members are published automatically; for other contributors, once a maintainer adds the `preview` label.
- **Reviewers comment on the preview.** They can comment on any part of a page, or suggest an edit, and it lands on your PR as a GitHub review: see [Reviewing a PR on its preview](/dev/pr-previews/).
