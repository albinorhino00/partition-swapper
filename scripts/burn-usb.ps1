<#
  burn-usb.ps1 - write partitionswapper-live.iso to a USB stick (Windows 10/11).

  Easiest: double-click burn-usb.bat (it asks for administrator rights).
  Or, in an Administrator PowerShell:
      powershell -ExecutionPolicy Bypass -File .\burn-usb.ps1 [-Iso path\to\image.iso] [-NoVerify]

  EVERYTHING on the chosen USB stick is erased. Only USB disks are offered.
#>
param(
    [string]$Iso,
    [switch]$NoVerify
)
$ErrorActionPreference = 'Stop'

function Fail($msg) { Write-Host "`nERROR: $msg" -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }

# ---- admin check
$id = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not (New-Object Security.Principal.WindowsPrincipal $id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Fail "Run this as Administrator (double-click burn-usb.bat, or right-click PowerShell > Run as administrator)."
}

# ---- find the image
if (-not $Iso) {
    $candidates = @()
    foreach ($dir in @($PSScriptRoot, (Join-Path $env:USERPROFILE 'Downloads'))) {
        if ($dir -and (Test-Path $dir)) { $candidates += Get-ChildItem -Path $dir -Filter 'partitionswapper-live*.iso' -File -ErrorAction SilentlyContinue }
    }
    if ($candidates.Count -eq 0) {
        # downloaded in parts? (partitionswapper-live.iso.part1, .part2, ...) -> join them
        foreach ($dir in @($PSScriptRoot, (Join-Path $env:USERPROFILE 'Downloads'))) {
            if (-not $dir -or -not (Test-Path $dir)) { continue }
            $parts = @(Get-ChildItem -Path $dir -Filter 'partitionswapper-live.iso.part*' -File -ErrorAction SilentlyContinue |
                       Sort-Object { [int]($_.Name -replace '.*part', '') })
            if ($parts.Count -gt 0) {
                $joined = Join-Path $dir 'partitionswapper-live.iso'
                Write-Host "Joining $($parts.Count) parts into $joined ..."
                $out = [IO.File]::Create($joined)
                try { foreach ($p in $parts) { $in = [IO.File]::OpenRead($p.FullName); $in.CopyTo($out); $in.Close() } }
                finally { $out.Close() }
                $candidates = @(Get-Item $joined)
                break
            }
        }
    }
    if ($candidates.Count -eq 0) { $Iso = Read-Host "Path to partitionswapper-live.iso" }
    else { $Iso = ($candidates | Sort-Object LastWriteTime -Descending | Select-Object -First 1).FullName }
}
$Iso = $Iso.Trim('"')
if (-not (Test-Path $Iso)) { Fail "Image not found: $Iso" }
$isoLen = (Get-Item $Iso).Length
Write-Host "`nImage: $Iso  ($([math]::Round($isoLen/1MB)) MB)"

# ---- optional checksum
$shaFile = "$Iso.sha256"
if (Test-Path $shaFile) {
    Write-Host "Checking image checksum..."
    $want = ((Get-Content $shaFile -Raw).Trim() -split '\s+')[0].ToLower()
    $have = (Get-FileHash -Algorithm SHA256 $Iso).Hash.ToLower()
    if ($want -ne $have) { Fail "Checksum mismatch - the download is damaged. Download the .iso again." }
    Write-Host "Checksum OK" -ForegroundColor Green
}

# ---- pick the USB disk
$disks = @(Get-Disk | Where-Object { $_.BusType -eq 'USB' -and -not $_.IsBoot -and -not $_.IsSystem })
if ($disks.Count -eq 0) { Fail "No USB disk found. Plug in the USB stick and try again." }
Write-Host "`nUSB disks:`n"
foreach ($d in $disks) {
    $letters = (Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue | Where-Object DriveLetter | ForEach-Object { "$($_.DriveLetter):" }) -join ' '
    "  Disk {0,-3} {1,8:N1} GB   {2}   {3}" -f $d.Number, ($d.Size/1GB), $d.FriendlyName, $letters | Write-Host
}
$num = Read-Host "`nDisk number of the USB stick to ERASE and write"
$disk = $disks | Where-Object { "$($_.Number)" -eq $num.Trim() }
if (-not $disk) { Fail "'$num' is not one of the USB disks listed." }
if ($disk.Size -lt $isoLen) { Fail "That disk is smaller than the image." }

Write-Host "`nALL DATA on Disk $($disk.Number) ($($disk.FriendlyName), $([math]::Round($disk.Size/1GB,1)) GB) will be destroyed." -ForegroundColor Yellow
if ((Read-Host "Type ERASE to continue") -cne 'ERASE') { Fail "Cancelled." }

# ---- raw disk access helper
Add-Type -TypeDefinition @"
using System;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
public static class RawDisk {
    [DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
    static extern SafeFileHandle CreateFile(string name, uint access, uint share, IntPtr sa, uint disp, uint flags, IntPtr tmpl);
    public static FileStream Open(int disk) {
        // GENERIC_READ|GENERIC_WRITE, share read/write, OPEN_EXISTING, FILE_FLAG_WRITE_THROUGH
        SafeFileHandle h = CreateFile(@"\\.\PhysicalDrive" + disk, 0xC0000000, 3, IntPtr.Zero, 3, 0x80000000, IntPtr.Zero);
        if (h.IsInvalid) throw new IOException("Cannot open disk (error " + Marshal.GetLastWin32Error() + ")");
        return new FileStream(h, FileAccess.ReadWrite, 1, false);
    }
}
"@

# ---- remove all partitions so Windows has nothing mounted on the stick
Write-Host "`nPreparing disk..."
try { Set-Disk -Number $disk.Number -IsReadOnly $false } catch {}
try { Clear-Disk -Number $disk.Number -RemoveData -RemoveOEM -Confirm:$false } catch { Write-Host "  (disk already empty)" }
Start-Sleep -Seconds 2

$chunk = 4MB
$buf = New-Object byte[] $chunk
$first = New-Object byte[] $chunk
$src = [IO.File]::OpenRead($Iso)
$dst = [RawDisk]::Open($disk.Number)
try {
    # wipe the first 4 MB so no partition table is visible while writing
    $dst.Position = 0; $dst.Write((New-Object byte[] $chunk), 0, $chunk); $dst.Flush()
    # keep the image's first 4 MB aside; it is written LAST, so Windows cannot
    # mount anything on the stick halfway through
    $n = $src.Read($first, 0, $chunk)
    $firstLen = $n
    $written = [long]$n
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while (($n = $src.Read($buf, 0, $chunk)) -gt 0) {
        if ($n % 4096) { [Array]::Clear($buf, $n, 4096 - ($n % 4096)); $n += 4096 - ($n % 4096) }
        $dst.Position = $written
        $dst.Write($buf, 0, $n)
        $written += $n
        $pct = [int](100 * $written / $isoLen)
        $mbs = [math]::Round(($written / 1MB) / [math]::Max(1, $sw.Elapsed.TotalSeconds), 1)
        Write-Progress -Activity "Writing USB stick" -Status "$pct%  ($mbs MB/s)" -PercentComplete ([math]::Min(100,$pct))
    }
    $dst.Position = 0
    $dst.Write($first, 0, $firstLen)
    $dst.Flush()
    Write-Progress -Activity "Writing USB stick" -Completed

    if (-not $NoVerify) {
        Write-Host "Verifying..."
        $src.Position = 0; $dst.Position = 0
        $a = [Security.Cryptography.SHA256]::Create(); $b = [Security.Cryptography.SHA256]::Create()
        $buf2 = New-Object byte[] $chunk
        $left = $isoLen
        while ($left -gt 0) {
            $want = [int][math]::Min($chunk, $left)
            $r1 = $src.Read($buf, 0, $want)
            $readLen = $want; if ($readLen % 4096) { $readLen += 4096 - ($readLen % 4096) }
            $r2 = $dst.Read($buf2, 0, $readLen)
            [void]$a.TransformBlock($buf, 0, $r1, $null, 0)
            [void]$b.TransformBlock($buf2, 0, $r1, $null, 0)
            $left -= $r1
            Write-Progress -Activity "Verifying USB stick" -PercentComplete ([int](100 - 100 * $left / $isoLen))
        }
        [void]$a.TransformFinalBlock(@(), 0, 0); [void]$b.TransformFinalBlock(@(), 0, 0)
        Write-Progress -Activity "Verifying USB stick" -Completed
        if ([BitConverter]::ToString($a.Hash) -ne [BitConverter]::ToString($b.Hash)) {
            Fail "Verification FAILED - the USB stick may be faulty. Try another stick."
        }
        Write-Host "Verified OK" -ForegroundColor Green
    }
} finally {
    $dst.Close(); $src.Close()
}
try { Update-Disk -Number $disk.Number } catch {}

Write-Host @"

Done! The USB stick is ready.

 * If Windows says "You need to format the disk before you can use it", click CANCEL.
   (That is the stick's small progress partition - formatting it would break resume.)
 * Boot the computer with the drive to convert from this stick (boot menu key is
   usually F12, F11, F8, Esc or F9). Secure Boot can stay ON.
 * In Windows first: turn off Fast Startup and shut down fully.
"@ -ForegroundColor Green
Read-Host "Press Enter to close"
