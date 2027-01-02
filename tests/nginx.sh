#!/bin/sh
# One disposable loopback namespace. No host ports, shared folders or real services.
set -eu
cd "$(dirname "$0")/.."
nginx=nginx:1.31.11-alpine@sha256:25a0ee122bb000ec1286aa01f6dd34c8e01fb1a2c730e723398c513093cdc2c8
python=python:3.12-alpine@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc
templates=$(docker volume create)
library=$(docker volume create)
cleanup() {
    if [ -n "${id:-}" ]; then docker rm -f "$id" >/dev/null; fi
    docker volume rm "$templates" "$library" >/dev/null
}
trap cleanup EXIT
trap 'exit 1' INT TERM
COPYFILE_DISABLE=1 tar -C gateway -cf - nginx.conf.template play.js ticket.js local-player.js local-player.css theme.css resume.js sso.js probe.sh probe_playback.py |
    docker run --rm -i --network none -v "$templates:/tmpl" --entrypoint tar "$nginx" -xf - -C /tmpl
docker run --rm -i --network none -v "$templates:/tmpl:ro" --entrypoint sh "$nginx" < tests/probe-busybox.sh
docker run --rm -i --network none -v "$library:/library" --entrypoint sh "$nginx" <<'SUBS'
set -eu
cd /library
mkdir 'A & B'
for name in sample.srt fixture.en.srt sample.ass sample.ssa sample.vtt 'A & B/字幕 #1.srt'; do
    printf 'local text' > "$name"
done
ln -s sample.srt link.srt
ln -s 'A & B' link
SUBS
start_nginx() {
    id=$(docker run -d --network none -v "$templates:/etc/nginx/templates:ro" -v "$library:/library:ro" \
        "$@" \
        -e MEDIA_SSO=auto -e NGINX_ENVSUBST_OUTPUT_DIR=/etc/nginx -e OPENLIST_ORIGIN=http://127.0.0.1:5244 \
        -e STRM_PREFIX=http://127.0.0.1:9003/d/lab/media/ \
        -e CDN_FROM=origin.example.invalid -e CDN_TO=video.example.invalid \
        -e CDN_ALSO='east.example.invalid  west.example.invalid' "$nginx")
}

start_nginx
docker run --rm -i --network "container:$id" -e TEST_PLAYER_OFF=1 "$python" \
    python -IB - -v Gateway.test_local_player_assets < tests/gateway.py
docker rm -f "$id" >/dev/null
id=
start_nginx -e LOCAL_PLAYER=on -e LOCAL_PLAYER_KEY=b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7b7
docker run --rm -i --network "container:$id" "$python" python -IB - -v "$@" < tests/gateway.py ||
    { docker logs "$id" 2>&1 | grep -v -E 'PRIVATE_|b7b7b7b7b7b7b7b7|0123456789abcdef|fedcba9876543210|[?]' >&2 || :; exit 1; }
if docker logs "$id" 2>&1 | grep -Eq 'PRIVATE_|b7b7b7b7b7b7b7b7|0123456789abcdef|fedcba9876543210|[?]'; then
    echo 'Gateway logged a credential or a redirect' >&2
    exit 1
fi

if docker exec "$id" grep -raEq '0123456789abcdef|fedcba9876543210|ApiKey=' /var/cache/nginx/subtitles; then
    echo 'Subtitle cache includes credentials' >&2
    exit 1
fi
