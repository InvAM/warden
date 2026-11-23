#!/usr/bin/env bash
# Drives the real `@sentry/cli` binary (2.x and 3.x, pinned) against a throw-away Warden server and prints a
# PASS/FAIL table of the commands Warden supports. Needs Node/npm and the backend virtualenv.
#
#   cd backend && bash scripts/check_sentry_cli.sh            # both CLI versions
#   CLI_VERSIONS="3.8.0" bash scripts/check_sentry_cli.sh     # only one
#
# The binaries come from the dev-only package in scripts/sentry-cli (exact versions + package-lock.json), installed
# with `npm ci --ignore-scripts`: the npm registry is the only network access; the platform binary ships as an npm
# optional dependency, so nothing is downloaded from Sentry's CDN, and the CLI's update check is disabled.
#
# It starts `manage.py runserver` on $PORT (default 8012) with a temporary SQLite database and files directory
# under scripts/.sentry-cli/run (gitignored), creates an organization, projects and tokens, and checks the
# results server-side (e.g. that a minified event is resolved with the uploaded source maps).
set -uo pipefail

cd "$(dirname "$0")/.."
BACKEND=$(pwd)
PORT=${PORT:-8012}
URL="http://127.0.0.1:${PORT}"
CLI_VERSIONS=${CLI_VERSIONS:-"2.58.6 3.8.0"}
SCRATCH="$BACKEND/scripts/.sentry-cli"
RUN="$SCRATCH/run"
PKG="$BACKEND/scripts/sentry-cli"
# Never talk to sentry.io: no update check, no CDN download on install.
export SENTRY_DISABLE_UPDATE_CHECK=true SENTRYCLI_SKIP_DOWNLOAD=1
if [ -x "$BACKEND/.venv/Scripts/python.exe" ]; then PY="$BACKEND/.venv/Scripts/python.exe"; else PY="$BACKEND/.venv/bin/python"; fi

rm -rf "$RUN"
mkdir -p "$RUN/files"
DB_PATH="$RUN/db.sqlite3"
if command -v cygpath >/dev/null 2>&1; then DB_PATH=$(cygpath -m "$DB_PATH"); FILES_DIR=$(cygpath -m "$RUN/files"); else FILES_DIR="$RUN/files"; fi
export DEBUG=true DJANGO_SECRET_KEY=check-sentry-cli WARDEN_PUBLIC_URL="$URL" ALLOWED_HOSTS=127.0.0.1,localhost
export DATABASE_URL="sqlite:///$DB_PATH" WARDEN_FILES_DIR="$FILES_DIR" WARDEN_DEFAULT_RATE_LIMIT=0

manage() { "$PY" manage.py "$@"; }

echo "== preparing database"
manage migrate -v0 || exit 1
manage shell -v0 -c "
from accounts.models import User
from orgs.models import Membership, Organization, Role
from orgs.services import create_project
org = Organization.objects.create(name='Check')
user = User.objects.create_user(email='cli@pattern.pe', name='CLI')
Membership.objects.create(organization=org, user=user, role=Role.OWNER)
create_project(org, 'Web', 'javascript'); create_project(org, 'Native', 'other'); create_project(org, 'Android', 'android')
create_project(org, 'Agent', 'python')
" || exit 1
ORG_TOKEN=$(manage warden_token --org check --name ci | tail -1)
USER_TOKEN=$(manage warden_token --user cli@pattern.pe --name cli --scopes org:read,project:read,project:releases,event:read,event:write | tail -1)

echo "== starting server on $URL"
manage runserver "127.0.0.1:$PORT" --noreload >"$RUN/server.log" 2>&1 &
SERVER_PID=$!
stop_server() {
  kill "$SERVER_PID" 2>/dev/null
  # Windows: the venv launcher spawns the real interpreter; kill whatever still listens on the port.
  if command -v taskkill >/dev/null 2>&1; then
    for pid in $(netstat -ano | grep -E "127\.0\.0\.1:${PORT} .*LISTENING" | awk '{print $NF}' | sort -u); do
      taskkill //F //T //PID "$pid" >/dev/null 2>&1
    done
  fi
  wait "$SERVER_PID" 2>/dev/null
}
trap stop_server EXIT
for _ in $(seq 1 40); do curl -sf -o /dev/null "$URL/api/auth/config" && break; sleep 0.5; done

RESULTS=()
check() { # name, command...
  local name=$1; shift
  if out=$("$@" 2>&1); then RESULTS+=("PASS  $name"); else RESULTS+=("FAIL  $name"); echo "$out" | tail -5 | sed 's/^/      /'; fi
}
assert_py() { # name, python snippet that raises on failure
  local name=$1; shift
  check "$name" manage shell -v0 -c "$1"
}
send_event() { # project slug, event JSON file -> POSTs an envelope to the live server like an SDK
  local key pid
  read -r pid key < <(manage shell -v0 -c "
from orgs.models import Project, ProjectKey
p = Project.objects.get(slug='$1'); print(p.pk, ProjectKey.objects.filter(project=p).first().public_key)" | tr -d '\r')
  "$PY" -c "
import json, sys, uuid
event = json.load(open(sys.argv[1], encoding='utf-8'))
event.setdefault('event_id', uuid.uuid4().hex)
lines = [{'event_id': event['event_id']}, {'type': 'event'}, event]
sys.stdout.buffer.write(b''.join(json.dumps(x).encode() + b'\n' for x in lines))  # bytes: no CRLF on Windows
" "$2" | curl -sf -o /dev/null -X POST --data-binary @- -H "Content-Type: application/x-sentry-envelope" \
    -H "X-Sentry-Auth: Sentry sentry_version=7, sentry_key=$key, sentry_client=check/1.0" "$URL/api/$pid/envelope/"
}

GIT_REPO="$RUN/repo"
mkdir -p "$GIT_REPO/src/ui"
cp tests/fixtures/sourcemaps/src/ui/button.js "$GIT_REPO/src/ui/button.js"
( cd "$GIT_REPO" && git init -q && git config user.email dev@pattern.pe && git config user.name Dev \
  && git remote add origin https://github.com/pattern/web.git \
  && git add . && git commit -qm "Add button" && echo "// v2" >> src/ui/button.js && git commit -qam "Fix button" )

if [ ! -d "$PKG/node_modules/sentry-cli-2" ] || [ ! -d "$PKG/node_modules/sentry-cli-3" ]; then
  echo "== installing the pinned sentry-cli binaries (npm ci)"
  (cd "$PKG" && npm ci --ignore-scripts --no-audit --no-fund >/dev/null 2>&1) || { echo "npm ci failed"; exit 1; }
fi

for VERSION in $CLI_VERSIONS; do
  CLI="$PKG/node_modules/sentry-cli-${VERSION%%.*}/bin/sentry-cli"
  if ! "$CLI" --version | grep -q "$VERSION"; then
    echo "sentry-cli $VERSION is not the version pinned in $PKG/package.json"; exit 1
  fi
  REL="web@${VERSION}"
  WORK="$RUN/work-$VERSION"
  mkdir -p "$WORK"
  if command -v cygpath >/dev/null 2>&1; then WORK_PY=$(cygpath -m "$WORK"); else WORK_PY="$WORK"; fi
  # A new commit for this release: set-commits sends the commits since the previous release.
  ( cd "$GIT_REPO" && echo "// $VERSION" >> src/ui/button.js && git commit -qam "Change for $VERSION" )
  cp -r tests/fixtures/sourcemaps/dist/esbuild "$WORK/plain"
  cp -r tests/fixtures/sourcemaps/dist/esbuild "$WORK/debugid"
  cp tests/fixtures/native/crash.elf tests/fixtures/native/crash.macho "$WORK/"
  echo "== sentry-cli $VERSION"
  export SENTRY_URL="$URL" SENTRY_AUTH_TOKEN="$ORG_TOKEN" SENTRY_ORG=check SENTRY_PROJECT=web
  check "$VERSION info" "$CLI" info
  check "$VERSION organizations list" "$CLI" organizations list
  check "$VERSION projects list" "$CLI" projects list
  check "$VERSION repos list" "$CLI" repos list
  check "$VERSION releases new" "$CLI" releases new "$REL"
  check "$VERSION releases list" "$CLI" releases list
  check "$VERSION releases info" "$CLI" releases info "$REL"
  check "$VERSION releases set-commits --local" bash -c "cd '$GIT_REPO' && '$CLI' releases set-commits '$REL' --local"
  check "$VERSION releases set-commits --auto" bash -c "cd '$GIT_REPO' && '$CLI' releases set-commits '$REL' --auto"
  check "$VERSION releases set-commits --commit" bash -c "cd '$GIT_REPO' && '$CLI' releases set-commits '$REL' --commit 'pattern/web@HEAD'"
  assert_py "$VERSION commits stored with files" "
from releases.models import Commit, Release, ReleaseCommit
r = Release.objects.get(version='$REL')
ids = ReleaseCommit.objects.filter(release=r).values('commit_id')
assert len(ids) >= 1, len(ids)
assert Commit.objects.filter(pk__in=ids, file_changes__filename='src/ui/button.js', message__contains='$VERSION').exists()"
  check "$VERSION releases finalize" "$CLI" releases finalize "$REL"
  check "$VERSION deploys new" "$CLI" deploys new -r "$REL" -e production -n "deploy $VERSION"
  check "$VERSION deploys list" "$CLI" deploys list -r "$REL"
  check "$VERSION releases archive" "$CLI" releases archive "$REL"
  check "$VERSION releases restore" "$CLI" releases restore "$REL"
  check "$VERSION sourcemaps inject" "$CLI" sourcemaps inject "$WORK/debugid"
  check "$VERSION sourcemaps upload (debug ids)" "$CLI" sourcemaps upload "$WORK/debugid"
  check "$VERSION sourcemaps upload --release --url-prefix" "$CLI" sourcemaps upload "$WORK/plain" --release "$REL" --url-prefix '~/assets'
  check "$VERSION sourcemaps upload --release --dist" "$CLI" sourcemaps upload "$WORK/plain" --release "$REL" --dist web-dist --url-prefix '~/assets'
  if [ "${VERSION%%.*}" = "2" ]; then
    check "$VERSION releases files upload (legacy single file)" "$CLI" releases files "$REL" upload "$WORK/plain/app.min.js" '~/legacy/app.min.js'
    check "$VERSION releases files upload-sourcemaps" "$CLI" releases files "$REL" upload-sourcemaps "$WORK/plain" --url-prefix '~/legacy2'
    check "$VERSION releases files list" "$CLI" releases files "$REL" list
  fi
  assert_py "$VERSION minified event resolved (release + url)" "
import json
from ingest.processing import process_event
from ingest.hooks import IngestContext
from orgs.models import Project
p = Project.objects.get(slug='web')
s = json.load(open('tests/fixtures/sourcemaps/stacks.json'))['stacks']['esbuild_run']
raw = {'platform': 'javascript', 'release': '$REL', 'exception': {'values': [{'type': s['type'], 'value': s['value'],
       'stacktrace': {'frames': s['frames']}}]}}
r = process_event(p, raw, ctx=IngestContext(project=p))
from issues.models import Event
frames = Event.objects.get(event_id=r.event_id).data['exception']['values'][0]['stacktrace']['frames']
assert [f['function'] for f in frames] == ['run', 'handleClick', 'renderButton'], frames
assert frames[-1]['filename'].endswith('src/ui/button.js') and frames[-1]['lineno'] == 5, frames[-1]"
  "$PY" -c "
import json, sys
s = json.load(open('tests/fixtures/sourcemaps/stacks.json'))['stacks']['esbuild_run']
json.dump({'platform': 'javascript', 'release': sys.argv[2], 'message': 'http-' + sys.argv[2],
           'exception': {'values': [{'type': s['type'], 'value': 'http ' + sys.argv[2], 'stacktrace': {'frames': s['frames']}}]}},
          open(sys.argv[1], 'w'))" "$WORK_PY/http-event.json" "$REL"
  check "$VERSION minified event sent over HTTP" send_event web "$WORK_PY/http-event.json"
  assert_py "$VERSION HTTP event symbolicated by the ingest enricher" "
from issues.models import Event
e = Event.objects.filter(project__slug='web', release='$REL', data__exception__values__0__value='http $REL').get()
frames = e.data['exception']['values'][0]['stacktrace']['frames']
assert frames[-1]['function'] == 'renderButton' and frames[-1]['lineno'] == 5, frames[-1]
assert frames[-1]['filename'].endswith('src/ui/button.js'), frames[-1]"
  # Run the injected bundle in node to get real minified frames for this CLI version's injection snippet.
  node -e "
const fs = require('fs'), vm = require('vm');
const ctx = vm.createContext({}); ctx.globalThis = ctx;
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx, { filename: 'http://localhost:5173/assets/app.min.js' });
try { vm.runInContext('App.run()', ctx); } catch (e) {
  const frames = String(e.stack).split('\n').slice(1).map((l) => l.match(/at (?:(.+?) \()?(http.+?):(\d+):(\d+)/))
    .filter(Boolean).map((m) => ({ function: m[1] || null, abs_path: m[2], lineno: +m[3], colno: +m[4] })).reverse();
  fs.writeFileSync(process.argv[2], JSON.stringify({ type: e.name, value: e.message, frames }));
}" "$WORK_PY/debugid/app.min.js" "$WORK_PY/debugid-stack.json"
  assert_py "$VERSION minified event resolved (debug id)" "
import json, re
from ingest.processing import process_event
from ingest.hooks import IngestContext
from orgs.models import Project
p = Project.objects.get(slug='web')
code = open('$WORK_PY/debugid/app.min.js', encoding='utf-8').read()
debug_id = re.search(r'//# debugId=([0-9a-f-]+)', code).group(1)
s = json.load(open('$WORK_PY/debugid-stack.json'))
raw = {'platform': 'javascript', 'exception': {'values': [{'type': s['type'], 'value': s['value'],
       'stacktrace': {'frames': s['frames']}}]},
       'debug_meta': {'images': [{'type': 'sourcemap', 'code_file': s['frames'][0]['abs_path'], 'debug_id': debug_id}]}}
r = process_event(p, raw, ctx=IngestContext(project=p))
from issues.models import Event
frames = Event.objects.get(event_id=r.event_id).data['exception']['values'][0]['stacktrace']['frames']
assert frames[-1]['function'] == 'renderButton' and frames[-1]['data']['resolved_with'] == 'debug-id', frames[-1]
assert frames[-1]['lineno'] == 5, frames[-1]"
  # The CI flow of a Python app (no source maps): propose-version, new -p, set-commits, finalize, deploys new.
  export SENTRY_PROJECT=agent
  PY_REL=$(cd "$GIT_REPO" && "$CLI" releases propose-version)
  PY_REL="agent@${PY_REL}-${VERSION}"
  check "$VERSION releases new -p agent" "$CLI" releases new -p agent "$PY_REL"
  check "$VERSION releases set-commits --auto (agent)" bash -c "cd '$GIT_REPO' && '$CLI' releases set-commits '$PY_REL' --auto"
  check "$VERSION releases finalize (agent)" "$CLI" releases finalize "$PY_REL"
  check "$VERSION releases deploys new" "$CLI" releases deploys "$PY_REL" new -e production -n "agent $VERSION"
  check "$VERSION releases deploys list" "$CLI" releases deploys "$PY_REL" list
  assert_py "$VERSION agent release finalized with commits and deploy" "
from releases.models import Release
r = Release.objects.get(version='$PY_REL')
assert r.date_released is not None, 'not finalized'
assert [p.slug for p in r.projects.all()] == ['agent'], list(r.projects.all())
assert r.release_commits.exists(), 'no commits'
assert list(r.deploys.values_list('environment', flat=True)) == ['production']"
  "$PY" -c "
import json, sys
json.dump({'platform': 'python', 'release': sys.argv[2], 'environment': 'production', 'fingerprint': [sys.argv[2]],
           'exception': {'values': [{'type': 'ToolError', 'value': 'tool failed ' + sys.argv[2], 'stacktrace': {'frames': [
               {'filename': 'agent/tools.py', 'function': 'call_tool', 'lineno': 42, 'in_app': True}]}}]}},
          open(sys.argv[1], 'w'))" "$WORK_PY/agent-event.json" "$PY_REL"
  check "$VERSION python SDK event sent over HTTP" send_event agent "$WORK_PY/agent-event.json"
  assert_py "$VERSION release counts the new issue" "
from releases.models import Release
from releases.stats import release_stats
r = Release.objects.get(version='$PY_REL')
st = release_stats([r])[r.pk]
assert st.new_groups == 1 and st.event_count == 1 and st.commit_count >= 1 and st.deploy_count == 1, vars(st)"
  export SENTRY_PROJECT=native
  check "$VERSION debug-files upload (ELF + Mach-O)" "$CLI" debug-files upload "$WORK"
  assert_py "$VERSION debug files stored" "
from symbols.models import DebugFile
kinds = set(DebugFile.objects.filter(project__slug='native').values_list('kind', flat=True))
assert {'elf', 'macho'} <= kinds, kinds"
  export SENTRY_PROJECT=android
  check "$VERSION upload-proguard" "$CLI" upload-proguard tests/fixtures/proguard/mapping.txt
  assert_py "$VERSION proguard mapping stored" "
from symbols.models import DebugFile
assert DebugFile.objects.filter(project__slug='android', kind='proguard').exists()"
  export SENTRY_PROJECT=web SENTRY_AUTH_TOKEN="$USER_TOKEN"
  check "$VERSION (user token) info" "$CLI" info
  check "$VERSION (user token) issues list" "$CLI" issues list
  check "$VERSION (user token) issues resolve --all" "$CLI" issues resolve --all
  check "$VERSION (user token) events list" "$CLI" events list
  check "$VERSION (user token) releases new + delete" bash -c "'$CLI' releases new '${REL}-tmp' && '$CLI' releases delete '${REL}-tmp'"
  export SENTRY_AUTH_TOKEN="$ORG_TOKEN"
  check "$VERSION releases delete (org token)" bash -c "'$CLI' releases new '${REL}-del' && '$CLI' releases delete '${REL}-del'"
done

echo
echo "== results"
printf '%s\n' "${RESULTS[@]}"
if printf '%s\n' "${RESULTS[@]}" | grep -q '^FAIL'; then
  echo "(server log: $RUN/server.log)"
  exit 1
fi
