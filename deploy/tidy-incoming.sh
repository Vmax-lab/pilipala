#!/bin/sh
# Run by the router's cron. The storage token only travels through stdin.
set -eu
umask 077
cd "$(dirname "$0")"
[ "$#" = 1 ] || exit 1
exec 9<tidy_incoming.py
flock -n 9 || exit 0
# shellcheck disable=SC1091
. "${PILIPALA_DIR:-/etc/pilipala}/media.env"
image=$(docker inspect -f '{{.Image}}' "$WORKER_CONTAINER")
docker exec "$OPENLIST_CONTAINER" ./openlist admin token </dev/null 2>&1 |
    docker run --rm -i --pull never --network host --read-only --user 65534:65534 --cap-drop ALL \
        --entrypoint python "$image" -IB -c "$(cat tidy_incoming.py)" "$1"
