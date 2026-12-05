#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Apps By Us LLC - Partition Swapper
"""
partitionswapper.py - convert a partition from one filesystem to another IN PLACE,
in passes, without a second drive to hold the files.

  From (source): NTFS, ext2 / ext3 / ext4, btrfs        (filesystems that can be shrunk)
  To   (target): exFAT, NTFS, ext4, btrfs, XFS, FAT32   (filesystems that can be grown)

  exFAT, FAT32 and XFS can't be a *source*: no reliable tool can shrink them.

How it works (repeated until the source is empty):

    [ SOURCE .............used.......free ]          start
    [ SOURCE used ][        free          ]          1. shrink source
    [      free         ][ SOURCE used    ]          2. slide source to the end
    [ TARGET (small)    ][ SOURCE used    ]          3. create / grow target
    [ TARGET files moved][ SOURCE less    ]          4. move files (copy, verify, delete)
         ...until the source is empty; then it is deleted and
    [ TARGET ............................... ]          the target fills the whole space

"Working space" (--chunk-gb, minimum 25 GB) is how much room each pass works
with. Bigger = fewer passes = faster; it can't exceed the source's free space.

exFAT and FAT32 can't normally be grown, so they are formatted ONCE at their
final full size in a sparse image; only their metadata is written to the small
partition and the boot sector records a smaller size. Growing then only means
raising that size (the FAT / bitmap were already sized for the whole volume).

Every step is checkpointed so the run can be resumed (`resume`) after a crash or
power cut, including mid-way through sliding the source partition.

    sudo partitionswapper.py start /dev/sdX 1 --to exfat --chunk-gb 100 --state-dir DIR
    sudo partitionswapper.py resume --state-dir DIR
    sudo partitionswapper.py status --state-dir DIR

!!! BACK UP YOUR DATA FIRST. This rewrites the partition table and moves raw
!!! data. A bug, a bad sector, or a hardware fault can destroy the whole drive.
"""

import argparse
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time

MiB = 1024 * 1024
GB = 1000 ** 3
MIN_CHUNK_GB = 25
PARTIAL = ".pc-partial"
GPT_BASIC = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"
GPT_LINUX = "0FC63DAF-8483-4772-8E79-3D69D8477DE4"

# source kinds (blkid TYPE -> kind)
SOURCE_KINDS = {"ntfs": "ntfs", "ext2": "ext", "ext3": "ext", "ext4": "ext", "btrfs": "btrfs"}
NOT_SOURCE = {"exfat": "exFAT can't be shrunk by any available tool",
              "vfat": "FAT can't be shrunk reliably (fatresize is unsafe)",
              "xfs": "XFS can't be shrunk",
              "hfsplus": "HFS+ can't be resized on Linux",
              "apfs": "APFS isn't supported on Linux",
              "f2fs": "F2FS can't be shrunk safely",
              "swap": "swap holds no files - just delete and recreate it"}

TARGETS = {
    #         label-max  posix  windows-names  max-file          gpt        mbr   pretty
    "exfat": dict(lab=11, posix=False, win=True, maxfile=None, gpt=GPT_BASIC, mbr="7",
                  name="exFAT", fsck=["fsck.exfat", "-n"]),
    "fat32": dict(lab=11, posix=False, win=True, maxfile=4 * 1024**3 - 1, gpt=GPT_BASIC, mbr="c",
                  name="FAT32", fsck=["fsck.fat", "-n"]),
    "ntfs":  dict(lab=32, posix=False, win=True, maxfile=None, gpt=GPT_BASIC, mbr="7",
                  name="NTFS", fsck=None),
    "ext4":  dict(lab=16, posix=True, win=False, maxfile=None, gpt=GPT_LINUX, mbr="83",
                  name="ext4", fsck=["e2fsck", "-f", "-n"]),
    "btrfs": dict(lab=255, posix=True, win=False, maxfile=None, gpt=GPT_LINUX, mbr="83",
                  name="btrfs", fsck=["btrfs", "check", "--readonly"]),
    "xfs":   dict(lab=12, posix=True, win=False, maxfile=None, gpt=GPT_LINUX, mbr="83",
                  name="XFS", fsck=["xfs_repair", "-n"]),
}
SKIP_TOP = {
    "ntfs": {"system volume information", "$recycle.bin", "recycler",
             "pagefile.sys", "hiberfil.sys", "swapfile.sys"},
    "ext": {"lost+found"},
    "btrfs": set(),
}
WIN_BAD = set('<>:"\\|?*') | {chr(i) for i in range(32)}
WIN_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | \
               {f"LPT{i}" for i in range(1, 10)}

STATE_DIR = None


# --------------------------------------------------------------------------- utils

def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    if STATE_DIR:
        with open(os.path.join(STATE_DIR, "partitionswapper.log"), "a") as f:
            f.write(line + "\n")


def die(msg):
    log("ERROR: " + msg)
    sys.exit(1)


def run(cmd, input=None, check=True, capture=True, ok_codes=(0,)):
    log("$ " + " ".join(cmd))
    try:
        p = subprocess.run(cmd, input=input, text=True,
                           stdout=subprocess.PIPE if capture else None,
                           stderr=subprocess.STDOUT if capture else None)
    except FileNotFoundError:
        if check:
            die(f"command not found: {cmd[0]}")
        return ""
    if check and p.returncode not in ok_codes:
        die(f"command failed ({p.returncode}): {' '.join(cmd)}\n{p.stdout or ''}")
    return p.stdout or ""


def human(n):
    for u in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or u == "TiB":
            return f"{n:.1f} {u}"
        n /= 1024


def align_up(x, a):
    return (x + a - 1) // a * a


def align_down(x, a):
    return x // a * a


class State(dict):
    path = None

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        dfd = os.open(os.path.dirname(self.path), os.O_RDONLY)
        os.fsync(dfd)
        os.close(dfd)

    @classmethod
    def load(cls, state_dir):
        s = cls()
        s.path = os.path.join(state_dir, "state.json")
        if os.path.exists(s.path):
            with open(s.path) as f:
                s.update(json.load(f))
        return s


# ---------------------------------------------------------------- partition table

def pt(disk):
    return json.loads(run(["sfdisk", "--json", disk]))["partitiontable"]


def part_by_start(disk, start):
    for p in pt(disk).get("partitions", []):
        if p["start"] == start:
            return p
    return None


def part_num(node):
    return int(re.search(r"(\d+)$", node).group(1))


def sfdisk_set(disk, num, start, size):
    run(["sfdisk", "--no-reread", "--no-tell-kernel", "--wipe", "never",
         "--wipe-partitions", "never", "-N", str(num), disk],
        input=f"{start},{size}\n")
    reread(disk)


def reread(disk):
    # nothing on this disk is mounted whenever we get here, so a full re-read is safe
    subprocess.run(["blockdev", "--rereadpt", disk],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run(["udevadm", "settle"], check=False)
    if not kernel_matches(disk):
        run(["partx", "-d", disk], check=False)
        run(["partx", "-a", disk], check=False)
        run(["udevadm", "settle"], check=False)
        if not kernel_matches(disk):
            die("kernel did not pick up the new partition table; reboot the live system "
                "and run `resume`")
    run(["blockdev", "--flushbufs", disk], check=False)
    time.sleep(1)
    ensure_nodes(disk)


def kernel_matches(disk):
    t = pt(disk)
    ss = t.get("sectorsize", 512)
    want = {part_num(p["node"]): (p["start"] * ss // 512, p["size"] * ss // 512)
            for p in t.get("partitions", [])}
    base = os.path.basename(disk)
    sysd = f"/sys/block/{base}"
    have = {}
    for e in os.listdir(sysd):
        pf = os.path.join(sysd, e, "partition")
        if e.startswith(base) and os.path.exists(pf):
            rd = lambda n: int(open(os.path.join(sysd, e, n)).read())
            have[rd("partition")] = (rd("start"), rd("size"))
    return want == have


def ensure_nodes(disk):
    """Create missing /dev nodes for partitions (only needed where udev is absent)."""
    base = os.path.basename(disk)
    sysd = f"/sys/block/{base}"
    if not os.path.isdir(sysd):
        return
    for e in os.listdir(sysd):
        devf = os.path.join(sysd, e, "dev")
        if e.startswith(base) and os.path.exists(devf):
            node = "/dev/" + e
            maj, mn = map(int, open(devf).read().split(":"))
            want = os.makedev(maj, mn)
            if os.path.exists(node) and os.stat(node).st_rdev != want:
                os.unlink(node)
            if not os.path.exists(node):
                os.mknod(node, 0o660 | stat.S_IFBLK, want)


def is_mounted(node):
    return subprocess.run(["findmnt", "-S", node], stdout=subprocess.DEVNULL).returncode == 0


def blkid(node, tag="TYPE"):
    return run(["blkid", "-o", "value", "-s", tag, node], check=False).strip()


# --------------------------------------------------------------------------- mount

def mount_fs(kind, node, mnt, ro=False, target=False):
    """kind: ntfs ext btrfs exfat fat32 ext4 xfs"""
    os.makedirs(mnt, exist_ok=True)
    rw = "ro" if ro else "rw"
    if kind == "ntfs":
        opts = rw + (",windows_names" if target else "")
        run(["ntfs-3g", "-o", opts, node, mnt])
        return
    if kind in ("exfat", "fat32"):
        ktype = "exfat" if kind == "exfat" else "vfat"
        opts = rw + (",utf8,shortname=mixed" if kind == "fat32" else ",iocharset=utf8")
        if subprocess.run(["mount", "-t", ktype, "-o", opts, node, mnt],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            return
        if kind == "exfat" and shutil.which("mount.exfat-fuse"):
            run(["mount.exfat-fuse", "-o", rw, node, mnt])
            return
        if kind == "fat32" and shutil.which("fusefat"):        # test environments only
            run(["fusefat", "-o", "ro" if ro else "rw+", node, mnt])
            return
        die(f"could not mount {kind} on {node}")
    ktype = {"ext": "auto", "ext4": "ext4", "btrfs": "btrfs", "xfs": "xfs"}[kind]
    run(["mount", "-t", ktype, "-o", rw, node, mnt])


def umount(mnt):
    if os.path.ismount(mnt):
        run(["sync"])
        for _ in range(5):
            if subprocess.run(["umount", mnt], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0:
                return
            time.sleep(2)
        run(["umount", mnt])


# ------------------------------------------------------------------ source: shrink

def src_min_bytes(st, node):
    kind = st["src_kind"]
    if kind == "ntfs":
        out = run(["ntfsresize", "--info", "--force", "--no-progress-bar", node], check=False)
        m = re.search(r"You might resize at (\d+) bytes", out)
        if m:
            return int(m.group(1))
        m = re.search(r"Current volume size: (\d+) bytes", out)
        if m and ("already" in out.lower() or "smallest" in out.lower()):
            return int(m.group(1))
        die("could not get NTFS minimum size from ntfsresize:\n" + out)
    if kind == "ext":
        run(["e2fsck", "-f", "-p", node], ok_codes=(0, 1))
        out = run(["resize2fs", "-P", node], check=False)
        m = re.search(r"minimum size of the filesystem:\s*(\d+)", out)
        bs = re.search(r"Block size:\s*(\d+)", run(["dumpe2fs", "-h", node], check=False))
        if not (m and bs):
            die("could not get ext minimum size:\n" + out)
        # resize2fs -P is an estimate; add 2% headroom for safety
        return int(int(m.group(1)) * int(bs.group(1)) * 1.02)
    if kind == "btrfs":
        mnt = os.path.join(st["state_dir"], "mnt-src")
        mount_fs("btrfs", node, mnt)
        try:
            # deleted files leave half-empty chunks allocated; compact them first
            for u in ("0", "50", "90"):
                run(["btrfs", "balance", "start", f"-dusage={u}", f"-musage={u}", mnt],
                    check=False)
            run(["btrfs", "filesystem", "sync", mnt], check=False)
            out = run(["btrfs", "inspect-internal", "min-dev-size", mnt])
        finally:
            umount(mnt)
        return int(re.match(r"\s*(\d+)", out).group(1))
    die("unsupported source " + kind)


def src_shrink(st, node, nbytes):
    kind = st["src_kind"]
    if kind == "ntfs":
        run(["ntfsresize", "--force", "--force", "--no-progress-bar",
             "--size", str(nbytes), node], input="y\n")
    elif kind == "ext":
        run(["e2fsck", "-f", "-p", node], ok_codes=(0, 1))
        run(["resize2fs", node, f"{nbytes // 1024}K"])
    elif kind == "btrfs":
        mnt = os.path.join(st["state_dir"], "mnt-src")
        mount_fs("btrfs", node, mnt)
        try:
            run(["btrfs", "filesystem", "resize", f"1:{nbytes}", mnt])
            run(["btrfs", "filesystem", "sync", mnt], check=False)
        finally:
            umount(mnt)


# ---------------------------------------------------------- exFAT / FAT32 "trick"

def exfat_checksum(region):
    c = 0
    for i, b in enumerate(region):
        if i in (106, 107, 112):
            continue
        c = (((c >> 1) | ((c & 1) << 31)) + b) & 0xFFFFFFFF
    return c


def exfat_read_boot(dev):
    with open(dev, "rb") as f:
        b = f.read(512)
    if b[3:11] != b"EXFAT   ":
        die(f"{dev} has no exFAT boot sector")
    (part_off, vol_len, fat_off, fat_len, heap_off, clus_cnt, root) = \
        struct.unpack_from("<QQIIIII", b, 64)
    return dict(vol_len=vol_len, heap_off=heap_off, clus_cnt=clus_cnt,
                bps_shift=b[108], spc_shift=b[109])


def exfat_set_geometry(dev, vol_len_sectors, cluster_count, part_offset):
    fd = os.open(dev, os.O_RDWR)
    try:
        b0 = os.pread(fd, 512, 0)
        ss = 1 << b0[108]
        region = bytearray(os.pread(fd, 12 * ss, 0))
        struct.pack_into("<QQ", region, 64, part_offset, vol_len_sectors)
        struct.pack_into("<I", region, 92, cluster_count)
        region[106] &= ~0x02 & 0xFF     # clear VolumeDirty
        region[112] = 0xFF              # PercentInUse unknown
        csum = exfat_checksum(region[:11 * ss])
        region[11 * ss:12 * ss] = struct.pack("<I", csum) * (ss // 4)
        os.pwrite(fd, bytes(region), 0)
        os.pwrite(fd, bytes(region), 12 * ss)
        os.fsync(fd)
    finally:
        os.close(fd)


def fat32_read_boot(dev):
    with open(dev, "rb") as f:
        b = f.read(512)
    bps, spc, rsvd, nfats = struct.unpack_from("<HBHB", b, 11)
    hidden, totsec, fatsz = struct.unpack_from("<III", b, 28)
    fsinfo, bk = struct.unpack_from("<HH", b, 48)
    if b[82:90] != b"FAT32   ":
        die(f"{dev} has no FAT32 boot sector")
    data = rsvd + nfats * fatsz
    return dict(bps=bps, spc=spc, totsec=totsec, data=data, fsinfo=fsinfo, bk=bk,
                clus_cnt=(totsec - data) // spc)


def fat32_free_scan(fd, boot, clusters):
    """Count free clusters 2..clusters+1 in FAT #1; return (free, first_free)."""
    import array
    bps = boot["bps"]
    fat_off = struct.unpack_from("<H", os.pread(fd, 512, 0), 14)[0] * bps
    free, first, idx, total = 0, None, 0, clusters + 2
    step = 16 * MiB // 4
    while idx < total:
        n = min(step, total - idx)
        a = array.array("I")
        a.frombytes(os.pread(fd, n * 4, fat_off + idx * 4))
        if sys.byteorder != "little":
            a.byteswap()
        lo = 2 - idx if idx < 2 else 0
        zeros = a.count(0) - (a[:lo].count(0) if lo else 0)
        if zeros and first is None:
            try:
                first = idx + a.index(0, lo)
            except ValueError:
                pass
        free += zeros
        idx += n
    return free, first if first is not None else 0xFFFFFFFF


def fat32_set_geometry(dev, total_sectors, hidden):
    boot = fat32_read_boot(dev)
    bps = boot["bps"]
    clusters = (total_sectors - boot["data"]) // boot["spc"]
    fd = os.open(dev, os.O_RDWR)
    try:
        free, nxt = fat32_free_scan(fd, boot, clusters)
        for base in (0, boot["bk"]):
            s0 = bytearray(os.pread(fd, bps, base * bps))
            struct.pack_into("<II", s0, 28, hidden, total_sectors)
            os.pwrite(fd, bytes(s0), base * bps)
            fi = bytearray(os.pread(fd, bps, (base + boot["fsinfo"]) * bps))
            if fi[0:4] == b"RRaA":
                struct.pack_into("<II", fi, 488, free, nxt)     # accurate free count / hint
                os.pwrite(fd, bytes(fi), (base + boot["fsinfo"]) * bps)
        os.fsync(fd)
    finally:
        os.close(fd)


def trick_create(st, node, part_sectors):
    """Format exFAT/FAT32 at FINAL size in a sparse RAM image; copy metadata only."""
    ss = st["ss"]
    final_sectors = st["E"] - st["S"] + 1
    tmpd = tempfile.mkdtemp(prefix="pc-fs-", dir="/tmp")
    img = os.path.join(tmpd, "full.img")
    with open(img, "wb") as f:
        f.truncate(final_sectors * ss)
    loop = run(["losetup", "-f", "--show", "--sector-size", str(ss), img]).strip()
    try:
        if st["tgt"] == "exfat":
            run(["mkfs.exfat", "-L", st["label"], loop])
        else:
            run(["mkfs.fat", "-F", "32", "-n", st["label"], loop])
    finally:
        run(["losetup", "-d", loop], check=False)
    src = os.open(img, os.O_RDONLY)
    dst = os.open(node, os.O_WRONLY)
    limit = part_sectors * ss
    off, size = 0, final_sectors * ss
    try:
        while off < size:
            try:
                d = os.lseek(src, off, os.SEEK_DATA)
            except OSError:
                break
            h = os.lseek(src, d, os.SEEK_HOLE)
            if h > limit:
                die(f"filesystem metadata ({human(h)}) does not fit the first pass "
                    f"({human(limit)}); use a larger working space")
            pos = d
            while pos < h:
                n = min(16 * MiB, h - pos)
                os.pwrite(dst, os.pread(src, n, pos), pos)
                pos += n
            off = h
        os.fsync(dst)
    finally:
        os.close(src)
        os.close(dst)
    if st["tgt"] == "exfat":
        st["final_clusters"] = exfat_read_boot(img)["clus_cnt"]
    else:
        b = fat32_read_boot(img)
        st["final_clusters"] = b["clus_cnt"]
        st["final_totsec"] = b["totsec"]
    os.unlink(img)
    os.rmdir(tmpd)
    trick_grow(st, node, part_sectors)


def trick_grow(st, node, part_sectors):
    if st["tgt"] == "exfat":
        boot = exfat_read_boot(node)
        count = min((part_sectors - boot["heap_off"]) >> boot["spc_shift"], st["final_clusters"])
        exfat_set_geometry(node, part_sectors, count, st["S"])
        log(f"exFAT size set to {count}/{st['final_clusters']} clusters "
            f"({human(count << (boot['spc_shift'] + boot['bps_shift']))})")
    else:
        boot = fat32_read_boot(node)
        tot = min(part_sectors * st["ss"] // boot["bps"], st["final_totsec"])
        fat32_set_geometry(node, tot, st["S"] * st["ss"] // boot["bps"])
        b = fat32_read_boot(node)
        log(f"FAT32 size set to {b['clus_cnt']}/{st['final_clusters']} clusters "
            f"({human(b['clus_cnt'] * b['spc'] * b['bps'])})")


# ------------------------------------------------------------- target: create/grow

def tgt_create(st, node, part_sectors):
    t, lab = st["tgt"], st["label"]
    if t in ("exfat", "fat32"):
        trick_create(st, node, part_sectors)
    elif t == "ntfs":
        run(["mkntfs", "-Q", "-L", lab, node])
    elif t == "ext4":
        final_blocks = min((st["E"] - st["S"] + 1) * st["ss"] // 4096, 2**32 - 1)
        run(["mkfs.ext4", "-F", "-q", "-m", "0", "-b", "4096", "-L", lab,
             "-E", f"resize={final_blocks}", node])
    elif t == "btrfs":
        run(["mkfs.btrfs", "-f", "-q", "-L", lab, node])
    elif t == "xfs":
        run(["mkfs.xfs", "-f", "-q", "-L", lab, node])
    log(f"{TARGETS[t]['name']} created on {node} ({human(part_sectors * st['ss'])})")


def tgt_grow(st, node, part_sectors):
    t = st["tgt"]
    mnt = os.path.join(st["state_dir"], "mnt-tgt")
    if t in ("exfat", "fat32"):
        trick_grow(st, node, part_sectors)
        return
    if t == "ntfs":
        run(["ntfsresize", "--force", "--force", "--no-progress-bar", node], input="y\n")
    elif t == "ext4":
        run(["e2fsck", "-f", "-p", node], ok_codes=(0, 1))
        run(["resize2fs", node])
    elif t in ("btrfs", "xfs"):
        mount_fs(t, node, mnt)
        try:
            if t == "btrfs":
                run(["btrfs", "filesystem", "resize", "1:max", mnt])
            else:
                run(["xfs_growfs", mnt])
        finally:
            umount(mnt)
    log(f"{TARGETS[t]['name']} grown to {human(part_sectors * st['ss'])}")


# -------------------------------------------------------------------- file moving

def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(8 * MiB)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def win_name(name):
    """Make a single path component valid on exFAT / FAT32 / Windows NTFS."""
    n = "".join("_" if c in WIN_BAD else c for c in name)
    n = n.rstrip(" .") + "_" * (len(n) - len(n.rstrip(" .")))
    if n.split(".")[0].upper() in WIN_RESERVED:
        n = "_" + n
    return n or "_"


def copy_meta(src, dst, st_src, posix):
    link = stat.S_ISLNK(st_src.st_mode)
    if posix:
        try:
            os.chown(dst, st_src.st_uid, st_src.st_gid, follow_symlinks=False)
        except OSError:
            pass
        if not link:            # chmod would follow the link and change its target
            try:
                os.chmod(dst, stat.S_IMODE(st_src.st_mode))
            except OSError:
                pass
        try:
            for a in os.listxattr(src, follow_symlinks=False):
                os.setxattr(dst, a, os.getxattr(src, a, follow_symlinks=False),
                            follow_symlinks=False)
        except OSError:
            pass
    os.utime(dst, ns=(st_src.st_atime_ns, st_src.st_mtime_ns), follow_symlinks=False)


def copy_verified(src, dst, verify, posix):
    tmp = dst + PARTIAL
    h = hashlib.sha256()
    with open(src, "rb") as fi, open(tmp, "wb") as fo:
        while True:
            b = fi.read(8 * MiB)
            if not b:
                break
            h.update(b)
            fo.write(b)
        fo.flush()
        os.fsync(fo.fileno())
        try:
            os.posix_fadvise(fo.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        except (AttributeError, OSError):
            pass
    if os.path.getsize(tmp) != os.path.getsize(src):
        raise IOError(f"size mismatch after copy: {src}")
    if verify == "hash" and file_hash(tmp) != h.hexdigest():
        raise IOError(f"checksum mismatch after copy: {src}")
    copy_meta(src, tmp, os.lstat(src), posix)
    os.replace(tmp, dst)


def is_skipped(st, rel):
    if st["include_system"]:
        return False
    return rel.split(os.sep, 1)[0].lower() in SKIP_TOP[st["src_kind"]]


def unique_name(dest_dir, name):
    base, ext = os.path.splitext(name)
    i = 2
    while os.path.lexists(os.path.join(dest_dir, f"{base} ({i}){ext}")):
        i += 1
    return f"{base} ({i}){ext}"


def move_files(st, smnt, tmnt):
    """Move as many files as fit. Returns (moved_bytes, remaining_files, too_big)."""
    T = TARGETS[st["tgt"]]
    posix_both = T["posix"] and st["src_kind"] in ("ext", "btrfs")
    margin = st["margin"]
    moved = remaining = 0
    too_big = []
    unmovable = set(st.setdefault("unmovable", []))
    mlog = open(os.path.join(st["state_dir"], "moved-files.log"), "a")
    clus = os.statvfs(tmnt).f_bsize or 4096

    def free():
        v = os.statvfs(tmnt)
        return v.f_bavail * v.f_frsize

    def note_unmovable(rel, why):
        if rel not in unmovable:
            unmovable.add(rel)
            st["unmovable"].append(rel)
            log(f"  can't move ({why}): {rel}")

    def dest_dir_for(rel_root):
        if not rel_root:
            return tmnt
        parts = rel_root.split(os.sep)
        if T["win"]:
            parts = [win_name(p) for p in parts]
        return os.path.join(tmnt, *parts)

    for root, dirs, files in os.walk(smnt):
        dirs.sort()
        rel_root = os.path.relpath(root, smnt)
        rel_root = "" if rel_root == "." else rel_root
        if rel_root and is_skipped(st, rel_root):
            dirs[:] = []
            continue
        ddir = dest_dir_for(rel_root)
        if not os.path.isdir(ddir):
            os.makedirs(ddir, exist_ok=True)
            if rel_root and posix_both:
                copy_meta(root, ddir, os.lstat(root), True)
        entries = sorted(files) + sorted(d for d in dirs if os.path.islink(os.path.join(root, d)))
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        for name in entries:
            rel = os.path.join(rel_root, name)
            src = os.path.join(root, name)
            if is_skipped(st, rel) or rel in unmovable:
                continue
            sst = os.lstat(src)
            dname = win_name(name) if T["win"] else name
            if dname != name:
                log(f"  renamed for {T['name']}: {rel} -> {dname}")
            dst = os.path.join(ddir, dname)
            # ---- symlinks, devices, fifos
            if not stat.S_ISREG(sst.st_mode):
                if not posix_both:
                    note_unmovable(rel, "link/special file not supported on " + T["name"])
                    continue
                if os.path.lexists(dst):
                    os.unlink(dst)
                if stat.S_ISLNK(sst.st_mode):
                    os.symlink(os.readlink(src), dst)
                elif stat.S_ISSOCK(sst.st_mode):
                    note_unmovable(rel, "socket")
                    continue
                else:
                    os.mknod(dst, sst.st_mode, sst.st_rdev)
                copy_meta(src, dst, sst, True)
                os.unlink(src)
                mlog.write(rel + "\n")
                continue
            size = sst.st_size
            if T["maxfile"] and size > T["maxfile"]:
                note_unmovable(rel, f"larger than {T['name']}'s 4 GB file limit")
                continue
            # ---- name already taken on target (resume after crash, or case clash)
            if os.path.lexists(dst):
                if os.path.isfile(dst) and os.path.getsize(dst) == size and \
                        file_hash(dst) == file_hash(src):
                    os.unlink(src)          # already copied before a crash
                    moved += size
                    continue
                new = unique_name(ddir, dname)
                log(f"  name clash on {T['name']}: {rel} -> {new}")
                dst = os.path.join(ddir, new)
            need = align_up(size, clus) + margin
            if need > free():
                remaining += 1
                if size + margin > st.get("tgt_max_free", 0):
                    too_big.append(rel)
                continue
            try:
                copy_verified(src, dst, st["verify"], posix_both)
            except OSError as e:
                if os.path.exists(dst + PARTIAL):
                    os.unlink(dst + PARTIAL)
                if e.errno in (errno.EINVAL, errno.ENAMETOOLONG, errno.EILSEQ):
                    note_unmovable(rel, f"name not allowed on {T['name']}: {e}")
                    continue
                log(f"  FAILED {rel}: {e} (left on source)")
                remaining += 1
                st.setdefault("failed", []).append(rel)
                continue
            os.unlink(src)
            moved += size
            mlog.write(rel + "\n")
    mlog.close()

    # remove now-empty directories on the source
    for root, dirs, files in os.walk(smnt, topdown=False):
        rel = os.path.relpath(root, smnt)
        if rel == "." or is_skipped(st, rel) or os.path.islink(root):
            continue
        try:
            os.rmdir(root)
        except OSError:
            pass
    return moved, remaining, too_big


def src_files_left(st, smnt):
    """User files still on the source, not counting system items and known-unmovable ones."""
    unm = set(st.get("unmovable", []))
    left = []
    for root, dirs, files in os.walk(smnt):
        rel_root = os.path.relpath(root, smnt)
        rel_root = "" if rel_root == "." else rel_root
        if rel_root and is_skipped(st, rel_root):
            dirs[:] = []
            continue
        for n in files + [d for d in dirs if os.path.islink(os.path.join(root, d))]:
            rel = os.path.join(rel_root, n)
            if not is_skipped(st, rel) and rel not in unm:
                left.append(rel)
    return left


# ------------------------------------------------------------------ raw data move

def move_partition_data(st, disk):
    """Resumable move of the source's data to a higher offset (copies backwards)."""
    mv = st["move"]
    ss = st["ss"]
    src, dst, length = mv["src"] * ss, mv["dst"] * ss, mv["len"] * ss
    shift = dst - src
    if shift <= 0:
        die("internal: move must go to the right")
    chunk = max(ss, align_down(min(shift, 64 * MiB), ss))
    fd = os.open(disk, os.O_RDWR)
    t0, last = time.time(), 0
    try:
        while mv["done"] < length:
            c = min(chunk, length - mv["done"])
            off = length - mv["done"] - c
            data = os.pread(fd, c, src + off)
            if len(data) != c:
                die("short read during move")
            os.pwrite(fd, data, dst + off)
            os.fsync(fd)
            mv["done"] += c
            st.save()            # checkpoint after every chunk (redo-safe)
            if time.time() - last > 10:
                last = time.time()
                rate = mv["done"] / max(1, last - t0)
                log(f"  sliding source: {human(mv['done'])}/{human(length)} "
                    f"({rate / MiB:.0f} MiB/s)")
    finally:
        os.close(fd)


# ------------------------------------------------------------------------ phases

def tgt_size(st, disk):
    if st.get("tgt_node") is None:
        return 0
    p = part_by_start(disk, st["S"])
    return p["size"] if p else 0


def chunk_need_sectors(st):
    """How many sectors the target should grow by this pass (working-space mode)."""
    have = st.get("tgt_free", 0) if st.get("tgt_node") else 0
    return max(0, -(-(st["chunk"] - have) // st["ss"]))


def phase_shrink(st, disk):
    p = part_by_start(disk, st["src_start"])
    node, cur = p["node"], p["size"]
    ss, align = st["ss"], st["align"]
    gap = st["src_start"] - st["S"] - tgt_size(st, disk)     # unallocated room before the source
    # working-space mode: if the room left from the last slide is enough, skip shrink+slide
    if st.get("chunk") and st.get("tgt_node") and not st.get("shrink_target"):
        need = chunk_need_sectors(st)
        if need and gap >= need:
            log(f"using {human(need * ss)} of the room left over from the last slide")
            st["phase"] = "grow"
            return
    new_sectors = st.get("shrink_target")
    if not new_sectors:
        # always shrink to the minimum, so the slide only ever moves real data
        min_b = src_min_bytes(st, node)
        new_sectors = align_up(-(-(min_b + st["src_slack_mib"] * MiB) // ss), align)
        if new_sectors >= cur - align:
            if st.get("tgt_node") is None:
                die("the source partition has too little free space to start")
            if gap >= align:
                st["phase"] = "grow"          # still some unallocated room to use
                return
            log("source cannot shrink any further this pass")
            st["phase"] = "finish"
            return
        st["shrink_target"] = new_sectors
        st.save()
    log(f"shrinking source {human(cur * ss)} -> {human(new_sectors * ss)}")
    src_shrink(st, node, new_sectors * ss)
    sfdisk_set(disk, part_num(node), st["src_start"], new_sectors)
    new_start = align_down(st["E"] + 1 - new_sectors, align)
    st["move"] = dict(src=st["src_start"], dst=new_start, len=new_sectors, done=0)
    st["shrink_target"] = None
    st["phase"] = "move"


def phase_move(st, disk):
    mv = st["move"]
    p = part_by_start(disk, mv["src"]) or part_by_start(disk, mv["dst"])
    num = part_num(p["node"])
    if mv["dst"] > mv["src"]:
        log(f"sliding source from sector {mv['src']} to {mv['dst']} ({human(mv['len'] * st['ss'])})")
        move_partition_data(st, disk)
    sfdisk_set(disk, num, mv["dst"], mv["len"])
    st["src_start"] = mv["dst"]
    st["phase"] = "grow"


def phase_grow(st, disk):
    T = TARGETS[st["tgt"]]
    size = st.get("grow_to")
    if not size:
        room = st["src_start"] - st["S"]
        size = room
        if st.get("chunk"):
            size = min(room, align_up(tgt_size(st, disk) + chunk_need_sectors(st), st["align"]))
        st["grow_to"] = size
        st.save()
    if st.get("tgt_node") is None:
        typ = T["gpt"] if st["label_type"] == "gpt" else T["mbr"]
        run(["sfdisk", "--no-reread", "--no-tell-kernel", "--wipe", "never",
             "--wipe-partitions", "never", "--append", st["disk"]],
            input=f"{st['S']},{size},{typ}\n")
        reread(disk)
        st["tgt_node"] = part_by_start(disk, st["S"])["node"]
        st.save()
        tgt_create(st, st["tgt_node"], size)
    else:
        sfdisk_set(disk, part_num(st["tgt_node"]), st["S"], size)
        tgt_grow(st, st["tgt_node"], size)
    log(f"progress: {100 * size / (st['E'] - st['S'] + 1):.1f}% of the disk is now {T['name']}")
    st["grow_to"] = None
    st["round"] += 1
    st["phase"] = "copy"


def phase_copy(st, disk):
    snode = part_by_start(disk, st["src_start"])["node"]
    smnt = os.path.join(st["state_dir"], "mnt-src")
    tmnt = os.path.join(st["state_dir"], "mnt-tgt")
    mount_fs(st["src_kind"], snode, smnt)
    try:
        mount_fs(st["tgt"], st["tgt_node"], tmnt, target=True)
        try:
            v = os.statvfs(tmnt)
            tsize = v.f_blocks * v.f_frsize
            st["margin"] = max(256 * MiB, tsize // 50) if st["tgt"] == "btrfs" else 64 * MiB
            fr = v.f_bavail * v.f_frsize
            st["tgt_max_free"] = max(st.get("tgt_max_free", 0), fr)
            log(f"pass {st['round']}: target free {human(fr)}, moving files...")
            moved, remaining, too_big = move_files(st, smnt, tmnt)
            v = os.statvfs(tmnt)
            st["tgt_free"] = v.f_bavail * v.f_frsize
            log(f"pass {st['round']}: moved {human(moved)}, {remaining} files still on source")
            left = src_files_left(st, smnt)
        finally:
            umount(tmnt)
    finally:
        umount(smnt)
    if not left:
        st["phase"] = "finish"
    elif moved == 0:
        msg = "no progress this pass."
        if too_big:
            msg += (" These files are bigger than the working space; restart with a larger "
                    "working space or move them elsewhere temporarily, then resume:\n  " +
                    "\n  ".join(too_big[:20]))
        die(msg)
    else:
        st["phase"] = "shrink"


def phase_finish(st, disk, assume_yes):
    p = part_by_start(disk, st["src_start"])
    if p:
        smnt = os.path.join(st["state_dir"], "mnt-src")
        mount_fs(st["src_kind"], p["node"], smnt, ro=True)
        try:
            left = src_files_left(st, smnt)
            leftover = [os.path.relpath(os.path.join(r, f), smnt)
                        for r, _, fs in os.walk(smnt) for f in fs]
        finally:
            umount(smnt)
        if left:
            st["phase"] = "copy"
            return
        if leftover:
            log("these items remain on the source and will be DELETED:")
            for f in leftover[:50]:
                log("   " + f)
            if len(leftover) > 50:
                log(f"   ... and {len(leftover) - 50} more (see moved-files.log / this log)")
        if st.get("failed"):
            log(f"copy failures earlier (retried later): {st['failed'][:20]}")
        if not assume_yes and input("Delete the (now empty) source partition? type YES: ") != "YES":
            die("stopped before deleting the source; run `resume` again when ready")
        run(["sfdisk", "--no-reread", "--no-tell-kernel", "--delete", disk,
             str(part_num(p["node"]))])
        reread(disk)
    size = st["E"] - st["S"] + 1
    sfdisk_set(disk, part_num(st["tgt_node"]), st["S"], size)
    tgt_grow(st, st["tgt_node"], size)
    T = TARGETS[st["tgt"]]
    if T["fsck"]:
        run(T["fsck"] + [st["tgt_node"]], check=False, capture=False)
    st["phase"] = "done"
    log(f"DONE. {st['tgt_node']} is now a single {T['name']} volume of {human(size * st['ss'])}.")


def drive(st, assume_yes):
    disk = st["disk"]
    while st["phase"] != "done":
        log(f"--- phase {st['phase']} (round {st['round']})")
        ph = st["phase"]
        if ph == "shrink":
            phase_shrink(st, disk)
        elif ph == "move":
            phase_move(st, disk)
        elif ph == "grow":
            phase_grow(st, disk)
        elif ph == "copy":
            phase_copy(st, disk)
        elif ph == "finish":
            phase_finish(st, disk, assume_yes)
        st.save()


# --------------------------------------------------------------------- checks
#
# Both checks are READ-ONLY: they never write to the drive.

LEVELS = {"ok": 0, "info": 0, "unknown": 1, "warn": 2, "fail": 3}
SMART_ATTRS = {  # id: (name, level-if-nonzero, why)
    5: ("Reallocated sectors", "warn", "the drive has already replaced failing sectors"),
    187: ("Reported uncorrectable errors", "warn", "the drive has failed to read data before"),
    188: ("Command timeouts", "warn", "possible power, cable or controller problem"),
    197: ("Pending sectors", "fail", "sectors the drive currently can't read"),
    198: ("Offline uncorrectable sectors", "fail", "sectors that couldn't be read in self-test"),
    199: ("Interface CRC errors", "warn", "usually a loose or bad cable / USB enclosure"),
}


def free_end(disk, t, parts, p, ss):
    """Last sector the conversion may use: start of the next partition, or end of disk."""
    after = [q for q in parts if q["start"] > p["start"]]
    if after:
        return after[0]["start"] - 1
    if t["label"] == "gpt":
        return t["lastlba"]
    return int(run(["blockdev", "--getsz", disk], check=False) or 0) * 512 // ss - 1


def smart_report(disk):
    """Ask the drive itself (SMART) how it is doing."""
    r = dict(available=False, model="", serial="", hours=None, temp=None, items=[])
    if not shutil.which("smartctl"):
        r["items"].append(("unknown", "smartctl is not installed"))
        return r
    data = None
    for extra in ([], ["-d", "sat"], ["-d", "nvme"]):
        out = subprocess.run(["smartctl", "-j", "-a"] + extra + [disk], capture_output=True, text=True)
        try:
            j = json.loads(out.stdout)
        except ValueError:
            continue
        if "smart_status" in j or "nvme_smart_health_information_log" in j:
            data = j
            break
    if not data:
        r["items"].append(("unknown", "The drive's self-diagnostics (SMART) aren't available - "
                                      "common with USB enclosures and virtual disks."))
        return r
    r["available"] = True
    r["model"] = data.get("model_name") or data.get("model_family") or ""
    r["serial"] = data.get("serial_number", "")
    r["hours"] = (data.get("power_on_time") or {}).get("hours")
    r["temp"] = (data.get("temperature") or {}).get("current")
    passed = (data.get("smart_status") or {}).get("passed")
    if passed is False:
        r["items"].append(("fail", "The drive reports that it is FAILING (SMART overall health). "
                                   "Copy your files off it - don't convert it."))
    elif passed:
        r["items"].append(("ok", "SMART overall health: PASSED"))
    for a in (data.get("ata_smart_attributes") or {}).get("table", []):
        if a.get("id") in SMART_ATTRS:
            raw = (a.get("raw") or {}).get("value", 0) or 0
            name, lvl, why = SMART_ATTRS[a["id"]]
            if a["id"] == 188 and raw > 1000000:      # some drives pack 3 counters in here
                raw = raw & 0xFFFF
            if raw:
                r["items"].append((lvl, f"{name}: {raw} - {why}"))
            else:
                r["items"].append(("ok", f"{name}: 0"))
    nv = data.get("nvme_smart_health_information_log")
    if nv:
        if nv.get("critical_warning"):
            r["items"].append(("fail", f"NVMe critical warning flags: {nv['critical_warning']}"))
        if nv.get("media_errors"):
            r["items"].append(("warn", f"NVMe media errors: {nv['media_errors']}"))
        used = nv.get("percentage_used")
        if used is not None:
            r["items"].append(("warn" if used >= 90 else "ok", f"SSD wear: {used}% of rated life used"))
        sp, th = nv.get("available_spare"), nv.get("available_spare_threshold")
        if sp is not None and th is not None and sp <= th:
            r["items"].append(("fail", f"SSD spare blocks at {sp}% (threshold {th}%)"))
    if r["temp"] is not None:
        r["items"].append(("warn" if r["temp"] >= 55 else "ok", f"Temperature: {r['temp']} °C" +
                           (" - quite hot; improve airflow before a long conversion"
                            if r["temp"] >= 55 else "")))
    if r["hours"] is not None:
        hrs = r["hours"]
        age = f" (about {hrs / 8766:.1f} years)" if hrs >= 8766 else ""
        r["items"].append(("info", f"Powered on for {hrs:,} hour{'s' if hrs != 1 else ''}{age}"))
    return r


def fs_report(node):
    """Read-only consistency check of the partition's filesystem."""
    fs = blkid(node)
    if is_mounted(node):
        return ("info", f"Filesystem check skipped: {node} is mounted")
    if fs == "ntfs":
        out = run(["ntfsresize", "--info", "--force", "--no-progress-bar", node], check=False)
        low = out.lower()
        if "hibernat" in low or "unclean" in low:
            return ("fail", "NTFS is hibernated / not shut down cleanly (Windows Fast Startup). "
                            "Boot Windows, turn off Fast Startup and shut down fully.")
        if "inconsistent" in low or "chkdsk" in low or "error" in low.replace("errors: 0", ""):
            return ("warn", "NTFS reports problems - run 'chkdsk /f' on it in Windows first.")
        return ("ok", "NTFS filesystem: no problems found")
    if fs in ("ext2", "ext3", "ext4"):
        rc = subprocess.run(["e2fsck", "-f", "-n", node], capture_output=True).returncode
        return ("ok", f"{fs} filesystem: clean") if rc == 0 else \
               ("warn", f"{fs} filesystem has errors - run 'e2fsck -f {node}' first.")
    if fs == "btrfs":
        rc = subprocess.run(["btrfs", "check", "--readonly", node], capture_output=True).returncode
        return ("ok", "btrfs filesystem: no errors found") if rc == 0 else \
               ("warn", "btrfs check found errors - repair or copy the data off first.")
    if fs == "xfs":
        rc = subprocess.run(["xfs_repair", "-n", node], capture_output=True).returncode
        return ("ok", "XFS filesystem: clean") if rc == 0 else ("warn", "XFS check found errors.")
    if fs == "exfat":
        rc = subprocess.run(["fsck.exfat", "-n", node], capture_output=True).returncode
        return ("ok", "exFAT filesystem: clean") if rc == 0 else ("warn", "exFAT check found errors.")
    if fs == "vfat":
        rc = subprocess.run(["fsck.fat", "-n", node], capture_output=True).returncode
        return ("ok", "FAT filesystem: clean") if rc == 0 else ("warn", "FAT check found errors.")
    return ("info", f"No filesystem check available for '{fs or 'unknown'}'")


def health_check(disk, node=None):
    sm = smart_report(disk)
    items = list(sm["items"])
    if node:
        items.append(fs_report(node))
    worst = max((LEVELS[l] for l, _ in items), default=0)
    verdict = {0: "ok", 1: "unknown", 2: "warn", 3: "fail"}[worst]
    if verdict == "unknown":
        verdict = "ok" if any(l == "ok" for l, _ in items) else "unknown"
    return dict(disk=disk, partition=node, verdict=verdict, model=sm["model"], serial=sm["serial"],
                smart=sm["available"], hours=sm["hours"], temp=sm["temp"],
                items=[dict(level=l, text=t) for l, t in items])


def print_health(h):
    mark = {"ok": "OK  ", "info": "    ", "unknown": "?   ", "warn": "WARN", "fail": "FAIL"}
    print(f"\nHealth check: {h['disk']} {h['model']} {h['serial']}".rstrip())
    for it in h["items"]:
        print(f"  [{mark[it['level']]}] {it['text']}")
    print({"ok": "\nResult: the drive looks healthy." if h["smart"] else
                 "\nResult: no problems found (the drive's own health data wasn't available).",
           "unknown": "\nResult: couldn't read the drive's health; nothing bad was found.",
           "warn": "\nResult: WARNING - see above. Back up first; a bad-block scan is recommended.",
           "fail": "\nResult: PROBLEM - don't convert this drive. Copy your files to another drive."
           }[h["verdict"]])
    print("HEALTH-JSON: " + json.dumps(h), flush=True)


class _Stop(Exception):
    pass


def block_scan(disk, start, end, ss, progress=None, max_bad=1000):
    """Read every block in [start, end) bytes; return bad 4 KiB blocks (as LBA ranges)."""
    import signal
    stop = {"flag": False}
    old = {s: signal.signal(s, lambda *a: stop.update(flag=True)) for s in (signal.SIGTERM, signal.SIGINT)}
    CH, G = 4 * MiB, max(ss, 4096)
    fd = os.open(disk, os.O_RDONLY)
    bad, pos, t0, last = [], start, time.time(), 0
    complete = True
    try:
        while pos < end:
            if stop["flag"]:
                complete = False
                break
            n = min(CH, end - pos)
            try:
                if len(os.pread(fd, n, pos)) < n:
                    raise OSError(errno.EIO, "short read")
            except OSError:
                # find exactly which 4 KiB blocks fail (give up on this chunk after 16)
                sub, here = pos, 0
                while sub < pos + n:
                    g = min(G, pos + n - sub)
                    try:
                        os.pread(fd, g, sub)
                    except OSError:
                        bad.append((sub // ss, g // ss))
                        here += 1
                        if here >= 16:
                            rest = pos + n - sub - g
                            if rest > 0:
                                bad.append(((sub + g) // ss, rest // ss))
                            break
                    sub += g
            try:
                os.posix_fadvise(fd, pos, n, os.POSIX_FADV_DONTNEED)
            except (AttributeError, OSError):
                pass
            pos += n
            nbad = sum(c for _, c in bad) * ss // G
            if nbad >= max_bad:
                complete = False
                break
            if progress and (time.time() - last > 2 or pos >= end):
                last = time.time()
                progress(pos - start, end - start, (pos - start) / max(0.001, last - t0), nbad)
    finally:
        os.close(fd)
        for s, h in old.items():
            signal.signal(s, h)
    merged = []
    for lba, cnt in sorted(bad):
        if merged and merged[-1][0] + merged[-1][1] >= lba:
            merged[-1][1] = max(merged[-1][1], lba + cnt - merged[-1][0])
        else:
            merged.append([lba, cnt])
    return dict(start=start, end=end, scanned=pos - start, complete=complete,
                bad_blocks=sum(c for _, c in merged) * ss // G, bad_ranges=merged[:50],
                seconds=round(time.time() - t0, 1), sector_size=ss)


def region_for(disk, partnum, which):
    t = pt(disk)
    ss = t.get("sectorsize", 512)
    if which == "disk" or partnum is None:
        total = int(run(["blockdev", "--getsize64", disk]))
        return 0, total, ss, "the whole disk"
    parts = sorted(t.get("partitions", []), key=lambda q: q["start"])
    p = next((q for q in parts if part_num(q["node"]) == partnum), None)
    if not p:
        die(f"partition {partnum} not found on {disk}")
    if which == "partition":
        return p["start"] * ss, (p["start"] + p["size"]) * ss, ss, p["node"]
    E = free_end(disk, t, parts, p, ss)
    return p["start"] * ss, (E + 1) * ss, ss, f"{p['node']} and the space the conversion will use"


def run_block_scan(disk, partnum, which="work"):
    s, e, ss, what = region_for(disk, partnum, which)
    print(f"\nBad-block scan of {what}: {human(e - s)} (read-only)", flush=True)

    def prog(done, total, rate, nbad):
        left = (total - done) / rate if rate else 0
        print(f"blockcheck: {100 * done / total:.1f}% ({human(done)} of {human(total)}), "
              f"{rate / MiB:.0f} MiB/s, {nbad} bad, {int(left // 3600)}:{int(left // 60 % 60):02} left",
              flush=True)
    r = block_scan(disk, s, e, ss, prog)
    r["disk"], r["what"] = disk, what
    if r["bad_blocks"]:
        print(f"\nResult: {r['bad_blocks']} unreadable block{'s' if r['bad_blocks'] != 1 else ''} found. DON'T convert this drive - "
              "copy your files off it instead.")
        for lba, cnt in r["bad_ranges"][:10]:
            print(f"   sectors {lba}-{lba + cnt - 1}")
    elif not r["complete"]:
        print(f"\nResult: scan stopped after {human(r['scanned'])}; no bad blocks found so far.")
    else:
        print(f"\nResult: no bad blocks found ({human(r['scanned'])} read in "
              f"{r['seconds'] / 60:.0f} min).")
    print("BLOCKCHECK-JSON: " + json.dumps(r), flush=True)
    return r


def cmd_health(a):
    disk = a.disk
    node = None
    if a.partition:
        p = next((q for q in pt(disk).get("partitions", []) if part_num(q["node"]) == a.partition), None)
        node = p["node"] if p else None
    h = health_check(disk, node)
    print_health(h)
    return {"ok": 0, "unknown": 0, "warn": 1, "fail": 2}[h["verdict"]]


def cmd_blockcheck(a):
    r = run_block_scan(a.disk, a.partition, a.range)
    return 2 if r["bad_blocks"] else 0


# --------------------------------------------------------------------------- CLI

def check_tools(src_kind, tgt):
    need = ["sfdisk", "partx", "losetup", "blockdev", "findmnt", "blkid"]
    need += {"ntfs": ["ntfs-3g", "ntfsresize"], "ext": ["e2fsck", "resize2fs", "dumpe2fs"],
             "btrfs": ["btrfs"]}[src_kind]
    need += {"exfat": ["mkfs.exfat"], "fat32": ["mkfs.fat"], "ntfs": ["mkntfs", "ntfsresize", "ntfs-3g"],
             "ext4": ["mkfs.ext4", "resize2fs", "e2fsck"], "btrfs": ["mkfs.btrfs", "btrfs"],
             "xfs": ["mkfs.xfs", "xfs_growfs"]}[tgt]
    missing = [t for t in need if not shutil.which(t)]
    if missing:
        die("missing tools: " + " ".join(missing))


DISCLAIMER = (
    "  DISCLAIMER: Partition Swapper is provided AS IS, with NO WARRANTY. Data can be lost or\n"
    "  damaged during conversion (power cuts, failing drives, user error or bugs). Apps By Us\n"
    "  LLC and the contributors accept NO LIABILITY for any lost, corrupted or damaged data or\n"
    "  data-recovery costs. By continuing you accept this and confirm you have a backup.\n")


def cmd_start(a):
    disk = a.disk
    if not kernel_matches(disk):
        reread(disk)
    ensure_nodes(disk)
    t = pt(disk)
    ss = t.get("sectorsize", 512)
    parts = sorted(t.get("partitions", []), key=lambda p: p["start"])
    target = [p for p in parts if part_num(p["node"]) == a.partition]
    if not target:
        die(f"partition {a.partition} not found on {disk}")
    p = target[0]
    fstype = blkid(p["node"])
    if fstype not in SOURCE_KINDS:
        die(f"{p['node']} is '{fstype or 'unknown'}': can't convert from it. " +
            NOT_SOURCE.get(fstype, "Supported sources: NTFS, ext2/3/4, btrfs."))
    src_kind = SOURCE_KINDS[fstype]
    ps5 = a.to == "ps5"
    tgt = "exfat" if ps5 else a.to
    if ps5:
        a.label = a.label or "PS5"
    if fstype == tgt or (src_kind == "ntfs" and tgt == "ntfs"):
        die(f"{p['node']} is already {TARGETS[tgt]['name']}")
    check_tools(src_kind, tgt)
    if is_mounted(p["node"]):
        die(f"{p['node']} is mounted; unmount it first")
    E = free_end(disk, t, parts, p, ss)
    if t["label"] == "dos" and len(parts) >= 4:
        die("MBR disk already has 4 partitions; no slot for the new partition")

    st = State()
    st.path = os.path.join(a.state_dir, "state.json")
    label = (a.label or blkid(p["node"], "LABEL") or "DATA")
    if tgt in ("fat32", "exfat", "xfs"):
        label = label.replace(" ", "_")
    if tgt == "fat32":
        label = label.upper()
    label = label[:TARGETS[tgt]["lab"]]
    st.update(disk=disk, ss=ss, label_type=t["label"], S=p["start"], E=E,
              src_start=p["start"], src_kind=src_kind, src_type=fstype, tgt=tgt,
              align=max(1, MiB // ss), round=0, phase="shrink", tgt_node=None, label=label,
              verify=a.verify, src_slack_mib=a.src_slack_mib, include_system=a.include_system,
              state_dir=a.state_dir, unmovable=[], margin=64 * MiB)

    # ---- source checks
    if src_kind == "ntfs":
        out = run(["ntfsresize", "--info", "--force", "--no-progress-bar", p["node"]], check=False)
        if "hibernat" in out.lower() or "unclean" in out.lower():
            die("NTFS is hibernated / not cleanly unmounted. Boot Windows, disable Fast "
                "Startup, shut down fully (or run chkdsk), then try again.")
    smnt = os.path.join(a.state_dir, "mnt-src")
    mount_fs(src_kind, p["node"], smnt, ro=True)
    try:
        if src_kind == "btrfs":
            if run(["btrfs", "subvolume", "list", smnt]).strip():
                die("this btrfs has subvolumes/snapshots; delete them (or convert by hand) first")
            if run(["btrfs", "filesystem", "show", smnt]).count("devid") > 1:
                die("multi-device btrfs isn't supported")
        if TARGETS[tgt]["maxfile"]:
            big = [os.path.relpath(os.path.join(r, f), smnt) for r, _, fs in os.walk(smnt)
                   for f in fs if os.path.isfile(os.path.join(r, f)) and
                   os.path.getsize(os.path.join(r, f)) > TARGETS[tgt]["maxfile"]]
            big = [b for b in big if not is_skipped(st, b)]
            if big:
                die(f"{len(big)} file(s) are bigger than 4 GB, which {TARGETS[tgt]['name']} can't "
                    "store. Move them off first, or pick exFAT/NTFS instead:\n  " + "\n  ".join(big[:20]))
    finally:
        umount(smnt)

    used = src_min_bytes(st, p["node"])
    total = p["size"] * ss
    avail = (E - p["start"] + 1) * ss - used - a.src_slack_mib * MiB
    if avail < a.min_free_gb * GB:
        die(f"only {avail / GB:.1f} GB of working space is available (free space on "
            f"{p['node']}); at least {a.min_free_gb:g} GB is required. Move some files off "
            "the drive (or empty the Recycle Bin / trash) and try again.")
    chunk = None
    if a.chunk_gb:
        if a.chunk_gb < a.min_free_gb:
            die(f"working space must be at least {a.min_free_gb:g} GB")
        chunk = int(a.chunk_gb * GB)
        if chunk >= avail:
            log(f"working space {a.chunk_gb:g} GB >= available; using all {avail / GB:.1f} GB")
            chunk = None
    work = chunk or avail
    passes = max(1, -(-used // work))
    st["chunk"] = chunk
    print(f"""
  disk            {disk} ({t['label']}, {ss}-byte sectors)
  source          {p['node']}  {fstype}  {human(total)}  (data ~{human(used)})
  target          {TARGETS[tgt]['name']}, label '{label}'
  working space   {work / GB:.1f} GB per pass (max available {avail / GB:.1f} GB)
                  -> about {passes} pass{'es' if passes != 1 else ''}
""")
    if ps5:
        print("  PS5: the drive will be exFAT, which the PS5 reads for videos, music, screenshots,\n"
              "  saved-data backups and system updates (Media Gallery / Settings > Storage).\n"
              "  It can't hold games: for that the PS5 must format the drive itself as\n"
              "  'USB extended storage', which erases it.\n")
    if TARGETS[tgt]["win"] and src_kind in ("ext", "btrfs"):
        print("  Note: Linux permissions, owners and symlinks can't be stored on "
              f"{TARGETS[tgt]['name']};\n  symlinks/special files are listed and left behind; "
              "names with \\ : * ? \" < > | are renamed.\n")
    print("  BACK UP the drive first. Keep the computer on mains power until DONE.\n"
          f"  Progress is saved in {a.state_dir} so an interrupted run can be resumed.\n")
    if a.health_check:
        h = health_check(disk, p["node"])
        print_health(h)
        if h["verdict"] == "fail" and not a.ignore_check_failures:
            die("health check failed - not converting (use --ignore-check-failures to override)")
    if a.block_check:
        r = run_block_scan(disk, a.partition, "work")
        if (r["bad_blocks"] or not r["complete"]) and not a.ignore_check_failures:
            die("bad-block scan found problems or was stopped - not converting")
    print(DISCLAIMER)
    if not a.yes and input(f"Type the partition name {p['node']} to begin: ") != p["node"]:
        die("aborted")
    st.save()
    drive(st, a.yes)


def main():
    global STATE_DIR
    ap = argparse.ArgumentParser(description="Convert a partition's filesystem in place, in passes.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start", help="begin converting a partition")
    s.add_argument("disk", help="whole disk, e.g. /dev/sdb")
    s.add_argument("partition", type=int, help="partition number, e.g. 1")
    s.add_argument("--to", required=True, choices=sorted(TARGETS) + ["ps5"],
                   help="target filesystem; 'ps5' = exFAT set up for a PlayStation 5 (label PS5)")
    s.add_argument("--chunk-gb", type=float,
                   help=f"working space per pass in GB (min {MIN_CHUNK_GB}; default: all free space)")
    s.add_argument("--label", help="volume label for the new filesystem (default: keep current)")
    s.add_argument("--verify", choices=["hash", "size"], default="hash",
                   help="check before deleting each source file (default: hash)")
    s.add_argument("--src-slack-mib", type=int, default=256,
                   help="extra room left in the source above its minimum (default 256)")
    s.add_argument("--min-free-gb", type=float, default=MIN_CHUNK_GB, help=argparse.SUPPRESS)
    s.add_argument("--include-system", action="store_true",
                   help="also move System Volume Information, $RECYCLE.BIN, pagefile, lost+found...")
    s.add_argument("--health-check", action="store_true", help="check drive health (SMART + filesystem) first")
    s.add_argument("--block-check", action="store_true",
                   help="read-scan every block the conversion will touch first (slow)")
    s.add_argument("--ignore-check-failures", action="store_true", help=argparse.SUPPRESS)
    hc = sub.add_parser("health", help="read-only health check (SMART + filesystem)")
    hc.add_argument("disk")
    hc.add_argument("partition", type=int, nargs="?")
    bc = sub.add_parser("blockcheck", help="read-only bad-block scan")
    bc.add_argument("disk")
    bc.add_argument("partition", type=int, nargs="?")
    bc.add_argument("--range", choices=["work", "partition", "disk"], default="work",
                    help="work = the partition + free space the conversion uses (default)")
    r = sub.add_parser("resume", help="continue after interruption")
    q = sub.add_parser("status", help="show progress")
    for x in (s, r, q):
        x.add_argument("--state-dir", required=True, help="folder for state/logs (must survive reboot)")
        x.add_argument("--yes", action="store_true", help="don't ask for confirmations")
    a = ap.parse_args()

    if a.cmd in ("health", "blockcheck"):
        if os.geteuid() != 0:
            die("run as root")
        ensure_nodes(a.disk)
        sys.exit(cmd_health(a) if a.cmd == "health" else cmd_blockcheck(a))
    os.makedirs(a.state_dir, exist_ok=True)
    a.state_dir = os.path.abspath(a.state_dir)
    STATE_DIR = a.state_dir
    st = State.load(a.state_dir)
    if a.cmd == "status":
        print(json.dumps({k: v for k, v in st.items() if k not in ("unmovable", "failed")}, indent=2))
        return
    if os.geteuid() != 0:
        die("run as root")
    if a.cmd == "start":
        if st.get("phase") and st["phase"] != "done":
            die("a conversion is already in progress in this state dir; use `resume`")
        cmd_start(a)
    else:
        if not st.get("phase"):
            die("no conversion state found")
        st.path = os.path.join(a.state_dir, "state.json")
        drive(st, a.yes)


if __name__ == "__main__":
    main()
