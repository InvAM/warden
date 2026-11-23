#!/usr/bin/env bash
# Pulls main, rebuilds backend + frontend, migrates and restarts. Run on the QA host as root or admin:
#   bash /var/www/html/warden/deploy/qa/update.sh
set -euo pipefail

APP_DIR="${APP_DIR:-/var/www/html/warden}"
# The services run as this user (warden-web/warden-worker: User=admin), so the checkout belongs to it.
DEPLOY_USER="${DEPLOY_USER:-admin}"
# Deploy key (ssh alias) or HTTPS with the credentials of an account that can read the repo.
EXPECTED_REMOTES=("git@github-warden:Pattern-pe/warden.git" "https://github.com/Pattern-pe/warden.git")
BRANCH="main"

# As root: git, npm or pip run as root leave root-owned files that the next deploy (and the services)
# cannot replace. Give them back to the deploy user, then run the deploy itself as that user.
if [ "$(id -u)" -eq 0 ]; then
  find "$APP_DIR" \! -user "$DEPLOY_USER" -exec chown -h "$DEPLOY_USER": {} +
  exec sudo -iu "$DEPLOY_USER" env APP_DIR="$APP_DIR" DEPLOY_USER="$DEPLOY_USER" bash "$(readlink -f "$0")"
fi

export PATH="/home/$DEPLOY_USER/.nvm/versions/node/v22.22.2/bin:$PATH"

cd "$APP_DIR"
remote="$(git remote get-url origin)"
if [[ ! " ${EXPECTED_REMOTES[*]} " =~ " $remote " ]]; then
  echo "origin is '$remote', expected one of: ${EXPECTED_REMOTES[*]}. Aborting." >&2
  exit 1
fi
# A previous run that hit a permission error can leave tracked files missing on disk (git moved to the
# new commit but could not write them). Bring those back; any other local change still aborts.
if [ -n "$(git ls-files --deleted)" ] && [ -z "$(git diff --name-only --diff-filter=d HEAD)" ]; then
  echo "Restoring $(git ls-files --deleted | wc -l) tracked files missing on disk."
  git ls-files --deleted -z | xargs -0 git restore --
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "Local changes in $APP_DIR (git status). Aborting." >&2
  exit 1
fi
git fetch origin "$BRANCH"
git checkout -q "$BRANCH"
git merge --ff-only "origin/$BRANCH"
echo "Deploying $(git log --oneline -1)"

cd "$APP_DIR/frontend"
npm ci --no-audit --no-fund
npm run build

cd "$APP_DIR/backend"
venv/bin/pip install -q -r requirements.txt
set -a; . ./.env; set +a
venv/bin/python manage.py migrate --noinput
venv/bin/python manage.py collectstatic --noinput >/dev/null

sudo systemctl restart warden-web warden-worker
sleep 2
systemctl --no-pager --lines=3 status warden-web warden-worker
curl -fsS http://127.0.0.1:8791/api/auth/config && echo
