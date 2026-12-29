#!/bin/sh
# One disposable loopback namespace. No host ports, shared folders or real services.
set -eu
cd "$(dirname "$0")/.."
nginx=nginx:1.31.11-alpine@sha256:25a0ee122bb000ec1286aa01f6dd34c8e01fb1a2c730e723398c513093cdc2c8
python=python:3.12-alpine@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc
templates=$(docker volume create)
cleanup() {
    if [ -n "${id:-}" ]; then docker rm -f "$id" >/dev/null; fi
    docker volume rm "$templates" >/dev/null
}
trap cleanup EXIT
trap 'exit 1' INT TERM
COPYFILE_DISABLE=1 tar -C gateway -cf - nginx.conf.template play.js probe.sh probe_playback.py |
    docker run --rm -i --network none -v "$templates:/tmpl" --entrypoint tar "$nginx" -xf - -C /tmpl
docker run --rm -i --network none -v "$templates:/tmpl:ro" --entrypoint sh "$nginx" < tests/probe-busybox.sh
id=$(docker run -d --network none -v "$templates:/etc/nginx/templates:ro" \
    -e NGINX_ENVSUBST_OUTPUT_DIR=/etc/nginx -e OPENLIST_ORIGIN=http://127.0.0.1:5244 \
    -e STRM_PREFIX=http://127.0.0.1:9003/d/lab/media/ \
    -e CDN_FROM=origin.example.invalid -e CDN_TO=video.example.invalid "$nginx")
docker run --rm -i --network "container:$id" "$python" python -IB - -v < tests/gateway.py ||
    { docker logs "$id" 2>&1 | grep -v -E 'PRIVATE_|[?]' >&2 || :; exit 1; }
if docker logs "$id" 2>&1 | grep -Eq 'PRIVATE_|[?]ApiKey|[?]api_key|[?]Expires'; then
    echo 'Gateway logged a credential or a redirect' >&2
    exit 1
fi
