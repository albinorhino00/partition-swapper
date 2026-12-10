Partition Swapper USB Creator for Linux
=======================================

Makes the Partition Swapper boot USB on Linux. It downloads the image if needed
(about 600 MB, checked with SHA-256), writes it to the USB drive you pick, and reads
it back to verify. Everything on that USB drive is erased.

Run it:
  1. Open a terminal in this folder.
  2. ./partitionswapper-usb-creator
     (or: python3 partitionswapper-usb-creator)

It asks for your password to get administrator rights. A window opens if python3-tk is
installed (Ubuntu/Debian: sudo apt install python3-tk); otherwise it runs in the terminal.

Already have the ISO?  ./partitionswapper-usb-creator --iso partitionswapper-live.iso
Terminal only:         ./partitionswapper-usb-creator --cli

Needs: Python 3.8+, lsblk (util-linux). Works on Ubuntu, Debian, Fedora, Mint, Arch, etc.

Partition Swapper is provided as-is, with no warranty. Apps By Us LLC accepts no liability
for lost or damaged data. Back up first. Free software (GPL-3.0); please don't sell or
redistribute it without permission. https://appsbyus.store/partition-swapper/
If it helped you, please consider donating $3: https://appsbyus.store/partition-swapper/#donate
