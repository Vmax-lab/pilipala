#!/bin/sh
# Only tests/upgrade.sh may run this, inside its disposable Alpine tmpfs.
set -eu
test "$PWD" = /test && test ! -S /var/run/docker.sock || exit 1
export BASE="$PWD" PILIPALA_DIR="$PWD/priv" PATH="$PWD/bin:$PATH"
mkdir priv bin data
umask 077
printf '%s\n' 'https://test.invalid/PRIVATE_destination' >priv/media-alert.url
printf '%s\n' 'PRIVATE_token' >priv/moviepilot.token
cat >bin/mock <<'STUB'
#!/bin/sh
set -eu
log() { echo "$*" >>"$BASE/operations"; }
case "$*" in *PRIVATE*) log leak; exit 7;; esac
tool=${0##*/}
f=$BASE/data
case "$tool" in
    cp)
        case "$*" in
            */data) log cold; [ ! -f "$f/active" ] && [ "$fault" != backup ] || exit 1 ;;
        esac
        [ "$fault" != package ] || exit 1
        exec /bin/cp "$@" ;;
    sleep) log "sleep $1"; exit 0 ;;
    netstat)
        for p in 8097 9002 9003 3001; do echo "tcp 0 0 127.0.0.1:$p 0.0.0.0:* LISTEN"; done
        if [ "$fault" = wildcard ]; then echo 'tcp 0 0 :::8097 :::* LISTEN'; fi
        exit 0 ;;
    curl)
        case "$*" in
            *registry.hub.docker.com*)
                case "$*" in
                    */library/nginx/*) channel=alpine; tag=1.32.2-alpine ;;
                    */openlistteam/*) channel=latest; tag=v4.3.0 ;;
                    */jellyfin/*) channel=latest; tag=12.4.1 ;;
                    */jxxghp/*) channel=latest; tag=3.4.2 ;;
                    *) exit 1 ;;
                esac
                if [ "$fault" = registry ]; then exit 1; fi
                echo "{\"results\":[{\"name\":\"$channel\",\"digest\":\"x\"},{\"name\":\"$tag\",\"digest\":\"x\"}]}" ;;
            */health)
                if [ "$fault" = degraded ]; then echo Degraded; else echo Healthy; fi ;;
            */ready|*/ping) echo 200 ;;
            */Pilipala/*)
                [ "$(cat)" = 'header = "X-API-KEY: PRIVATE_token"' ] || exit 8
                case "$*" in
                    */check) log check; [ "$fault" != check ] || exit 22; echo '"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"' ;;
                    */roundtrip) log roundtrip; [ "$fault" != return ] || exit 28; echo '"returned"' ;;
                    *) exit 1 ;;
                esac ;;
            *) exit 1 ;;
        esac
        exit 0 ;;
    docker) ;;
    *) exit 9 ;;
esac
case "$*" in
    'inspect -f {{.Image}} library-worker') echo worker-image; exit ;;
    'run '*)
        cmp - "$BASE/gateway/probe_playback.py"
        test "$MEDIA_ALERT_URL" = https://test.invalid/PRIVATE_destination
        test -n "$MEDIA_ALERT_MESSAGE"
        case "$*" in *' -e ALERT_FORMAT '*"worker-image -IB - notify") ;; *) exit 8 ;; esac
        case "$fault" in
            plaintext) test "$ALERT_FORMAT" = text ;;
            *) test "$ALERT_FORMAT" = json ;;
        esac
        log notice; exit ;;
    'compose '*)
        shift 7
        op=$1
        for unit in "$@"; do :; done
        case "$op" in
            version) [ "$fault" != no-compose ]; exit ;;
            ps)
                case "$*" in *-a* ) ;; *) [ -f "$f/active" ] || exit 0 ;; esac
                echo "$unit"; exit 0 ;;
        esac
        [ "$unit" = "$target" ] || exit 1 ;;
    'exec -i '*)
        if [ "$3" = library-worker ]; then shift 3; exec "$@"; fi
        cmp - "$BASE/gateway/probe_playback.py"
        case "$*" in
            *' - window')
                log window
                [ "$fault" != busy ] || exit 2
                if [ ! -e "$f/slot" ]; then touch "$f/slot"; echo 32
                elif [ "$fault" = later ]; then exit 2
                else echo 0; fi ;;
            *' - aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa') log playback; [ "$fault" != playback ] ;;
            *) exit 8 ;;
        esac
        exit ;;
    'inspect '*library-ldap) [ "$fault" != ldap ] && echo healthy; exit ;;
    'inspect '*library-worker) [ "$fault" != worker ] && echo running; exit ;;
    'image inspect '*) echo "id:$5"; exit 0 ;;
    'pull '*) log "pull $2"; exit 0 ;;
    'start '*) touch "$f/active"; log restart; exit 0 ;;
    'inspect '*) op=inspect; unit=$4 ;;
    *) exit 7 ;;
esac
case "$unit" in
    jellyfin) ref=jellyfin/jellyfin:$JELLYFIN_VERSION ;;
    moviepilot) ref=jxxghp/moviepilot-v3:$MOVIEPILOT_VERSION ;;
    openlist) ref=openlistteam/openlist:$OPENLIST_VERSION ;;
    nginx) ref=nginx:$NGINX_VERSION ;;
    *) exit 7 ;;
esac
case "$op" in
    inspect)
        if [ -s "$f/version" ]; then ref=$(cat "$f/version"); fi
        case "$3" in
            *Health*)
                if [ "$fault" = timeout ] && [ "${ref##*:}" = "$wanted" ]; then echo starting
                elif [ -f "$f/active" ]; then echo running; fi ;;
            *ExitCode*) [ ! -f "$f/active" ] && echo false:0 ;;
            *Config.Image*) echo "$ref" ;;
            *Mounts*)
                if [ "$fault" = mount ]; then echo wrong
                elif [ "$unit" = nginx ]; then echo "$BASE/gateway"
                elif [ "$unit" = openlist ]; then echo "${OPENLIST_DATA:-$f/$unit}"
                else echo "$f/$unit"; fi ;;
            *Image*)
                if [ "$fault" = drift ]; then echo stale; else echo "id:$ref"; fi ;;
            *) exit 9 ;;
        esac ;;
    stop) log stop; rm -f "$f/active" ;;
    up)
        log "up $ref"; echo "$ref" >"$f/version"
        case "$ref" in
            *:"$wanted")
                if [ "$unit" = openlist ]; then echo changed >"${OPENLIST_DATA:-$f/$unit}/db"
                elif [ "$unit" != nginx ]; then echo changed >"$f/$unit/db"; fi
                case "$fault" in
                    start|restore) exit 1 ;;
                    term) kill -TERM "$PPID" ;;
                esac ;;
            *) [ "$fault" != restore ] || exit 1 ;;
        esac
        touch "$f/active" ;;
    *) exit 9 ;;
esac
STUB
chmod +x bin/mock
for tool in docker netstat curl sleep cp stat; do ln -s mock bin/"$tool"; done

setup() {
    export target="$1" wanted="$2" fault="$3"
    rm -rf data
    mkdir -p "data/$1"
    echo original >"data/$1/db"
    touch data/active
    sed "s|^MEDIA_ROOT=.*|MEDIA_ROOT=$BASE/data|" deploy/media.env.example >priv/media.env
    : >operations
}
run() {
    rc=0
    sh deploy/media-upgrade.sh "$@" >out 2>&1 || rc=$?
    if grep -Eq 'PRIVATE|leak' out operations; then exit 1; fi
    printf 'case %s %s: %s\n' "$target" "$fault" "$rc"
}
fails() {
    run "$target" "$wanted"
    [ "$rc" != 0 ] && ! grep -q "=$wanted$" priv/media.env || exit 1
}
trap 'if [ "$?" -ne 0 ]; then cat out operations; fi' EXIT
for spec in 'openlist v4.3.0' 'jellyfin 12.4.1' 'nginx 1.32.2-alpine' 'moviepilot 3.4.2'; do
    # shellcheck disable=SC2086
    setup $spec ok
    run "$target" "$wanted"
    test "$rc" = 0
    grep -q "=$wanted$" priv/media.env
    test -e data/active && test ! -e priv/upgrade.pending || exit 1
    grep -qx 'sleep 32' operations
    grep -qx playback operations
    grep -qx notice operations
    case "$target" in
        nginx|jellyfin) test "$(grep -c '^roundtrip$' operations)" = 0 ;;
        *) test "$(grep -c '^roundtrip$' operations)" = 1 ;;
    esac
    if [ "$target" != nginx ]; then grep -qx original data/backup-*/data/db; fi
done
for fault in start timeout check playback backup term return; do
    setup moviepilot 3.4.2 "$fault"
    fails
    grep -qx original data/moviepilot/db
    grep -qx notice operations
    if [ "$fault" = timeout ]; then test "$(grep -c '^sleep 3$' operations)" = 59; fi
    test -f data/active
    if [ "$fault" = backup ]; then
        grep -qx restart operations
        test ! -e data/version
    else
        grep -qx 'up jxxghp/moviepilot-v3:3.4.0' operations
        grep -qx changed data/backup-*/failed/db
    fi
    if [ "$fault" = return ]; then
        test -e priv/upgrade.pending
        fails
        test "$(grep -c '^roundtrip$' operations)" = 1
        grep -qx original data/moviepilot/db
        rm priv/upgrade.pending
    else test ! -e priv/upgrade.pending; fi
done
setup moviepilot 3.4.2 restore
fails
grep -q 回退未完成 out
test -e priv/upgrade.pending
grep -qx original data/moviepilot/db
test ! -e data/active
rm priv/upgrade.pending
setup openlist v4.3.0 package
fails
test "$(grep -c '^stop$' operations)" = 0
grep -qx notice operations
for fault in no-compose ldap worker degraded drift busy later mount wildcard; do
    setup jellyfin 12.4.1 "$fault"
    fails
    test ! -e data/version
    test "$(grep -c '^stop$' operations)" = 0
done
setup nginx latest invalid-tag
fails
setup nginx 1.32.2-alpine weekly
run check
test "$rc" = 0
grep -q 'openlist v4.2.2 / v4.3.0.*jellyfin 12.4 / 12.4.1.*nginx 1.31.11-alpine / 1.32.2-alpine.*moviepilot 3.4.0 / 3.4.2' out
test "$(cat operations)" = notice
setup nginx 1.32.2-alpine plaintext
echo ALERT_FORMAT=text >>priv/media.env
run check
test "$rc" = 0
test "$(cat operations)" = notice
setup nginx 1.32.2-alpine bad-format
echo ALERT_FORMAT=bad >>priv/media.env
run check
test "$rc" != 0
test ! -s operations
setup nginx 1.32.2-alpine registry
run check
test "$rc" != 0
grep -q 未知 out
test "$(cat operations)" = notice

setup openlist v4.3.0 playback
mkdir -p imported
mv data/openlist imported/data
echo "OPENLIST_DATA=$BASE/imported/data" >>priv/media.env
fails
grep -qx original imported/data/db
grep -qx changed data/backup-*/failed/db
test ! -e data/openlist
echo "BusyBox checks passed"
