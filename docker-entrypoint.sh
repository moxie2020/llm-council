#!/bin/sh
# Prepare the persistent data directory, then drop root privileges.
# Render mounts persistent disks owned by root, so ownership is fixed at start.
set -e

mkdir -p "$DATA_DIR"
DATA_ROOT="$(dirname "$DATA_DIR")"

# Uploads are spooled here (same disk as the documents, so large imports
# don't fill the container's small ephemeral disk). Cleared on every start.
UPLOAD_TMP="$DATA_ROOT/.tmp"
rm -rf "$UPLOAD_TMP"
mkdir -p "$UPLOAD_TMP"
export TMPDIR="$UPLOAD_TMP"

if [ "$(id -u)" = "0" ]; then
    chown -R council:council "$(dirname "$DATA_DIR")" "$DATA_DIR" 2>/dev/null || true
    if command -v setpriv >/dev/null 2>&1; then
        exec setpriv --reuid=council --regid=council --init-groups "$@"
    fi
    exec python -c 'import os, pwd, sys; u = pwd.getpwnam("council"); os.setgroups([]); os.setgid(u.pw_gid); os.setuid(u.pw_uid); os.execvp(sys.argv[1], sys.argv[1:])' "$@"
fi

exec "$@"
