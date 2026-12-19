# Reviewing a PR on its preview

[← Contribute](/dev/)

Every pull request that changes a page of this site gets a preview of the pages it changes, at `learn.arena.education/pr-preview/pr-<N>/`. A bot comments the link on the PR. On the preview you can comment on any part of a page, or suggest an edit to it, and post them to the PR as one GitHub review under your own name.

---

## Commenting

Hover over any paragraph, list, heading or code block: it's highlighted, and **Comment** and **Suggest edit** appear at its top right. To comment on just some words, select them and click the **Comment** bubble that appears; your selection is quoted in the comment.

Comments already on the PR show up under the parts of the page they're about, with a link to reply on GitHub.

---

## Suggesting an edit

**Suggest edit** opens the master file's text for that part of the page (markdown, or Python for a code block), not the rendered page. Edit it as it should read. As you type, a label says how the edit will land on the PR:

- **One-click suggestion**: the lines you changed are ones the PR changes too, so the author can apply your edit with GitHub's *Commit suggestion* button.
- **Outside the PR's diff**: GitHub only allows suggestions on lines a PR changes, so your edit is posted as a comment showing the change, for the author to make by hand.

---

## Submitting your review

What you write stays in your browser, as *Pending*, while you read on, across all the pages of the preview. When you're done, open **Review** at the bottom of the page, add an overall comment if you like, and click **Submit review…**.

That opens a page on the main site listing exactly what will be posted. Click **Sign in with GitHub and post**, and the review is posted to the PR as you. The first time, GitHub asks you to let *ARENA preview reviews* comment on pull requests for you; that permission is used for this one review and revoked straight after.

---

## Good to know

- Previews for ARENA members' PRs are published automatically. Other contributors' PRs get one once a maintainer adds the `preview` label.
- Previews are served from a separate address from the main site, because they show content nobody has reviewed yet.
- If the PR gets new commits after you open the preview, reload it before you submit: a comment on lines that have since moved can be refused. The page after posting says which ones were.
