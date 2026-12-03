#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# burn-usb.sh - write partitionswapper-live.iso to a USB stick (Linux or macOS).
#   sudo sh burn-usb.sh [path/to/partitionswapper-live.iso]
# EVERYTHING on the chosen USB stick is erased. Only USB/external disks are offered.
set -eu

fail() { echo "ERROR: $*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || fail "run with sudo"

HERE=$(cd "$(dirname "$0")" && pwd)
ISO=${1:-}
if [ -z "$ISO" ]; then
    ISO=$(ls -t "$HERE"/partitionswapper-live*.iso "$HOME"/Downloads/partitionswapper-live*.iso 2>/dev/null | head -1 || true)
fi
if [ -z "$ISO" ]; then
    # downloaded in parts? join partitionswapper-live.iso.part1, .part2, ...
    for dir in "$HERE" "$HOME/Downloads"; do
        if [ -f "$dir/partitionswapper-live.iso.part1" ]; then
            echo "Joining parts in $dir ..."
            i=1; : > "$dir/partitionswapper-live.iso"
            while [ -f "$dir/partitionswapper-live.iso.part$i" ]; do
                cat "$dir/partitionswapper-live.iso.part$i" >> "$dir/partitionswapper-live.iso"; i=$((i + 1))
            done
            ISO="$dir/partitionswapper-live.iso"; break
        fi
    done
fi
[ -n "$ISO" ] && [ -f "$ISO" ] || fail "image not found; pass the path to partitionswapper-live.iso"
SIZE=$(wc -c < "$ISO" | tr -d ' ')
echo "Image: $ISO ($((SIZE / 1048576)) MB)"

if [ -f "$ISO.sha256" ]; then
    want=$(cut -d' ' -f1 < "$ISO.sha256")
    if command -v sha256sum >/dev/null; then have=$(sha256sum "$ISO" | cut -d' ' -f1)
    else have=$(shasum -a 256 "$ISO" | cut -d' ' -f1); fi
    [ "$want" = "$have" ] || fail "checksum mismatch - download the image again"
    echo "Checksum OK"
fi

OS=$(uname -s)
echo
if [ "$OS" = Darwin ]; then
    diskutil list external physical
    printf "\nDisk to ERASE and write (e.g. disk4): "; read -r D
    D=${D#/dev/}
    diskutil info "/dev/$D" | grep -Eq 'Removable Media:.*(Removable|Yes)|Protocol:.*USB|Device Location:.*External' \
        || fail "/dev/$D does not look like an external/USB disk"
    TARGET=/dev/r$D
else
    lsblk -d -o NAME,SIZE,MODEL,TRAN,RM | awk 'NR==1 || $0 ~ /usb/'
    printf "\nDisk to ERASE and write (e.g. sdb): "; read -r D
    D=${D#/dev/}
    [ "$(lsblk -dno TRAN "/dev/$D" 2>/dev/null)" = usb ] || fail "/dev/$D is not a USB disk"
    TARGET=/dev/$D
fi

printf "ALL DATA on /dev/%s will be destroyed. Type ERASE to continue: " "$D"; read -r ok
[ "$ok" = ERASE ] || fail "cancelled"

if [ "$OS" = Darwin ]; then
    diskutil unmountDisk "/dev/$D"
    dd if="$ISO" of="$TARGET" bs=4m
else
    for p in $(lsblk -lnpo NAME "/dev/$D"); do umount "$p" 2>/dev/null || true; done
    dd if="$ISO" of="$TARGET" bs=4M conv=fsync oflag=direct status=progress
fi
sync

echo "Verifying..."
if cmp -n "$SIZE" "$ISO" "$TARGET"; then echo "Verified OK"; else fail "verification failed - try another stick"; fi
[ "$OS" = Darwin ] && diskutil eject "/dev/$D" || true
echo
echo "Done. Boot the computer from this USB stick (Secure Boot can stay on)."
