#!/bin/sh
# Prepare the persistent data directory, then drop root privileges.
# Render mounts persistent disks owned by root, so ownership is fixed at start.
set -e

mkdir -p "$DATA_DIR"

if [ "$(id -u)" = "0" ]; then
    chown -R council:council "$(dirname "$DATA_DIR")" "$DATA_DIR" 2>/dev/null || true
    if command -v setpriv >/dev/null 2>&1; then
        exec setpriv --reuid=council --regid=council --init-groups "$@"
    fi
    exec python -c 'import os, pwd, sys; u = pwd.getpwnam("council"); os.setgroups([]); os.setgid(u.pw_gid); os.setuid(u.pw_uid); os.execvp(sys.argv[1], sys.argv[1:])' "$@"
fi

exec "$@"
