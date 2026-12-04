#!/bin/sh
# Make /data writable for the unprivileged user, then drop root.
#
# PUID/PGID (default 1000) choose the user the server runs as, so files in the
# mounted data folder can match your host user. If the container is started
# with --user, it is already unprivileged and this step is skipped.
set -e

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

if [ "$(id -u)" = "0" ]; then
    mkdir -p /data
    if [ "$(stat -c %u:%g /data)" != "$PUID:$PGID" ] || \
       find /data -mindepth 1 \( ! -user "$PUID" -o ! -group "$PGID" \) -print -quit | grep -q .; then
        echo "Fixing ownership of /data for $PUID:$PGID" >&2
        chown -R "$PUID:$PGID" /data
    fi
    exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups -- "$@"
fi

if [ ! -w /data ]; then
    echo "ERROR: /data is not writable by uid $(id -u). Run on the host:" >&2
    echo "  sudo chown -R $(id -u):$(id -g) <your data folder>" >&2
    exit 1
fi
exec "$@"
