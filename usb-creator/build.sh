#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Build the Windows USB Creator on Linux (Ubuntu): sudo apt install mono-devel binutils-mingw-w64-x86-64
set -e
cd "$(dirname "$0")"
x86_64-w64-mingw32-windres --no-use-temp-file --preprocessor=cat -O res -o app.res app.rc
mcs -sdk:4.5 -target:winexe -optimize+ -platform:anycpu -win32res:app.res \
    -r:System.Windows.Forms.dll -r:System.Drawing.dll -r:System.Management.dll \
    -resource:logo96.png,logo96.png -out:PartitionSwapper-USB-Creator.exe Program.cs
ls -la PartitionSwapper-USB-Creator.exe
