#!/bin/sh
# Production installer entry point. No deployment occurs before explicit confirmation.
set -eu
stage() {
    if [ "${PCC_SETUP_PROTOCOL:-0}" = 1 ]; then
        printf '\nPCC_SETUP_EVENT:{"type":"stage","code":"%s"}\n' "$1"
    fi
}
update_only=no
if [ "${1-}" = '--import-update' ] && [ "$#" -eq 3 ]; then
    update_only=yes
    panel=$2
    worker=$3
else
    if [ "$#" -lt 1 ]; then
        printf 'Użycie: sudo sh deploy/install.sh /ścieżka/do/ustawienia.json\n' >&2
        exit 2
    fi
    case "$1" in
        /*) config=$1 ;;
        *) config=$PWD/$1 ;;
    esac
    shift
    for option do
        case "$option" in
            --confirmed|--managed-private) ;;
            *) exit 2 ;;
        esac
    done
    : "${PCC_INSTANCE:?The installer has no PCC ownership identity}"
    panel=plexconfigcontrol:pcc-$PCC_INSTANCE
    worker=plexconfigcontrol-worker:pcc-$PCC_INSTANCE
fi
[ "$(id -u)" -eq 0 ] || { printf 'Uruchom instalator jako administrator TrueNAS.\n' >&2; exit 1; }
cd "$(dirname "$0")/.."
if [ "$update_only" = no ]; then
    [ -r "$config" ] || { printf 'Nie można odczytać pliku ustawień.\n' >&2; exit 1; }
    [ "$(midclt call app.query '[["name","=","plexconfigcontrol"]]' '{"select":["name"]}')" = '[]' ] || {
        printf '%s\n' 'Aplikacja plexconfigcontrol już istnieje lub nie udało się odczytać jej stanu.' >&2
        exit 1
    }
fi
runtime=$(python3 -m plexconfigcontrol.plex_runtime)
IFS=' ' read -r plex sqlite _ <<EOF
$runtime
EOF
initializer=$PWD/design/truenas-installation/initialize-plex-sqlite.sh
printf 'Wykryto Plex SQLite %s w obrazie %s\n' "$sqlite" "$plex"
printf '%s\n' 'Importowanie zweryfikowanych obrazów PlexConfigControl.'
stage IMPORT_IMAGES
python3 -m plexconfigcontrol.image_bundle load "$panel" "$worker"
stage CHECK_RUNTIME
cache=pcc-probe-$(python3 -c 'from uuid import uuid4; print(uuid4().hex)')
[ "$(python3 -m plexconfigcontrol.image_bundle probe-create "$cache")" = "$cache" ]
trap 'python3 -m plexconfigcontrol.image_bundle probe-remove "$cache" >/dev/null 2>&1 || true' EXIT
printf '%s\n' 'Sprawdzanie zgodności Plex SQLite i procesu wykonującego kopie.'
docker run --rm --network none --read-only --user 0:0 --cap-drop ALL \
    --security-opt no-new-privileges:true --env "PCC_SQLITE_VERSION=$sqlite" \
    --tmpfs /config:ro --tmpfs /transcode:ro --mount "source=$cache,target=/runtime" \
    --mount "type=bind,source=$initializer,target=/pcc-init.sh,readonly" \
    --entrypoint /bin/sh "$plex" /pcc-init.sh
docker run --rm --network none --read-only --tmpfs /tmp \
    --security-opt no-new-privileges:true --cap-drop ALL \
    --cap-add SETUID --cap-add SETGID --cap-add SETPCAP \
    --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --cap-add FSETID \
    --mount "source=$cache,target=/opt/pcc-plex,readonly" \
    --env PCC_PLEX_RUNTIME=/opt/pcc-plex/files \
    "$worker" --check-runtime --panel-uid 568 --plex-sqlite /usr/local/bin/pcc-plex-sqlite \
    --sqlite-version "$sqlite"
python3 -m plexconfigcontrol.image_bundle probe-remove "$cache" >/dev/null
trap - EXIT
[ "$update_only" = no ] || exit 0
stage REGISTER_APP
printf '%s\n' 'Rejestracja w TrueNAS Apps i sprawdzanie gotowości panelu.'
exec python3 -m plexconfigcontrol.host_install "$config" \
    --panel-image "$panel" --worker-image "$worker" --sqlite-version "$sqlite" \
    --plex-runtime "$runtime" --install "$@"
