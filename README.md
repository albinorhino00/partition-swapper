<p align="center">
  <img src="docs/logo.png" alt="Partition Swapper" width="560">
</p>

<p align="center">
  <b>Change a drive's format in place, without losing your files.</b><br>
  Free and open source (GPL-3.0) · by Apps By Us LLC
</p>

<p align="center">
  <a href="https://appsbyus.store/downloads/PartitionSwapper-USB-Creator.exe"><b>⬇ Download the USB Creator for Windows</b></a>
  &nbsp;·&nbsp;
  <a href="https://github.com/albinorhino00/partition-swapper/releases/latest/download/partitionswapper-live.iso">Download the ISO</a>
  &nbsp;·&nbsp;
  <a href="https://albinorhino00.github.io/partition-swapper/">Website</a>
</p>

---

Partition Swapper turns a drive from one format into another — for example **NTFS → exFAT**,
**NTFS → ext4**, or **ext4 → NTFS** — *without* needing a second drive to hold your files
while it works. It runs from a bootable USB stick with a simple point-and-click interface.

> ⚠ **Back up first.** Partition Swapper is provided as-is with no warranty; Apps By Us LLC accepts
> no liability for lost or damaged data. See the [disclaimer](DISCLAIMER.md).

<p align="center"><img src="docs/screenshot-ps5.png" alt="Partition Swapper with the NTFS to PS5 option selected" width="760"></p>

## What it can do

| Convert **from** | Convert **to** |
|---|---|
| NTFS, ext2, ext3, ext4, btrfs | exFAT, NTFS, FAT32, ext4, btrfs, XFS |

- **NTFS → PS5 (exFAT)** one-click option: makes a drive your PlayStation 5 can read for videos,
  music, screenshots/clips, saved-data backups and system-update files.
  *(To store games, the PS5 has to format the drive itself as "USB extended storage", which erases it.)*
- **Every file is copied, checked with SHA-256, and only then removed** from the old format.
- **Power cut? Crash?** Boot the USB again and click **Resume** — progress is saved after every step.
- **Optional checks first:** drive **health check** (SMART + filesystem) and a read-only **bad-block scan**.
- **You choose the working space** per pass (minimum 25 GB free): more = fewer passes = faster.
- Boots on BIOS and UEFI PCs, **Secure Boot can stay on**.

exFAT, FAT32 and XFS can't be converted *from*, because no reliable tool can shrink them.

## How to use it

1. **Back up anything you can't afford to lose.** The tool is careful, but it rewrites the
   partition table and moves raw data.
2. **Make the USB stick** (1 GB or more; it will be erased):
   - **Windows:** run **[PartitionSwapper-USB-Creator.exe](https://appsbyus.store/downloads/PartitionSwapper-USB-Creator.exe)**.
     It downloads the ISO (about 470 MB), checks it, writes the stick, verifies it and can
     restart your PC straight into it. Windows SmartScreen may warn the first time because the
     program isn't code-signed yet: click **More info → Run anyway**.
   - **Linux:** download **[PartitionSwapper-USB-Creator-Linux.tar.gz](https://appsbyus.store/downloads/PartitionSwapper-USB-Creator-Linux.tar.gz)**,
     extract it and run `./partitionswapper-usb-creator`. Same steps as the Windows version, in a window or the terminal.
   - **macOS / other:** download the ISO and use balenaEtcher, or `sudo sh scripts/burn-usb.sh`.
3. **In Windows:** empty the Recycle Bin, make sure the drive has **25 GB+ free**, and turn off
   *Fast Startup* if you'll convert an NTFS drive.
4. **Boot from the USB** (boot-menu key: F12, F11, F8, F9 or Esc). The Partition Swapper window
   opens by itself.
5. Pick the partition, pick the new format (or **NTFS → PS5**), click **Start conversion** and
   type the partition name to confirm. Leave the PC on until it says **Done**.

## How it works

Each pass shrinks the old filesystem to the minimum, slides its data to the end of the disk,
grows the new filesystem into the freed space, and moves files across (copy → verify → delete).
That repeats until the old filesystem is empty, then the new one takes the whole partition.
exFAT and FAT32 normally can't be grown, so they are formatted once at their final size and
"revealed" a pass at a time. Every step is check-pointed, including the raw data slide, so an
interrupted run resumes safely. Details are in the comments at the top of
[`src/partitionswapper.py`](src/partitionswapper.py).

## Command line

```sh
sudo partitionswapper.py start /dev/sdX 1 --to exfat --state-dir /mnt/state   # or --to ps5
sudo partitionswapper.py resume --state-dir /mnt/state
sudo partitionswapper.py health /dev/sdX 1          # SMART + filesystem check (read-only)
sudo partitionswapper.py blockcheck /dev/sdX 1      # bad-block scan (read-only, slow)
```

## Building it yourself

- **Live ISO** (Ubuntu 24.04 host, root): `sudo live/build-live.sh` → `live/out/partitionswapper-live.iso`
- **USB Creator** (Linux with mono): `sudo apt install mono-devel binutils-mingw-w64-x86-64`, then `usb-creator/build.sh`

## ⚠ Disclaimer: no liability for lost or damaged data

**Use Partition Swapper at your own risk.** Converting a drive rewrites its partition table and
moves raw data, and files can be lost or damaged (power cuts, failing drives, user error or bugs).
Partition Swapper is provided **"as is", with no warranty**, and **Apps By Us LLC and the
contributors accept no liability for any data that is lost, corrupted or damaged**, or for any
other damage or data-recovery costs arising from its use. **Back up everything first.**
Full text: [DISCLAIMER.md](DISCLAIMER.md).

## Status and safety

Partition Swapper has been tested on virtual disks (every source/target pair, crash-and-resume
during the data slide, injected bad sectors) but is new software. **Test it on a drive you have
backed up first**, and please [report problems](https://github.com/albinorhino00/partition-swapper/issues).
Don't use it on the drive your operating system runs from.

## 🚫 Do not sell or redistribute

Partition Swapper is free. **Do not sell it under any circumstances**, and please don't re-upload or
redistribute it without written permission from Apps By Us LLC. Official downloads are only at
[appsbyus.store/partition-swapper](https://appsbyus.store/partition-swapper/) and this GitHub repository.
The **Partition Swapper™** name and logo belong to Apps By Us LLC and may not be used on copies that are
redistributed or sold without permission; modified versions must use a different name and logo.

If Partition Swapper helped you, you can [donate $3](https://appsbyus.store/partition-swapper/#donate). Thank you!

## Licence

Partition Swapper is free software: you can redistribute it and/or modify it under the terms of
the **GNU General Public License v3.0 or later** — see [LICENSE](LICENSE). It comes with
**no warranty**. The live ISO also contains Ubuntu and other open-source software under their
own licences; see [THIRD-PARTY.md](THIRD-PARTY.md).

© 2026 Apps By Us LLC
