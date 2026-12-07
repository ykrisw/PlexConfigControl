#!/bin/sh
# Read-only inventory for the named physical QNAP. Run as root.
set -eu

[ "$(id -u)" = 0 ] || { printf '%s\n' 'Run this audit with sudo.' >&2; exit 1; }
if [ "$#" != 3 ]; then
    printf '%s\n' 'Arguments: exact installation dataset, Plex installation path and archive directory.' >&2
    exit 2
fi
dataset=$1
plex=$2
archives=$3
case "$dataset" in zpool*/zfs*) ;; *) exit 2 ;; esac
case "$plex" in /share/*/.qpkg/PlexMediaServer) ;; *) exit 2 ;; esac
case "$archives" in /share/*) ;; *) exit 2 ;; esac
pool_mount=$(/sbin/zfs get -H -o value mountpoint "$dataset")
case "$pool_mount" in /share/*) ;; *) exit 2 ;; esac
[ "$plex" = "$pool_mount/.qpkg/PlexMediaServer" ] || exit 2
pcc="$pool_mount/.qpkg/PCC"

incomplete=0
missing_read() {
    printf 'INCOMPLETE %s\n' "$1"
    incomplete=1
}
section() { printf '\n[%s]\n' "$1"; }
entry() {
    if [ -e "$1" ] || [ -L "$1" ]; then ls -ld "$1"; fi
}
limited_find() {
    root=$1
    shift
    if [ -d "$root" ] && [ ! -L "$root" ]; then
        find "$root" -maxdepth 1 "$@" -print || missing_read "$root"
    fi
}

section 'QPKG registration and service configuration'
# Read the registry once. Only allowlisted properties are printed, never WebUI
# (which may contain the first-run secret).
if registration=$(awk '
    /^[[:space:]]*\[/ {
        pcc=($0 ~ /^[[:space:]]*\[PCC\][[:space:]]*$/)
        if (pcc) print "PCC section present"
        next
    }
    pcc && /=/ {
        key=substr($0,1,index($0,"=")-1)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", key)
        if (key ~ /^(Install_Path|Version|Enable|Shell|Pid_File|Web_Port|Web_SSL_Port)$/) {
            value=substr($0,index($0,"=")+1)
            sub(/^[[:space:]]+/, "", value)
            print key, value
        }
    }
' /etc/config/qpkg.conf); then
    if [ -n "$registration" ]; then printf '%s\n' "$registration"; else printf '%s\n' 'PCC section absent'; fi
else
    registration=
    missing_read 'QPKG registry read failed'
fi

section 'Active installation, autostart, and icons'
entry "$pcc"
entry /etc/init.d/PCC.sh
limited_find /etc/rcS.d -name 'QS*PCC'
limited_find /etc/rcK.d -name 'QK*PCC'
for path in /etc/rcS.d/QS*PCC /etc/rcK.d/QK*PCC; do entry "$path"; done
for icon in PCC.gif PCC_80.gif PCC_gray.gif; do entry "/home/httpd/RSS/images/$icon"; done
for path in "$pcc/var" "$pcc/var/owner" "$pcc/var/panel" "$pcc/var/ipc"; do
    limited_find "$path" -name '*'
done
for config in /etc/config/crontab /etc/crontab; do
    if [ -r "$config" ]; then
        awk '/(^|[^[:alnum:]_])(PCC\.sh|\.qpkg\/PCC\/|plexconfigcontrol)([^[:alnum:]_]|$)/ {print FILENAME ": matching line " FNR}' "$config"
    fi
done
for directory in /etc/config /etc/cron.d /tmp /var/run "$pool_mount/.qpkg"; do
    limited_find "$directory" \( -iname '*pcc*' -o -iname '*plexconfigcontrol*' \)
done

section 'Active Plex data and archive workspaces (candidates only)'
entry "$plex/Library/Plex Media Server"
if [ -d "$plex/Library" ] && [ ! -L "$plex/Library" ]; then
    find "$plex/Library" -maxdepth 2 -name '.pcc-*' -print || missing_read "$plex/Library"
else
    missing_read "$plex/Library absent or not a real directory"
fi
if [ -d "$archives" ] && [ ! -L "$archives" ]; then
    ls -la "$archives" || missing_read "$archives"
else
    missing_read "$archives absent or not a real directory"
fi
entry /share/homes/ykrisw/pcc-qnap-snapshot47.py

section 'Processes (PID and relationship only)'
# Match complete package-root arguments even when the executable is supplied
# by the system. Print no command line fields. Derive descendants via PPid.
{
    for proc in /proc/[0-9]*; do
        pid=${proc##*/}
        ppid=$(awk '/^PPid:/ { print $2; exit }' "$proc/status" 2>/dev/null) || continue
        target=$(readlink "$proc/exe" 2>/dev/null) || target=
        role=other
        case "$target" in
            "$pcc/"*) role=PCC ;;
            "$plex/"*) role=Plex ;;
        esac
        if [ "$role" = other ] && [ -r "$proc/cmdline" ]; then
            if tr '\000' '\n' < "$proc/cmdline" 2>/dev/null | awk -v root="$pcc/" '
                index($0,root)==1 {found=1} END {exit !found}'; then
                role=PCC
            fi
        fi
        printf '%s %s %s\n' "$pid" "$ppid" "$role"
    done
} | awk '
    { parent[$1]=$2; role[$1]=$3 }
    END {
        for (pid in role) {
            if (role[pid]!="other") {print pid, role[pid]; continue}
            depth=0
            for (p=parent[pid]; p>1 && p in role && p!=parent[p] && depth<1024; p=parent[p]) {
                depth++
                if (role[p]=="PCC") {print pid, "PCC descendant"; break}
            }
        }
    }'
section 'TCP listeners (default PCC port and configured PCC ports)'
web=$(printf '%s\n' "$registration" | awk '$1=="Web_Port" {print $2; exit}')
ssl=$(printf '%s\n' "$registration" | awk '$1=="Web_SSL_Port" {print $2; exit}')
if command -v netstat >/dev/null 2>&1; then
    listeners=$(netstat -lnt) || { listeners=; missing_read 'netstat failed'; }
    printf '%s\n' "$listeners" | awk -v web="$web" -v ssl="$ssl" '
        {count=split($4, address, ":"); p=address[count]}
        p != "" && (p=="8443" || p==web || p==ssl) {print}'
else
    missing_read 'netstat unavailable'
fi

section 'ZFS snapshots (inventory, no snapshot directories opened)'
/sbin/zfs list -H -t snapshot -o name,guid,used,creation -r "$dataset" ||
    missing_read 'ZFS snapshot inventory failed'

section 'Scope limits'
printf '%s\n' \
    'Native QNAP snapshot inventory and server-side SID validity require separate authorized evidence.' \
    'Candidates are observations. Their names alone do not prove PCC ownership.' \
    'No files inside snapshots, file contents, credentials, or session tokens were read for this report.'

printf 'Local audit incomplete: %s\n' "$incomplete"
exit "$incomplete"
