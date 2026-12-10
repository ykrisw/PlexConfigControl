#!/bin/bash
# Exercise the exact Linux ZIP on a disposable distribution with Xvfb.
set -euo pipefail
cat /etc/os-release
uname -m
getconf GNU_LIBC_VERSION
case "$1" in
    apt)
        apt-get update -qq
        DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
            xvfb unzip libx11-6 libxext6 libxrender1 libxft2 libfontconfig1 fonts-dejavu-core util-linux
        ;;
    dnf)
        dnf install -y -q xorg-x11-server-Xvfb unzip libX11 libXext libXrender libXft fontconfig dejavu-sans-fonts util-linux
        ;;
    zypper)
        zypper --non-interactive install --no-recommends xorg-x11-server-Xvfb unzip \
            libX11-6 libXext6 libXrender1 libXft2 fontconfig dejavu-fonts util-linux
        ;;
    pacman)
        pacman -Syu --noconfirm --needed xorg-server-xvfb unzip libx11 libxext libxrender libxft fontconfig ttf-dejavu util-linux
        ;;
    *) exit 2 ;;
esac
scratch=$(mktemp -d)
Xvfb :92 -screen 0 1280x1024x24 -nolisten tcp >"$scratch/xvfb.log" 2>&1 &
display_pid=$!
trap 'kill "$display_pid" 2>/dev/null || true; rm -rf -- "$scratch"' EXIT
for attempt in {1..50}; do
    if test -S /tmp/.X11-unix/X92; then break; fi
    sleep 0.2
done
test -S /tmp/.X11-unix/X92 || { cat "$scratch/xvfb.log"; exit 1; }
export DISPLAY=:92
unzip -q /candidate/PlexConfigControl_TrueNAS_v1.6.8_Linux_x86-64.zip -d "$scratch"
install -d -m 0700 -o 65534 -g 65534 "$scratch/results"
chmod 0755 "$scratch"
# Run with a normal UID and without any impersonated root access.
timeout 120 setpriv --reuid 65534 --regid 65534 --clear-groups --no-new-privs \
    "$scratch/PlexConfigControl Setup" --distribution-test "$scratch/results/result" verified
grep -Fx verified "$scratch/results/result"
