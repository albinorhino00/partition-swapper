#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Assemble the hybrid (BIOS + UEFI/Secure Boot) ISO from a prepared iso/ tree.
#   iso/casper/{vmlinuz,initrd,filesystem.squashfs}   must already exist
# Needs: xorriso grub-pc-bin mtools dosfstools e2fsprogs, and the signed
#        shim/grub binaries (shim-signed, grub-efi-amd64-signed .debs extracted)
set -euo pipefail
WORK=${WORK:-/tmp/live}
SIGNED=${SIGNED:-/tmp/debs/x/usr/lib}
OUT=${OUT:-$WORK/partitionswapper-live.iso}
STATE_MB=${STATE_MB:-64}
cd "$WORK"

# ---- GRUB menu (shared by BIOS and UEFI)
cat > iso/boot/grub/grub.cfg <<'EOF'
set timeout=5
set default=0
insmod all_video
menuentry "Partition Swapper (desktop)" {
    linux  /casper/vmlinuz boot=casper noprompt quiet loglevel=3 splash=off consoleblank=0 console=ttyS0,115200 console=tty0 ---
    initrd /casper/initrd
}
menuentry "Partition Swapper (text mode)" {
    linux  /casper/vmlinuz boot=casper noprompt quiet loglevel=3 n2e_text consoleblank=0 console=ttyS0,115200 console=tty0 ---
    initrd /casper/initrd
}
menuentry "Partition Swapper (desktop, safe graphics / nomodeset)" {
    linux  /casper/vmlinuz boot=casper noprompt nomodeset loglevel=3 consoleblank=0 console=ttyS0,115200 console=tty0 ---
    initrd /casper/initrd
}
menuentry "Partition Swapper (verbose boot, text mode)" {
    linux  /casper/vmlinuz boot=casper noprompt n2e_text consoleblank=0 console=ttyS0,115200 console=tty0 ---
    initrd /casper/initrd
}
EOF

# ---- BIOS: El Torito + hybrid MBR
cp /usr/lib/grub/i386-pc/*.mod /usr/lib/grub/i386-pc/*.lst iso/boot/grub/i386-pc/
grub-mkimage -O i386-pc-eltorito -p /boot/grub -o iso/boot/grub/i386-pc/eltorito.img \
    biosdisk iso9660 part_msdos part_gpt normal search search_fs_file configfile \
    linux echo test ls cat gzio all_video gfxterm
# ---- UEFI: signed shim -> signed GRUB (works with Secure Boot on)
for d in iso/EFI/boot; do
    cp "$SIGNED/shim/shimx64.efi.dualsigned" $d/bootx64.efi
    cp "$SIGNED/shim/mmx64.efi" $d/mmx64.efi
    cp "$SIGNED/grub/x86_64-efi-signed/gcdx64.efi.signed" $d/grubx64.efi
done
rm -f efi.img; mkfs.msdos -C -n ESP efi.img 8192 >/dev/null
mmd -i efi.img ::/EFI ::/EFI/boot ::/EFI/ubuntu
mcopy -i efi.img iso/EFI/boot/bootx64.efi iso/EFI/boot/mmx64.efi iso/EFI/boot/grubx64.efi ::/EFI/boot/
printf 'search --file --set=root /.disk/info\nset prefix=($root)/boot/grub\nconfigfile $prefix/grub.cfg\n' > esp-grub.cfg
mcopy -i efi.img esp-grub.cfg ::/EFI/boot/grub.cfg
mcopy -i efi.img esp-grub.cfg ::/EFI/ubuntu/grub.cfg

# ---- small writable partition that keeps the converter's progress (resume!)
rm -f state.img; truncate -s ${STATE_MB}M state.img
mkfs.ext4 -q -L N2ESTATE -m 0 state.img

rm -f "$OUT"
xorriso -as mkisofs -r -V "PARTITIONSWAPPER" -o "$OUT" -J -joliet-long -l \
    --grub2-mbr /usr/lib/grub/i386-pc/boot_hybrid.img \
    -partition_offset 16 --mbr-force-bootable \
    -append_partition 2 0xef efi.img \
    -append_partition 3 0x83 state.img \
    -c /boot.catalog \
    -b /boot/grub/i386-pc/eltorito.img -no-emul-boot -boot-load-size 4 -boot-info-table --grub2-boot-info \
    -eltorito-alt-boot -e --interval:appended_partition_2::: -no-emul-boot \
    iso
sha256sum "$OUT" > "$OUT.sha256"
ls -la "$OUT"
