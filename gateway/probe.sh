#!/bin/sh
# Run by the router's cron. Only the worker sees the Jellyfin credential.
set -eu
umask 077
cd "$(dirname "$0")"
exec 9<probe.sh
flock -n 9 || exit 0

dir=${PILIPALA_DIR:-/etc/pilipala}
# shellcheck disable=SC1091
. "$dir/media.env"
OPENLIST_DNS=unknown
if lookup=$(docker exec "$OPENLIST_CONTAINER" nslookup "$DNS_CHECK_HOST" 2>&1); then
    OPENLIST_DNS=ok
elif printf '%s' "$lookup" | grep -qiE 'no servers could be reached|connection timed out'; then
    OPENLIST_DNS=timeout
fi
file=$dir/media-alert.url
# shellcheck disable=SC2012
[ -f "$file" ] && [ ! -L "$file" ] && LC_ALL=C ls -nd "$file" | awk '$1=="-rw-------" && $3=="0" {ok=1} END {exit !(ok && NR==1)}' || exit 1
IFS= read -r MEDIA_ALERT_URL <"$file" || [ -n "$MEDIA_ALERT_URL" ]
case "$MEDIA_ALERT_URL" in https://*) ;; *) exit 1 ;; esac
export MEDIA_ALERT_URL OPENLIST_DNS CDN_TO
exec docker exec -i -e MEDIA_ALERT_URL -e OPENLIST_DNS -e CDN_TO "$WORKER_CONTAINER" python -IB - <probe_playback.py
