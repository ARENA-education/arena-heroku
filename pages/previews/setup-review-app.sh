#!/usr/bin/env bash
# Create the GitHub App that posts PR-preview reviews (README.md in this folder), with the least it needs, and give the
# website its credentials. Run it once, as an owner of the GitHub org, with `gh` signed in and the Heroku CLI:
#
#   pages/previews/setup-review-app.sh <heroku-app>
#
# What the App can do: "Pull requests: read and write", on ARENA_materials only (you pick that repo when installing).
# That covers what the site does with a reviewer's token: post one review, with its line and file comments. It has
# no other permission, no webhook, and no events. The site never stores a reviewer's token: it is used for that one
# review and revoked straight after.
#
# GitHub doesn't let a script create an App outright: you click "Create" on GitHub (the settings are filled in from
# the manifest below), then "Install". Everything else is done here.
set -euo pipefail

ORG=ARENA-education
REPO=ARENA_materials
SITE=https://learn.arena.education
NAME="ARENA preview reviews"
HEROKU_APP=${1:?usage: $0 <heroku-app>}

for tool in gh heroku python3; do
  command -v "$tool" > /dev/null || { echo "This needs $tool." >&2; exit 1; }
done
if [ "$(gh api "user/memberships/orgs/$ORG" --jq .role 2> /dev/null)" != admin ]; then
  echo "Only an owner of $ORG can create its GitHub Apps (gh is signed in as $(gh api user --jq .login))." >&2
  exit 1
fi
# Previews get their own origin, the app's Heroku address, so a PR author's HTML never runs where sign-in happens
PREVIEW=$(heroku apps:info -a "$HEROKU_APP" --json | python3 -c 'import json, sys; print(json.load(sys.stdin)["app"]["web_url"].rstrip("/"))')
echo "Main site: $SITE"
echo "Previews:  $PREVIEW"

open_url() { python3 -m webbrowser -t "$1" > /dev/null 2>&1 || true; echo "  $1"; }

# 1. Create the App. A page with the manifest, which posts it to GitHub when you click its button.
STATE=$(python3 -c 'import secrets; print(secrets.token_urlsafe(16))')
PAGE="$(mktemp -d)/create-github-app.html"
python3 - "$PAGE" "$ORG" "$SITE" "$NAME" "$STATE" << 'PY'
import html, json, sys
page, org, site, name, state = sys.argv[1:]
manifest = {
    "name": name,
    "url": f"{site}/dev/",
    "description": "Posts the review you write on a PR preview of the ARENA course to the pull request, as you.",
    "public": False,
    "callback_urls": [f"{site}/review/github/callback/"],
    "redirect_url": f"{site}/",  # where GitHub sends you after "Create": its address holds the code to paste back
    "request_oauth_on_install": False,
    "setup_on_update": False,
    "hook_attributes": {"url": f"{site}/", "active": False},
    "default_events": [],
    "default_permissions": {"pull_requests": "write"},
}
action = f"https://github.com/organizations/{org}/settings/apps/new?state={state}"
open(page, "w").write(f"""<!doctype html><meta charset="utf-8"><title>Create the GitHub App</title>
<body style="font: 16px system-ui; max-width: 40em; margin: 3em auto">
<h1>Create “{html.escape(name)}”</h1>
<p>GitHub will show the App's settings, filled in: permission <b>Pull requests: read and write</b>, no webhook.
Click <b>Create GitHub App</b> there.</p>
<form method="post" action="{html.escape(action)}">
<input type="hidden" name="manifest" value="{html.escape(json.dumps(manifest))}">
<button style="font-size: 1.1em; padding: .5em 1em">Continue to GitHub</button>
</form>""")
PY
echo
echo "1. Opening a page in your browser: click 'Continue to GitHub', then 'Create GitHub App'."
open_url "file://$PAGE"
echo "   GitHub then sends you to $SITE/?code=…"
# The App exists on GitHub from here on, so a wrong paste is asked for again rather than giving up
CODE=""
for attempt in 1 2 3 4 5; do
  read -r -p "   Paste that address here: " BACK || break
  CODE=$(python3 -c 'import sys, urllib.parse as u; q = u.parse_qs(u.urlsplit(sys.argv[1]).query); print(q.get("code", [sys.argv[1]])[0] if q.get("state", [sys.argv[2]])[0] == sys.argv[2] else "")' "$BACK" "$STATE")
  [[ "$CODE" =~ ^[A-Za-z0-9_-]+$ ]] && break
  CODE=""
  echo "   That isn't the address GitHub sent you to after 'Create GitHub App' (it has ?code=... in it). Try again."
done
if [ -z "$CODE" ]; then
  echo "No code, so the site has no credentials for the App. If you created it, delete it (its page on GitHub ->" >&2
  echo "Advanced -> Delete GitHub App) and run this again." >&2
  exit 1
fi

# 2. Exchange the code for the App's credentials (once, within an hour). GitHub also makes a private key for every
# App made this way; nothing here uses one, so it is never written anywhere.
if ! CREDS=$(gh api -X POST "app-manifests/$CODE/conversions"); then
  echo "GitHub didn't accept that code (it works once, for an hour). Delete the App (its page on GitHub -> Advanced ->" >&2
  echo "Delete GitHub App) and run this again." >&2
  exit 1
fi
field() { python3 -c 'import json, sys; print(json.loads(sys.stdin.read())[sys.argv[1]])' "$1" <<< "$CREDS"; }
SLUG=$(field slug)
CLIENT_ID=$(field client_id)
CLIENT_SECRET=$(field client_secret)
echo "   Created https://github.com/apps/$SLUG (client id $CLIENT_ID)."

# 3. The website's settings. Setting them restarts the app. The client secret isn't printed.
heroku config:set -a "$HEROKU_APP" \
  GITHUB_APP_CLIENT_ID="$CLIENT_ID" GITHUB_APP_CLIENT_SECRET="$CLIENT_SECRET" \
  MAIN_SITE_URL="$SITE" PREVIEW_SITE_URL="$PREVIEW" > /dev/null
unset CLIENT_SECRET CREDS
echo "2. Set GITHUB_APP_CLIENT_ID, GITHUB_APP_CLIENT_SECRET, MAIN_SITE_URL and PREVIEW_SITE_URL on $HEROKU_APP."

# 4. Install it on the one repo
echo
echo "3. Install it: choose '$ORG', then 'Only select repositories' -> $REPO, then 'Install'."
open_url "https://github.com/apps/$SLUG/installations/new"
read -r -p "   Press Enter when it's installed. " _
INSTALL=$(gh api "orgs/$ORG/installations" --jq ".installations[] | select(.app_slug == \"$SLUG\") | [.repository_selection, (.permissions | to_entries | map(\"\(.key):\(.value)\") | sort | join(\",\"))] | @tsv")
if [ -z "$INSTALL" ]; then
  echo "   It isn't installed on $ORG yet: install it from the link above (the site works, but posting will fail)." >&2
  exit 1
fi
read -r SELECTION PERMISSIONS <<< "$INSTALL"
echo "   Installed: repositories '$SELECTION', permissions $PERMISSIONS."
[ "$SELECTION" = selected ] || echo "   Warning: it's on all of $ORG's repositories. Change that to $REPO only, in the App's installation settings." >&2
echo
echo "Done. Reviewers can post comments and suggestions. To let them commit too: \"Suggestions, or a commit\" in the README."
