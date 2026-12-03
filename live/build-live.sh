#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Build the Partition Swapper live USB image from scratch on Ubuntu 24.04 (run as root).
#   sudo ./build-live.sh            -> ./out/partitionswapper-live.iso
# Needs internet access to archive.ubuntu.com.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=${SRC:-$HERE}                       # folder with partitionswapper.py, n2e-menu, n2e-gui, make-iso.sh, icons/
WORK=${WORK:-/tmp/n2e-build}
OUTDIR=${OUTDIR:-$HERE/out}
SUITE=noble
MIRROR=http://archive.ubuntu.com/ubuntu

apt-get install -y debootstrap squashfs-tools xorriso grub-pc-bin mtools dosfstools e2fsprogs
mkdir -p "$WORK" "$OUTDIR"
cd "$WORK"

# ---- signed boot loaders (Secure Boot)
mkdir -p debs && (cd debs && apt-get download shim-signed grub-efi-amd64-signed \
    && for f in *.deb; do dpkg-deb -x "$f" x; done)

# ---- root filesystem
if [ ! -x chroot/bin/bash ]; then
    debootstrap --variant=minbase --include=systemd-sysv,udev,kmod $SUITE chroot $MIRROR
fi
cat > chroot/etc/apt/sources.list <<EOF
deb $MIRROR $SUITE main universe
deb $MIRROR $SUITE-updates main universe
deb http://security.ubuntu.com/ubuntu $SUITE-security main universe
EOF
printf '#!/bin/sh\nexit 101\n' > chroot/usr/sbin/policy-rc.d; chmod +x chroot/usr/sbin/policy-rc.d
for d in proc sys dev dev/pts; do mount --bind /$d chroot/$d; done
trap 'for d in dev/pts dev sys proc; do umount chroot/$d 2>/dev/null || true; done' EXIT
chroot chroot apt-get update
# newest generic kernel, without the big firmware/microcode bundles (not needed for disks)
KVER=$(chroot chroot apt-cache depends linux-image-generic | sed -n 's/.*Depends: linux-image-\(.*generic\)$/\1/p' | head -1)
DEBIAN_FRONTEND=noninteractive chroot chroot apt-get install -y --no-install-recommends \
    linux-image-$KVER linux-modules-extra-$KVER initramfs-tools casper zstd \
    ntfs-3g exfatprogs btrfs-progs xfsprogs python3 fdisk gdisk parted util-linux mount e2fsprogs dosfstools \
    nano less pv smartmontools console-setup kbd locales ca-certificates
# ---- graphical desktop: Xorg + lightweight XFCE + Tk for the converter app
DEBIAN_FRONTEND=noninteractive chroot chroot apt-get install -y --no-install-recommends \
    xserver-xorg-core xserver-xorg-video-all xserver-xorg-input-libinput xinit x11-xserver-utils \
    xfce4-session xfwm4 xfce4-panel xfdesktop4 xfce4-settings xfconf thunar xfce4-terminal \
    xfce4-notifyd mousepad gparted dbus-x11 adwaita-icon-theme librsvg2-common \
    fonts-dejavu-core fonts-inter python3-tk

# ---- our programs + auto-start menu on screen 1
PY_SRC="$SRC/partitionswapper.py"
[ -f "$PY_SRC" ] || PY_SRC="$HERE/../src/partitionswapper.py"   # repository layout
install -m755 "$PY_SRC" chroot/usr/local/bin/partitionswapper.py
for old in ntfs2exfat.py partconvert.py diskswitcher.py; do      # old names keep working
    rm -f chroot/usr/local/bin/$old
    ln -s partitionswapper.py chroot/usr/local/bin/$old
done
# app icon (The Switch)
mkdir -p chroot/usr/share/partition-swapper
for sz in 16 32 64 128 256 512; do
    mkdir -p chroot/usr/share/icons/hicolor/${sz}x${sz}/apps
    install -m644 "$SRC/icons/partition-swapper-icon-$sz.png" chroot/usr/share/icons/hicolor/${sz}x${sz}/apps/partition-swapper.png
done
install -m644 "$SRC/icons/partition-swapper-icon-44.png" chroot/usr/share/partition-swapper/icon-44.png
install -m644 "$SRC/icons/partition-swapper-icon-128.png" chroot/usr/share/partition-swapper/icon-128.png
install -m755 "$SRC/n2e-menu"      chroot/usr/local/bin/n2e-menu
install -m755 "$SRC/n2e-gui"       chroot/usr/local/bin/n2e-gui
cat > chroot/usr/share/applications/n2e-gui.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Partition Swapper
Comment=Change a partition's format (NTFS, exFAT, ext4, ...) in place
Exec=/usr/local/bin/n2e-gui
Icon=partition-swapper
Terminal=false
Categories=System;
EOF
mkdir -p chroot/etc/xdg/autostart chroot/root/Desktop
cp chroot/usr/share/applications/n2e-gui.desktop chroot/etc/xdg/autostart/
for f in n2e-gui thunar gparted xfce4-terminal; do
    if [ -f chroot/usr/share/applications/$f.desktop ]; then
        install -m755 chroot/usr/share/applications/$f.desktop chroot/root/Desktop/
    fi
done
cat > chroot/root/.xinitrc <<'EOF'
xset s off -dpms s noblank
exec startxfce4
EOF
# calm, plain wallpaper instead of XFCE's default pattern
cat > chroot/usr/share/backgrounds/xfce/xfce-shapes.svg <<'EOF'
<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080" viewBox="0 0 1920 1080">
  <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
    <stop offset="0" stop-color="#0f172a"/><stop offset="1" stop-color="#1e293b"/></linearGradient></defs>
  <rect width="1920" height="1080" fill="url(#g)"/>
  <text x="960" y="560" text-anchor="middle" font-family="Inter, DejaVu Sans, sans-serif"
        font-size="44" font-weight="600" fill="#334155">Partition Swapper</text>
</svg>
EOF
# skip XFCE's first-run "which panel layout?" question
mkdir -p chroot/root/.config/xfce4/xfconf/xfce-perchannel-xml
# (top panel only: the default bottom dock has a web-browser launcher, and there is no browser)
sed '/<property name="panels" type="array">/,/panel-1/{/<value type="int" value="2"\/>/d}' \
   chroot/etc/xdg/xfce4/panel/default.xml \
   > chroot/root/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-panel.xml
echo n2e-live > chroot/etc/hostname
printf '127.0.0.1 localhost\n127.0.1.1 n2e-live\n' > chroot/etc/hosts
mkdir -p chroot/etc/systemd/system/getty@tty1.service.d
cat > chroot/etc/systemd/system/getty@tty1.service.d/autologin.conf <<'EOF'
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin root --noclear %I $TERM
EOF
cat > chroot/root/.bash_profile <<'EOF'
[ -f ~/.bashrc ] && . ~/.bashrc
if [ -z "$N2E_NOMENU" ] && [ "$(tty)" = /dev/tty1 ]; then
  setterm --blank 0 --powerdown 0 2>/dev/null
  # graphical desktop unless booted with the "text mode" entry;
  # if the desktop fails or is closed, fall back to the text menu
  if ! grep -qw n2e_text /proc/cmdline; then
    startx -- -nolisten tcp vt1 > /var/log/n2e-x.log 2>&1
  fi
  exec /usr/local/bin/n2e-menu
fi
EOF
printf '\n Partition Swapper live system. Run: n2e-menu   (or partitionswapper.py --help)\n\n' > chroot/etc/motd
echo "en_US.UTF-8 UTF-8" > chroot/etc/locale.gen
chroot chroot locale-gen
echo LANG=en_US.UTF-8 > chroot/etc/default/locale
chroot chroot passwd -d root
chroot chroot systemctl mask systemd-networkd-wait-online.service apt-daily.timer apt-daily-upgrade.timer || true
chroot chroot update-initramfs -u -k all
chroot chroot apt-get clean
find chroot/var/lib/apt/lists -type f -delete
find chroot/var/log -name '*.log' -type f -delete
find chroot/tmp -mindepth 1 -delete
: > chroot/etc/machine-id
rm -f chroot/usr/sbin/policy-rc.d chroot/var/lib/dbus/machine-id
for d in dev/pts dev sys proc; do umount chroot/$d; done
trap - EXIT

# ---- ISO tree
mkdir -p iso/casper iso/.disk iso/boot/grub/i386-pc iso/EFI/boot
cp chroot/boot/vmlinuz-$KVER iso/casper/vmlinuz
cp chroot/boot/initrd.img-$KVER iso/casper/initrd
echo "Partition Swapper Live 2.0 (Ubuntu 24.04 base) - Apps By Us" > iso/.disk/info
mksquashfs chroot iso/casper/filesystem.squashfs -noappend -comp xz -b 1M \
    -wildcards -e 'proc/*' 'sys/*' 'dev/*' 'run/*' 'tmp/*' 'boot/*'
du -sx --block-size=1 --exclude=proc --exclude=sys --exclude=dev --exclude=boot chroot \
    | cut -f1 > iso/casper/filesystem.size

WORK="$WORK" SIGNED="$WORK/debs/x/usr/lib" OUT="$OUTDIR/partitionswapper-live.iso" bash "$SRC/make-iso.sh"
echo "Built: $OUTDIR/partitionswapper-live.iso"
