#!/bin/sh
# Runs inside an unnetworked Alpine test container. Docker is a local stub.
set -eu
export PILIPALA_DIR=/tmp/config PATH="/tmp:$PATH"
mkdir "$PILIPALA_DIR"
printf '#!/bin/sh\nexit 127\n' >/tmp/stat
chmod +x /tmp/stat
cd "$PILIPALA_DIR"
cat >media.env <<'ENV'
OPENLIST_CONTAINER=list-test
WORKER_CONTAINER=viewer-test
DNS_CHECK_HOST=dns.example.invalid
CDN_TO=video.example.invalid
ENV
echo https://example.invalid/PRIVATE_alert >media-alert.url
cat >/tmp/docker <<'STUB'
#!/bin/sh
set -eu
case "$*" in
    'exec list-test nslookup dns.example.invalid')
        echo 'connection timed out'
        exit 1 ;;
    'exec -i -e MEDIA_ALERT_URL -e OPENLIST_DNS -e CDN_TO -e CDN_ALSO -e ALERT_FORMAT viewer-test python -IB -'*)
        test "$ALERT_FORMAT" = "$expected"
        test "$MEDIA_ALERT_URL" = https://example.invalid/PRIVATE_alert
        test "$OPENLIST_DNS" = timeout
        test "$CDN_TO" = video.example.invalid
        if [ "$expected" = json ]; then
            test -z "$CDN_ALSO"
        else
            test "$CDN_ALSO" = 'east.example.invalid west.example.invalid'
        fi
        cmp - /tmpl/probe_playback.py
        echo tick >>/tmp/ticks ;;
    *) exit 7 ;;
esac
STUB
chmod 700 /tmp/docker
chmod 644 media-alert.url
if sh /tmpl/probe.sh; then exit 2; fi
chmod 600 media-alert.url
# shellcheck disable=SC2094
(flock 8; sh /tmpl/probe.sh; :) 8</tmpl/probe.sh
test ! -e /tmp/ticks
expected=json sh /tmpl/probe.sh
test "$(cat /tmp/ticks)" = tick
echo ALERT_FORMAT=text >>media.env
echo "CDN_ALSO='east.example.invalid west.example.invalid'" >>media.env
expected=text sh /tmpl/probe.sh --check
echo ALERT_FORMAT=invalid >>media.env
if expected=invalid sh /tmpl/probe.sh; then exit 3; fi
test "$(wc -l </tmp/ticks)" -eq 2
echo 'BusyBox probe credentials, DNS and lock OK'
