#!/usr/bin/env bash
# Container smoke test: starts the built image with dummy settings (no real
# secrets, no model calls, nothing spent) and checks health, login, the
# non-root user, persistence across restarts, the update snapshot, the
# missing-disk guard and a backup download.
#
# usage: scripts/container-smoke.sh IMAGE
set -euo pipefail

IMAGE="${1:?usage: $0 IMAGE}"
NAME="council-smoke-$$"
VOLUME="council-smoke-data-$$"
PORT="${SMOKE_PORT:-18001}"
BASE="http://127.0.0.1:${PORT}"
JAR="$(mktemp)"
PASSWORD="smoke-test-password"   # dummy; not a production secret

cleanup() {
  docker rm -f "$NAME" "$NAME-nodisk" >/dev/null 2>&1 || true
  docker volume rm "$VOLUME" >/dev/null 2>&1 || true
  rm -f "$JAR" /tmp/council-smoke-backup.zip
}
trap cleanup EXIT

fail() { echo "FAIL: $*" >&2; docker logs "$NAME" 2>&1 | tail -40 >&2 || true; exit 1; }
pass() { echo "ok - $*"; }

start() {  # start VERSION
  docker run -d --name "$NAME" -p "127.0.0.1:${PORT}:8001" \
    -v "$VOLUME:/var/data" \
    -e COUNCIL_PASSWORD="$PASSWORD" -e SESSION_SECRET="smoke-session-secret" \
    -e OPENROUTER_API_KEY="sk-or-dummy-not-a-real-key" \
    -e REQUIRE_PERSISTENT_DISK=true -e APP_VERSION="$1" \
    "$IMAGE" >/dev/null
  for _ in $(seq 1 60); do
    if curl -fsS "$BASE/api/health" >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  fail "service did not become healthy (version $1)"
}

api() {  # api METHOD PATH [curl args...]
  local method="$1" path="$2"; shift 2
  curl -fsS -b "$JAR" -c "$JAR" -X "$method" -H "Origin: $BASE" "$BASE$path" "$@"
}

start smoke-v1
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/health")" = 200 ] || fail "health"
pass "health check answers 200"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/conversations")" = 401 ] || fail "API not protected"
pass "API refuses requests without login (401)"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/login")" = 200 ] || fail "login page"
code="$(curl -s -o /dev/null -w '%{http_code}' -c "$JAR" -H "Origin: $BASE" -d "password=$PASSWORD" "$BASE/login")"
[ "$code" = 303 ] || fail "login returned $code"
pass "login with the configured password"
# What Chromium sends for the login form under the app's referrer policy
code="$(curl -s -o /dev/null -w '%{http_code}' -H 'Origin: null' -H 'Sec-Fetch-Site: same-origin' \
        -d "password=$PASSWORD" "$BASE/login")"
[ "$code" = 303 ] || fail "browser-style login (Origin: null, same-origin) returned $code"
pass "browser-style login form post accepted"
[ "$(curl -s -o /dev/null -w '%{http_code}' -H "Origin: https://evil.example" -b "$JAR" -X POST \
     -H 'Content-Type: application/json' -d '{}' "$BASE/api/conversations")" = 403 ] || fail "cross-site write allowed"
pass "cross-site write refused (403)"

user="$(docker exec "$NAME" sh -c 'ps -o user= -p 1 2>/dev/null || stat -c %U /proc/1')"
uid="$(docker exec "$NAME" sh -c 'awk "/^Uid:/{print \$2}" /proc/1/status')"
[ "$uid" = 10001 ] || fail "server runs as uid $uid ($user), expected 10001"
pass "server process runs as the unprivileged council user (uid 10001)"
owner="$(docker exec "$NAME" stat -c %u /var/data/conversations)"
[ "$owner" = 10001 ] || fail "data dir owned by $owner"
pass "persistent data directory owned by the runtime user"

[ "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/mcp" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}')" = 401 ] || fail "/mcp should need an access token"
pass "external assistant endpoint refuses callers without a token (401)"
docker exec "$NAME" python -c 'from backend import semantic; assert semantic.available()' \
  || fail "bundled word vectors missing: search by meaning would be off"
pass "search by meaning works offline in the image"

api GET /api/settings >/dev/null   # creates the saved settings, as opening Settings does
cid="$(api POST /api/conversations -H 'Content-Type: application/json' -d '{}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')"
pid="$(api POST /api/projects -H 'Content-Type: application/json' -d '{"name":"Smoke"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')"
printf 'Synthetic line one\nSynthetic line two\n' > /tmp/council-smoke-doc.txt
api POST "/api/projects/$pid/documents" -F "file=@/tmp/council-smoke-doc.txt;filename=doc.txt" >/dev/null
rm -f /tmp/council-smoke-doc.txt
pass "created a conversation, a project and a document"

docker restart "$NAME" >/dev/null
for _ in $(seq 1 60); do curl -fsS "$BASE/api/health" >/dev/null 2>&1 && break; sleep 1; done
api GET /api/conversations | grep -q "$cid" || fail "conversation lost on restart"
api GET "/api/projects/$pid/documents" | grep -q doc.txt || fail "document lost on restart"
pass "data survives a container restart (session cookie still valid)"

docker rm -f "$NAME" >/dev/null
start smoke-v2   # a new app version on the same disk
api GET /api/conversations | grep -q "$cid" || fail "conversation lost after update"
api GET /api/backups | python3 -c '
import json, sys
info = json.load(sys.stdin)
reasons = [s["reason"] for s in info["snapshots"]]
assert "before-smoke-v2" in reasons, reasons
assert info["persistent_disk"] is True, info
' || fail "no snapshot before the new version"
pass "a new version keeps the data and snapshots it first"

api GET /api/backups/download -o /tmp/council-smoke-backup.zip
python3 - <<'EOF' || fail "backup archive"
import json, zipfile
z = zipfile.ZipFile("/tmp/council-smoke-backup.zip")
manifest = json.loads(z.read("manifest.json"))
names = set(manifest["files"])
assert "settings.json" in names and "spending.db" in names, names
assert any(n.startswith("conversations/") for n in names), names
assert any(n.endswith("/v1") for n in names), names
EOF
pass "full backup download contains conversations, settings, spending and documents"

# Without the disk, REQUIRE_PERSISTENT_DISK must stop the service starting
docker run -d --name "$NAME-nodisk" -e COUNCIL_PASSWORD=x -e REQUIRE_PERSISTENT_DISK=true "$IMAGE" >/dev/null
# Wait for the container to exit by itself (it must not keep serving)
code="$(timeout 60 docker wait "$NAME-nodisk" || echo running)"
nodisk_logs="$(docker logs "$NAME-nodisk" 2>&1 || true)"
if [ "$code" = running ] || [ "$code" = 0 ]; then
  echo "$nodisk_logs" | tail -20 >&2
  fail "started without a persistent disk (exit: $code)"
fi
if ! echo "$nodisk_logs" | grep -q "not a mounted disk"; then
  echo "$nodisk_logs" | tail -20 >&2
  fail "no clear refusal message (exit code $code)"
fi
pass "refuses to start without the persistent disk"

echo "All container checks passed."
