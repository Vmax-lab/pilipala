#!/bin/sh
# Run on the Docker host in a maintenance window. Never retry a cloud write.
set -eu
umask 077
cd "$(dirname "$0")"
COMPOSE='docker compose'
PILIPALA_DIR=${PILIPALA_DIR:-/etc/pilipala}
export PILIPALA_DIR
cfg=$PILIPALA_DIR/media.env
# No stat on this host. Read only mode and numeric owner of a fixed private file.
# shellcheck disable=SC2012
secret() { [ -f "$1" ] && [ ! -L "$1" ] && LC_ALL=C ls -nd "$1" | awk '$1=="-rw-------" && $3=="0" {ok=1} END {exit !(ok && NR==1)}'; }
fail() { echo "$1" >&2; exit 1; }
if ! secret "$cfg" || ! secret "$PILIPALA_DIR/media-alert.url"; then fail '请检查私有配置权限。'; fi
set -a
# shellcheck disable=SC1090
. "$cfg"
set +a
CDN_ALSO=${CDN_ALSO-}
export CDN_ALSO
ALERT_FORMAT=${ALERT_FORMAT-json}
case "$ALERT_FORMAT" in json|text) ;; *) fail '请检查 ALERT_FORMAT。' ;; esac
MEDIA_ALERT_URL=$(cat "$PILIPALA_DIR/media-alert.url")
case "$MEDIA_ALERT_URL" in https://*) ;; *) fail '请检查告警地址。' ;; esac
export MEDIA_ALERT_URL ALERT_FORMAT
exec 9>"$PILIPALA_DIR/upgrade.lock"
flock -n 9 || fail '已有维护任务。'

compose() { $COMPOSE --env-file "$cfg" -p pilipala -f compose.yaml "$@"; }
notify() {
    echo "$1"
    # The worker itself can be down. Use its installed image and the very same sender.
    sender=$(docker inspect -f '{{.Image}}' "$WORKER_CONTAINER") || return 1
    MEDIA_ALERT_MESSAGE=$1
    export MEDIA_ALERT_MESSAGE
    docker run --rm -i --pull never --network host --read-only --user 65534:65534 --cap-drop ALL \
        -e MEDIA_ALERT_URL -e MEDIA_ALERT_MESSAGE -e ALERT_FORMAT --entrypoint python \
        "$sender" -IB - notify <../gateway/probe_playback.py 2>/dev/null
}
healthy() {
    status=$(docker inspect -f '{{if .State.Running}}{{if .State.Health}}{{.State.Health.Status}}{{else}}running{{end}}{{end}}' "$1") || return 1
    [ "$status" = healthy ] || [ "$status" = running ]
}
dependencies() { healthy "$WORKER_CONTAINER" && healthy "$LDAP_CONTAINER"; }
select_service() {
    service=$1
    mount=/config
    alias=latest
    case "$service" in
        nginx)      repo=library/nginx; key=NGINX_VERSION; old=$NGINX_VERSION; pattern='[0-9]+\.[0-9]+\.[0-9]+-alpine'; alias=alpine; mount=/etc/nginx/templates ;;
        jellyfin)   repo=jellyfin/jellyfin; key=JELLYFIN_VERSION; old=$JELLYFIN_VERSION; pattern='[0-9]+\.[0-9]+(\.[0-9]+)?' ;;
        openlist)   repo=openlistteam/openlist; key=OPENLIST_VERSION; old=$OPENLIST_VERSION; pattern='v[0-9]+\.[0-9]+\.[0-9]+'; mount=/opt/openlist/data ;;
        moviepilot) repo=jxxghp/moviepilot-v3; key=MOVIEPILOT_VERSION; old=$MOVIEPILOT_VERSION; pattern='[0-9]+\.[0-9]+\.[0-9]+' ;;
        *) fail '组件仅支持 nginx、jellyfin、openlist 和 moviepilot。' ;;
    esac
    image=${repo#library/}
}
valid_tag() {
    case "$1" in ''|*[!0-9a-z.-]*) return 1;; esac
    printf '%s\n' "$1" | grep -Eq "^$pattern$"
}
current() {
    id=$(compose ps -a -q "$service") && [ -n "$id" ] && healthy "$id" || return 1
    ref=$(docker inspect -f '{{.Config.Image}}' "$id") || return 1
    tag=${ref#"$image:"}
    valid_tag "$tag" && [ "$ref" = "$image:$tag" ]
}
latest() {
    # Resolve the official channel to an exact tag. Never deploy a moving tag.
    curl -q -fs --max-time 20 --proto '=https' "https://registry.hub.docker.com/v2/repositories/$repo/tags?page_size=100" |
        docker exec -i "$WORKER_CONTAINER" python -IB -c '
import json, re, sys
tags = {r["name"]: r["digest"] for r in json.load(sys.stdin)["results"]}
digest = tags[sys.argv[1]]
if not digest:
    sys.exit(1)
print(next(t for t in tags if re.fullmatch(sys.argv[2], t) and tags[t] == digest))
' "$alias" "$pattern"
}
weekly() {
    report='媒体组件 现用 / 官方'
    rc=0
    for component in openlist jellyfin nginx moviepilot; do
        select_service "$component"
        current 2>/dev/null || { tag=异常; rc=1; }
        if ! newest=$(latest 2>/dev/null) || ! valid_tag "$newest"; then newest=未知; rc=1; fi
        report="$report  $service $tag / $newest"
    done
    dependencies || { report="$report  账号同步或 LDAP 异常"; rc=1; }
    notify "$report"
    exit "$rc"
}

# Share the normal probe's slot, credentials, viewer check and byte budget.
probe() {
    docker exec -i -e CDN_TO -e CDN_ALSO -e MEDIA_ALERT_URL -e ALERT_FORMAT "$WORKER_CONTAINER" python -IB - "$1" <../gateway/probe_playback.py 2>/dev/null
}
sample() {
    printf 'header = "X-API-KEY: %s"\n' "$token" |
        curl -q -fs --config - --noproxy '*' --max-time 420 -X POST "http://127.0.0.1:3001/api/v1/plugin/Pilipala/$1"
}
matches_image() {
    actual=$(docker inspect -f '{{.Image}}' "$id") && [ -n "$actual" ] &&
        [ "$actual" = "$(docker image inspect -f '{{.Id}}' "$image:$tag")" ]
}
responding() {
    [ "$(curl -q -s --noproxy '*' --max-time 4 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$1")" = 200 ]
}
ready() {
    current && [ "$tag" = "$1" ] || return 1
    for port in 8097 9002; do
        [ "$(curl -q -fs --noproxy '*' --max-time 4 "http://127.0.0.1:$port/health")" = Healthy ] || return 1
    done
    responding 3001/health/ready && responding 5244/ping || return 1
    netstat -lnt | awk '$4 ~ /:(8097|9002|9003|3001)$/ {
        if ($4 !~ /^127[.]0[.]0[.]1:/) bad=1
        if (!ports[$4]++) n++
    } END {exit bad || n!=4}'
}
wait_ready() {
    count=0
    until ready "$1" 2>/dev/null; do
        count=$((count+1))
        [ "$count" -lt 60 ] || return 1
        sleep 3
    done
}
start_version() {
    export "$key=$1"
    compose up -d --no-deps --pull never --force-recreate "$service" && wait_ready "$1" && matches_image
}
restore() {
    if [ "$phase" = backup ]; then
        docker start "$original" >/dev/null && wait_ready "$old"
        return
    fi
    compose stop -t 45 "$service" || return 1
    running=$(compose ps -q "$service") && [ -z "$running" ] || return 1
    if [ "$service" != nginx ]; then
        mv "$live" "$backup/failed" && mv "$backup/data" "$live" || return 1
    fi
    start_version "$old"
}
finish() {
    trap - EXIT INT TERM HUP
    if restore; then
        result='已回到原版本'
        if [ "$moving" = no ]; then rm -f "$marker"; fi
    else
        result='回退未完成，保持维护并核对备份'
    fi
    if [ "$moving" = yes ]; then result="$result，验收文件归位未确认，请人工核对，禁止重试"; fi
    notify "$service 升级失败，$result" || :
    exit 1
}

compose version >/dev/null 2>&1 || fail '需要 Docker Compose，未改动服务。'
if [ "$#" = 1 ] && [ "$1" = check ]; then weekly; fi
[ "$#" = 2 ] || fail '用法 media-upgrade.sh check 或 media-upgrade.sh 组件 版本'
select_service "$1"
next=$2
valid_tag "$next" && valid_tag "$old" && [ "$next" != "$old" ] || fail '需要与现用版本不同的明确版本号。'
secret "$PILIPALA_DIR/moviepilot.token" || fail '请检查验收凭据权限。'
token=$(cat "$PILIPALA_DIR/moviepilot.token")
case "$token" in ''|*[!a-zA-Z0-9._~-]*) fail '请检查验收凭据。';; esac
dependencies || fail '账号同步或 LDAP 未就绪。'
ready "$old" || fail '当前部署、版本或监听范围不符。'
original=$id
matches_image || fail '原镜像标签已变化。'
[ "$OPENLIST_ORIGIN" = http://127.0.0.1:5244 ] || fail '请核对本机 OpenList 端口。'
[ -d "$MEDIA_ROOT" ] && [ "$(cd "$MEDIA_ROOT" && pwd -P)" = "$MEDIA_ROOT" ] || fail '请检查数据根目录。'
live=$MEDIA_ROOT/$service
if [ "$service" = openlist ]; then
    live=${OPENLIST_DATA:-$live}
    case "$MEDIA_ROOT/" in "$live/"*|//*) fail 'OpenList 数据目录不能包含备份目录。' ;; esac
    [ "$live" != / ] && [ "$(df -Pk "$live" | awk 'END {print $1}')" = "$(df -Pk "$MEDIA_ROOT" | awk 'END {print $1}')" ] || fail 'OpenList 数据和备份须同盘。'
fi
if [ "$service" = nginx ]; then live=$(cd ../gateway && pwd -P); fi
[ -d "$live" ] && [ "$(cd "$live" && pwd -P)" = "$live" ] || fail '备份路径必须是独立的实际目录。'
mounted=$(docker inspect -f "{{range .Mounts}}{{if eq .Destination \"$mount\"}}{{.Source}}{{end}}{{end}}" "$original")
[ "$mounted" = "$live" ] || fail '容器挂载与备份路径不一致。'
marker=$PILIPALA_DIR/upgrade.pending
[ ! -e "$marker" ] || fail '上次维护尚待核实。'
[ "$(grep -c "^$key=" "$cfg")" = 1 ] || fail '版本记录不唯一。'
docker pull "$image:$next"
space=$(df -Pk "$MEDIA_ROOT" | awk 'END {print $4}')
size=$(du -sk "$live") || fail '备份容量不可查。'
[ "$space" -gt "${size%%[[:space:]]*}" ] || fail '备份空间不足。'
exec 8<../gateway/probe.sh
flock -n 8 || fail '正在抽查播放。'
wait=$(probe window) || fail '有播放、退避或会话不可查。'
case "$wait" in ''|*[!0-9]*) exit 1;; esac
[ "$wait" -le 600 ] || exit 1
if [ "$wait" -gt 0 ]; then sleep "$wait"; fi
dependencies && ready "$old" && [ "$id" = "$original" ] && [ "$(probe window)" = 0 ] || fail '维护前复查未通过。'

backup=$MEDIA_ROOT/backup-$service-$(date -u +%Y%m%dT%H%M%SZ)
if ! mkdir "$backup" || ! cp -a "$cfg" compose.yaml ../gateway ../plugin "$backup/"; then
    notify "$service 配置备份失败，未停服务" || :
    exit 1
fi
printf '%s\n' "$backup" >"$marker"
phase=backup
moving=no
trap finish EXIT
trap 'exit 1' INT TERM HUP
compose stop -t 45 "$service"
[ "$(docker inspect -f '{{.State.Running}}:{{.State.ExitCode}}' "$original")" = false:0 ]
if [ "$service" != nginx ]; then cp -a "$live" "$backup/data"; fi
phase=switch
start_version "$next"
dependencies
result=$(sample check)
[ "${#result}" = 34 ]
printf '%s' "$result" | grep -Eq '^"[a-f0-9]{32}"$'
probe "$(printf '%s' "$result" | tr -d '"')"
case "$service" in
    moviepilot|openlist)
        moving=yes
        result=$(sample roundtrip)
        [ "$result" = '"returned"' ]
        moving=no ;;
esac
dependencies && ready "$next" || exit 1
sed "s|^$key=.*|$key=$next|" "$cfg" >"$PILIPALA_DIR/media.env.new"
# Never roll back the service after the version record was published.
trap '' INT TERM HUP
mv "$PILIPALA_DIR/media.env.new" "$cfg"
trap - EXIT INT TERM HUP
rm -f "$marker"
notify "$service 已通过验收，版本 $next" || echo '验收已通过，提醒未送达。' >&2
