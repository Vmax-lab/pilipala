#!/bin/sh
# Parse the public example with the official Compose client. No socket or engine in either test.
set -eu
cd "$(dirname "$0")/.."
cli=docker:29-cli@sha256:cc8dfc3346c62e18fef4a763004e6a4a09edbe23c2796b5a531bc416fea27439
python=python:3.12-alpine@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc
export COPYFILE_DISABLE=1
tar -cf - deploy/compose.yaml deploy/media.env.example |
    docker run --rm --network none --tmpfs /test -w /test -i --entrypoint sh "$cli" -ec '
        tar xf -
        cd deploy
        compose() { docker compose --env-file media.env.example -p pilipala -f compose.yaml "$@"; }
        compose version
        compose config --images | sort >actual
        compose config >resolved
        test "$(grep -c "target: /library$" resolved)" = 3
        awk " /target: \/library$/ {n=1; next}
              n && /read_only: true/ {ro++}
              n && /create_host_path: false/ {n=0; mounted++}
              END {exit !(ro==2 && mounted==3)}" resolved
        printf "%s\n" jellyfin/jellyfin:12.4 jxxghp/moviepilot-v3:3.4.0 nginx:1.31.11-alpine openlistteam/openlist:v4.2.2 | cmp - actual
        export LOCAL_PLAYER=on LOCAL_PLAYER_KEY=fixture
        test "$(compose config | grep -c "LOCAL_PLAYER_KEY: fixture")" = 1
        unset LOCAL_PLAYER LOCAL_PLAYER_KEY
        export CDN_ALSO="east.example.invalid west.example.invalid"
        test "$(compose config | grep -c "CDN_ALSO: east.example.invalid west.example.invalid")" = 2
        export OPENLIST_DATA=/test/imported/data
        compose config | grep -q "source: /test/imported/data"
        export JELLYFIN_VERSION=12.4.1
        compose config --images | grep -qx jellyfin/jellyfin:12.4.1
    '
tar -cf - deploy/compose.yaml deploy/media.env.example deploy/media-upgrade.sh \
    deploy/setup.py deploy/setup.json.example deploy/plugin.json.example tests/test_setup.py \
    deploy/tidy_incoming.py tests/test_tidy.py \
    gateway/probe.sh gateway/probe_playback.py plugin tests/upgrade-busybox.sh |
    docker run --rm --network none --tmpfs /test:exec -w /test -i --entrypoint sh "$python" \
        -ec 'tar xf -; python -ISB tests/test_setup.py -v; python -ISB tests/test_tidy.py -v; sh tests/upgrade-busybox.sh'
