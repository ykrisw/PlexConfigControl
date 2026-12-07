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

section() { printf '\n[%s]\n' "$1"; }
entry() {
    if [ -e "$1" ] || [ -L "$1" ]; then ls -ld "$1"; fi
}
limited_find() {
    root=$1
    shift
    if [ -d "$root" ] && [ ! -L "$root" ]; then
        find "$root" -maxdepth 1 "$@" -print || printf 'INCOMPLETE %s\n' "$root"
    fi
}

section 'QPKG registration and service configuration'
for key in Install_Path Version Enable Shell Pid_File Web_Port Web_SSL_Port; do
    setting=$(/sbin/getcfg PCC "$key" -f /etc/config/qpkg.conf)
    printf '%s %s\n' "$key" "${setting:+$setting}"
done
awk '/^\[PCC\][[:space:]]*$/ { print "PCC section present" }' /etc/config/qpkg.conf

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
limited_find "$plex/Library" -name '.pcc-*'
limited_find "$archives" \( -name 'PlexConfig_*.tar.gz' -o -name '*.tmp' -o -name '.pcc-*' -o -name Logs \)
entry /share/homes/ykrisw/pcc-qnap-snapshot47.py

section 'Processes (PID and executable only)'
for proc in /proc/[0-9]*; do
    target=$(readlink "$proc/exe" 2>/dev/null) || continue
    case "$target" in
        "$pcc/"*|"$plex/"*)
            printf '%s %s\n' "${proc##*/}" "$target" ;;
    esac
done
section 'TCP listeners (default PCC port and configured PCC ports)'
web=$(/sbin/getcfg PCC Web_Port -f /etc/config/qpkg.conf)
ssl=$(/sbin/getcfg PCC Web_SSL_Port -f /etc/config/qpkg.conf)
if command -v netstat >/dev/null 2>&1; then
    listeners=$(netstat -lnt) || { listeners=; printf '%s\n' 'INCOMPLETE netstat failed'; }
    printf '%s\n' "$listeners" | awk -v web="$web" -v ssl="$ssl" '
        {count=split($4, address, ":"); p=address[count]}
        p != "" && (p=="8443" || p==web || p==ssl) {print}'
else
    printf '%s\n' 'INCOMPLETE netstat unavailable'
fi

section 'ZFS snapshots (inventory, no snapshot directories opened)'
/sbin/zfs list -H -t snapshot -o name,guid,used,creation -r "$dataset" ||
    printf '%s\n' 'INCOMPLETE ZFS snapshot inventory failed'

section 'Scope limits'
printf '%s\n' \
    'Native QNAP snapshot inventory and server-side SID validity require separate authorized evidence.' \
    'Candidates are observations. Their names alone do not prove PCC ownership.' \
    'No files inside snapshots, file contents, credentials, or session tokens were read for this report.'
