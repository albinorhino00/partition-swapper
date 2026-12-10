// SPDX-License-Identifier: GPL-3.0-or-later
// Partition Swapper - USB Creator  (Apps By Us LLC)
// Writes partitionswapper-live.iso (or its .part1/.part2 pieces) to a USB drive,
// verifies it, and restarts the PC so it boots from the USB. If the image isn't next
// to the program it is downloaded from the project's GitHub release and checked.
// Free software, GPL-3.0-or-later.
//
// Build (on Linux with mono):  see build.sh
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Net;
using System.Management;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32.SafeHandles;

namespace AppsByUs.UsbCreator
{
    static class Program
    {
        public static bool Demo = Environment.GetEnvironmentVariable("PCUSB_DEMO") == "1";

        [STAThread]
        static void Main()
        {
            if (!Demo && !IsAdmin())
            {
                try
                {
                    Process.Start(new ProcessStartInfo(Application.ExecutablePath)
                        { UseShellExecute = true, Verb = "runas" });
                }
                catch (Win32Exception) { /* user said No to the admin prompt */ }
                return;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm());
        }

        static bool IsAdmin()
        {
            try { return new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator); }
            catch { return false; }
        }
    }

    // ------------------------------------------------------------------ Win32
    static class Native
    {
        public const uint GENERIC_READ = 0x80000000, GENERIC_WRITE = 0x40000000;
        public const uint FILE_SHARE_READ = 1, FILE_SHARE_WRITE = 2, OPEN_EXISTING = 3;
        public const uint FILE_FLAG_WRITE_THROUGH = 0x80000000;
        public const uint IOCTL_DISK_UPDATE_PROPERTIES = 0x00070140;

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern SafeFileHandle CreateFile(string name, uint access, uint share, IntPtr sa,
            uint disposition, uint flags, IntPtr template);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool WriteFile(SafeFileHandle h, byte[] buf, int n, out int written, IntPtr ov);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool ReadFile(SafeFileHandle h, byte[] buf, int n, out int read, IntPtr ov);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool SetFilePointerEx(SafeFileHandle h, long dist, out long newPos, uint method);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool FlushFileBuffers(SafeFileHandle h);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool DeviceIoControl(SafeFileHandle h, uint code, IntPtr inBuf, int inSize,
            IntPtr outBuf, int outSize, out int returned, IntPtr ov);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool GetFirmwareType(ref int type);   // 1 = BIOS, 2 = UEFI
    }

    // ------------------------------------------------------------- the image
    class ImageSource
    {
        public List<string> Files = new List<string>();
        public long Length;
        public string ExpectedSha;   // lower-case hex, or null
        public string Describe;

        // All-in-one build: the ISO is appended to this .exe, followed by a 48-byte trailer:
        // 32-byte SHA-256 of the ISO, 8-byte little-endian ISO length, 8-byte magic "PSWAPISO".
        public string SelfPath; public long SelfOffset;
        public const string Magic = "PSWAPISO";

        public static ImageSource FromSelf()
        {
            try
            {
                string exe = System.Reflection.Assembly.GetExecutingAssembly().Location;
                using (var f = new FileStream(exe, FileMode.Open, FileAccess.Read, FileShare.Read))
                {
                    if (f.Length < 48 + 1000000) return null;
                    var t = new byte[48];
                    f.Seek(-48, SeekOrigin.End);
                    if (f.Read(t, 0, 48) != 48) return null;
                    if (System.Text.Encoding.ASCII.GetString(t, 40, 8) != Magic) return null;
                    long len = BitConverter.ToInt64(t, 32);
                    long off = f.Length - 48 - len;
                    if (len <= 0 || off < 4096) return null;
                    var img = new ImageSource { SelfPath = exe, SelfOffset = off, Length = len };
                    img.ExpectedSha = BitConverter.ToString(t, 0, 32).Replace("-", "").ToLowerInvariant();
                    img.Describe = string.Format("Built-in image  ·  {0:N0} MB", len / 1000000);
                    return img;
                }
            }
            catch { return null; }
        }

        public static ImageSource Find(out string error)
        {
            error = null;
            var self = FromSelf();
            if (self != null) return self;
            var dirs = new List<string> { AppDomain.CurrentDomain.BaseDirectory };
            string dl = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Downloads");
            if (Directory.Exists(dl)) dirs.Add(dl);
            foreach (var dir in dirs)
            {
                var img = new ImageSource();
                string iso = null;
                foreach (var name in new[] { "partitionswapper-live.iso", "diskswitcher-live.iso", "partconvert-live.iso" })
                {
                    string cand = Path.Combine(dir, name);
                    if (File.Exists(cand)) { img.Files.Add(cand); iso = cand; break; }
                    for (int i = 1; File.Exists(cand + ".part" + i); i++) img.Files.Add(cand + ".part" + i);
                    if (img.Files.Count > 0) { iso = cand; break; }
                }
                if (img.Files.Count == 0) continue;
                img.Length = img.Files.Sum(f => new FileInfo(f).Length);
                string sha = iso + ".sha256";
                if (File.Exists(sha))
                {
                    var tok = File.ReadAllText(sha).Trim().Split(new[] { ' ', '\t', '\r', '\n' },
                        StringSplitOptions.RemoveEmptyEntries);
                    if (tok.Length > 0 && Regex.IsMatch(tok[0], "^[0-9a-fA-F]{64}$"))
                        img.ExpectedSha = tok[0].ToLowerInvariant();
                }
                img.Describe = string.Format("{0}  ·  {1:N0} MB{2}", Path.GetFileName(iso), img.Length / 1000000,
                    img.Files.Count > 1 ? string.Format("  ·  in {0} parts", img.Files.Count) : "");
                return img;
            }
            error = "The Partition Swapper image wasn't found. Put partitionswapper-live.iso " +
                    "(or partitionswapper-live.iso.part1 and .part2) in the same folder as this program.";
            return null;
        }

        public Stream Open()
        {
            if (SelfPath != null) return new SliceStream(SelfPath, SelfOffset, Length);
            return new ConcatStream(Files);
        }

        public static ImageSource FromFile(string path, string sha)
        {
            var img = new ImageSource();
            img.Files.Add(path);
            img.Length = new FileInfo(path).Length;
            img.ExpectedSha = sha;
            img.Describe = string.Format("{0}  ·  {1:N0} MB  ·  downloaded", Path.GetFileName(path), img.Length / 1000000);
            return img;
        }
    }

    // reads one region of a file (the image built into the all-in-one .exe)
    class SliceStream : Stream
    {
        readonly FileStream f; long left;
        public SliceStream(string path, long off, long len)
        {
            f = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20);
            f.Seek(off, SeekOrigin.Begin); left = len;
        }
        public override int Read(byte[] buf, int off, int count)
        {
            if (left <= 0) return 0;
            int n = f.Read(buf, off, (int)Math.Min(count, left));
            left -= n; return n;
        }
        protected override void Dispose(bool d) { f.Dispose(); base.Dispose(d); }
        public override bool CanRead { get { return true; } }
        public override bool CanSeek { get { return false; } }
        public override bool CanWrite { get { return false; } }
        public override long Length { get { throw new NotSupportedException(); } }
        public override long Position { get { throw new NotSupportedException(); } set { throw new NotSupportedException(); } }
        public override void Flush() { }
        public override long Seek(long o, SeekOrigin s) { throw new NotSupportedException(); }
        public override void SetLength(long v) { throw new NotSupportedException(); }
        public override void Write(byte[] b, int o, int c) { throw new NotSupportedException(); }
    }

    // reads several files one after another as if they were one
    class ConcatStream : Stream
    {
        readonly List<string> files; int idx = -1; FileStream cur;
        public ConcatStream(List<string> f) { files = f; Next(); }
        bool Next()
        {
            if (cur != null) cur.Dispose();
            idx++;
            cur = idx < files.Count ? new FileStream(files[idx], FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20) : null;
            return cur != null;
        }
        public override int Read(byte[] buf, int off, int count)
        {
            int total = 0;
            while (count > 0 && cur != null)
            {
                int n = cur.Read(buf, off, count);
                if (n == 0) { if (!Next()) break; continue; }
                total += n; off += n; count -= n;
            }
            return total;
        }
        protected override void Dispose(bool d) { if (cur != null) cur.Dispose(); base.Dispose(d); }
        public override bool CanRead { get { return true; } }
        public override bool CanSeek { get { return false; } }
        public override bool CanWrite { get { return false; } }
        public override long Length { get { throw new NotSupportedException(); } }
        public override long Position { get { throw new NotSupportedException(); } set { throw new NotSupportedException(); } }
        public override void Flush() { }
        public override long Seek(long o, SeekOrigin s) { throw new NotSupportedException(); }
        public override void SetLength(long v) { throw new NotSupportedException(); }
        public override void Write(byte[] b, int o, int c) { throw new NotSupportedException(); }
    }

    // ----------------------------------------------------------- USB drives
    class UsbDisk
    {
        public int Number; public string Name = ""; public long Size; public string Letters = "";
        public override string ToString() { return Name; }

        public static List<UsbDisk> List()
        {
            if (Program.Demo)
                return new List<UsbDisk> {
                    new UsbDisk { Number = 2, Name = "SanDisk Cruzer Blade", Size = 32008830976, Letters = "E:" },
                    new UsbDisk { Number = 3, Name = "Kingston DataTraveler 3.0", Size = 15502147584, Letters = "F:" } };
            var res = new List<UsbDisk>();
            try
            {
                var scope = new ManagementScope(@"\\.\root\Microsoft\Windows\Storage");
                var q = new ObjectQuery("SELECT Number, FriendlyName, Size, BusType, IsBoot, IsSystem FROM MSFT_Disk");
                using (var s = new ManagementObjectSearcher(scope, q))
                    foreach (ManagementObject d in s.Get())
                    {
                        int bus = Convert.ToInt32(d["BusType"]);
                        bool boot = d["IsBoot"] != null && (bool)d["IsBoot"];
                        bool sys = d["IsSystem"] != null && (bool)d["IsSystem"];
                        if ((bus == 7 || bus == 12) && !boot && !sys)      // 7 = USB, 12 = SD card
                            res.Add(new UsbDisk {
                                Number = Convert.ToInt32(d["Number"]),
                                Name = (d["FriendlyName"] ?? "USB drive").ToString().Trim(),
                                Size = Convert.ToInt64(d["Size"]) });
                    }
                foreach (var u in res)
                {
                    var pq = new ObjectQuery("SELECT DriveLetter FROM MSFT_Partition WHERE DiskNumber = " + u.Number);
                    using (var s = new ManagementObjectSearcher(scope, pq))
                        u.Letters = string.Join(" ", s.Get().Cast<ManagementObject>()
                            .Select(p => Convert.ToChar(p["DriveLetter"])).Where(c => c != '\0')
                            .Select(c => c + ":"));
                }
            }
            catch (Exception) { }
            return res.OrderBy(u => u.Number).ToList();
        }
    }

    // ------------------------------------------------------- the download
    static class Downloader
    {
        public const string Base = "https://github.com/albinorhino00/partition-swapper/releases/latest/download/";
        public const string IsoName = "partitionswapper-live.iso";

        static string Folder()
        {
            string exeDir = AppDomain.CurrentDomain.BaseDirectory;
            try
            {
                string t = Path.Combine(exeDir, ".write-test");
                File.WriteAllText(t, "x"); File.Delete(t);
                return exeDir;
            }
            catch
            {
                string d = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PartitionSwapper");
                Directory.CreateDirectory(d);
                return d;
            }
        }

        static HttpWebRequest Req(string url)
        {
            var r = (HttpWebRequest)WebRequest.Create(url);
            r.UserAgent = "PartitionSwapper-USB-Creator/2.0";
            r.AllowAutoRedirect = true;
            r.Timeout = 30000; r.ReadWriteTimeout = 60000;
            return r;
        }

        public static ImageSource Get(Writer.Report rep)
        {
            try { ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12 | (SecurityProtocolType)12288; }
            catch { ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12; }
            string dir = Folder();
            string iso = Path.Combine(dir, IsoName), part = iso + ".download";

            rep("Downloading the Partition Swapper image", 0, "getting the checksum");
            string sha;
            using (var resp = (HttpWebResponse)Req(Base + IsoName + ".sha256").GetResponse())
            using (var rd = new StreamReader(resp.GetResponseStream()))
                sha = rd.ReadToEnd().Trim().Split(new[] { ' ', '\t', '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries)[0].ToLowerInvariant();
            if (!Regex.IsMatch(sha, "^[0-9a-f]{64}$")) throw new Exception("The download server sent an invalid checksum.");

            if (File.Exists(iso) && Hash(iso, rep) == sha) return ImageSource.FromFile(iso, sha);

            for (int attempt = 1; ; attempt++)
            {
                long have = File.Exists(part) ? new FileInfo(part).Length : 0;
                try
                {
                    var r = Req(Base + IsoName);
                    if (have > 0) r.AddRange(have);
                    using (var resp = (HttpWebResponse)r.GetResponse())
                    {
                        bool resumed = have > 0 && resp.StatusCode == HttpStatusCode.PartialContent;
                        if (!resumed) have = 0;
                        long total = have + resp.ContentLength;
                        using (var src = resp.GetResponseStream())
                        using (var dst = new FileStream(part, resumed ? FileMode.Append : FileMode.Create, FileAccess.Write))
                        {
                            var buf = new byte[1 << 20]; int n; long done = have; var sw = Stopwatch.StartNew(); long t0 = have;
                            while ((n = src.Read(buf, 0, buf.Length)) > 0)
                            {
                                dst.Write(buf, 0, n); done += n;
                                double mbs = (done - t0) / 1e6 / Math.Max(0.1, sw.Elapsed.TotalSeconds);
                                double left = mbs > 0 ? (total - done) / 1e6 / mbs : 0;
                                rep("Downloading the Partition Swapper image", 100.0 * done / Math.Max(1, total),
                                    string.Format("{0:N0} of {1:N0} MB  ·  {2:N1} MB/s  ·  about {3:N0} min left",
                                        done / 1000000, total / 1000000, mbs, Math.Ceiling(left / 60)));
                            }
                        }
                    }
                    break;
                }
                catch (WebException) when (attempt < 5)
                {
                    rep("Connection dropped - retrying", 0, "attempt " + (attempt + 1) + " of 5");
                    Thread.Sleep(3000 * attempt);
                }
            }
            if (Hash(part, rep) != sha)
            {
                File.Delete(part);
                throw new Exception("The downloaded image didn't match its checksum, so it was deleted. Please try again.");
            }
            if (File.Exists(iso)) File.Delete(iso);
            File.Move(part, iso);
            File.WriteAllText(iso + ".sha256", sha + "  " + IsoName + "\n");
            return ImageSource.FromFile(iso, sha);
        }

        static string Hash(string path, Writer.Report rep)
        {
            using (var s = File.OpenRead(path))
            using (var sha = SHA256.Create())
            {
                var buf = new byte[4 << 20]; int n; long done = 0, len = s.Length;
                while ((n = s.Read(buf, 0, buf.Length)) > 0)
                {
                    sha.TransformBlock(buf, 0, n, null, 0); done += n;
                    rep("Checking the downloaded image", 100.0 * done / Math.Max(1, len), "");
                }
                sha.TransformFinalBlock(new byte[0], 0, 0);
                return BitConverter.ToString(sha.Hash).Replace("-", "").ToLowerInvariant();
            }
        }
    }

    // --------------------------------------------------------- the writer
    class Writer
    {
        public delegate void Report(string what, double pct, string detail);
        const int CH = 4 << 20;

        public static string HashImage(ImageSource img, Report rep)
        {
            using (var sha = SHA256.Create())
            using (var s = img.Open())
            {
                var buf = new byte[CH]; long done = 0; int n;
                while ((n = s.Read(buf, 0, CH)) > 0)
                {
                    sha.TransformBlock(buf, 0, n, null, 0);
                    done += n;
                    rep("Checking the image file", 100.0 * done / img.Length, "");
                }
                sha.TransformFinalBlock(new byte[0], 0, 0);
                return BitConverter.ToString(sha.Hash).Replace("-", "").ToLowerInvariant();
            }
        }

        static void Run(string exe, string args)
        {
            var p = Process.Start(new ProcessStartInfo(exe, args)
                { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true });
            p.StandardOutput.ReadToEnd(); p.StandardError.ReadToEnd();
            p.WaitForExit();
        }

        static void Seek(SafeFileHandle h, long pos)
        {
            long np;
            if (!Native.SetFilePointerEx(h, pos, out np, 0)) throw new Win32Exception(Marshal.GetLastWin32Error());
        }
        static void WriteAt(SafeFileHandle h, long pos, byte[] buf, int n)
        {
            Seek(h, pos);
            int w;
            if (!Native.WriteFile(h, buf, n, out w, IntPtr.Zero) || w != n)
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Writing to the USB drive failed");
        }
        static int Pad(int n) { return (n + 4095) / 4096 * 4096; }

        public static void Write(UsbDisk d, ImageSource img, Report rep)
        {
            if (Program.Demo) { for (int i = 0; i <= 100; i += 2) { rep("Writing", i, "demo"); Thread.Sleep(40); } return; }
            if (d.Size < img.Length) throw new Exception("This USB drive is too small for the image.");

            // 1. image intact?
            if (img.ExpectedSha != null)
            {
                string got = HashImage(img, rep);
                if (got != img.ExpectedSha)
                    throw new Exception("The image file is damaged (checksum mismatch). Download it again.");
            }

            // 2. remove the USB's partitions so Windows has nothing mounted on it
            rep("Preparing the USB drive", 0, "removing old partitions");
            Run("powershell.exe", "-NoProfile -NonInteractive -Command \"$ErrorActionPreference='SilentlyContinue';" +
                " Set-Disk -Number " + d.Number + " -IsOffline $false; Set-Disk -Number " + d.Number + " -IsReadOnly $false;" +
                " Clear-Disk -Number " + d.Number + " -RemoveData -RemoveOEM -Confirm:$false\"");
            Thread.Sleep(2000);

            string path = @"\\.\PhysicalDrive" + d.Number;
            using (var h = Native.CreateFile(path, Native.GENERIC_READ | Native.GENERIC_WRITE,
                       Native.FILE_SHARE_READ | Native.FILE_SHARE_WRITE, IntPtr.Zero, Native.OPEN_EXISTING,
                       Native.FILE_FLAG_WRITE_THROUGH, IntPtr.Zero))
            {
                if (h.IsInvalid)
                    throw new Win32Exception(Marshal.GetLastWin32Error(), "Can't open the USB drive. Close any windows " +
                        "showing it and try again.");
                var buf = new byte[CH];
                var first = new byte[CH];
                string written;

                // 3. write: blank the start first, write everything else, and the first 4 MB LAST,
                //    so Windows can't mount the stick half-way through
                WriteAt(h, 0, new byte[CH], CH);
                using (var sha = SHA256.Create())
                using (var s = img.Open())
                {
                    int firstLen = ReadFull(s, first, CH);
                    sha.TransformBlock(first, 0, firstLen, null, 0);
                    long pos = firstLen; int n; var sw = Stopwatch.StartNew();
                    while ((n = ReadFull(s, buf, CH)) > 0)
                    {
                        sha.TransformBlock(buf, 0, n, null, 0);
                        int pn = Pad(n);
                        if (pn > n) Array.Clear(buf, n, pn - n);
                        WriteAt(h, pos, buf, pn);
                        pos += n;
                        rep("Writing the USB drive", 100.0 * pos / img.Length,
                            string.Format("{0:N0} of {1:N0} MB  ·  {2:N1} MB/s", pos / 1000000, img.Length / 1000000,
                                pos / 1e6 / Math.Max(0.1, sw.Elapsed.TotalSeconds)));
                    }
                    int fp = Pad(firstLen);
                    if (fp > firstLen) Array.Clear(first, firstLen, fp - firstLen);
                    WriteAt(h, 0, first, fp);
                    Native.FlushFileBuffers(h);
                    sha.TransformFinalBlock(new byte[0], 0, 0);
                    written = BitConverter.ToString(sha.Hash).Replace("-", "");
                }

                // 4. read it back and compare
                using (var sha = SHA256.Create())
                {
                    long left = img.Length, pos = 0;
                    while (left > 0)
                    {
                        int want = (int)Math.Min(CH, left), pn = Pad(want), r;
                        Seek(h, pos);
                        if (!Native.ReadFile(h, buf, pn, out r, IntPtr.Zero) || r < want)
                            throw new Win32Exception(Marshal.GetLastWin32Error(), "Reading back the USB drive failed");
                        sha.TransformBlock(buf, 0, want, null, 0);
                        pos += want; left -= want;
                        rep("Verifying the USB drive", 100.0 * pos / img.Length, "");
                    }
                    sha.TransformFinalBlock(new byte[0], 0, 0);
                    if (BitConverter.ToString(sha.Hash).Replace("-", "") != written)
                        throw new Exception("Verification failed - the USB drive may be faulty. Try another one.");
                }
                int ret;
                Native.DeviceIoControl(h, Native.IOCTL_DISK_UPDATE_PROPERTIES, IntPtr.Zero, 0, IntPtr.Zero, 0, out ret, IntPtr.Zero);
            }
        }

        static int ReadFull(Stream s, byte[] buf, int count)
        {
            int total = 0, n;
            while (total < count && (n = s.Read(buf, total, count - total)) > 0) total += n;
            return total;
        }
    }

    // ------------------------------------------------------------ restart
    static class Restarter
    {
        static string RunOut(string exe, string args, out int code)
        {
            var p = Process.Start(new ProcessStartInfo(exe, args)
                { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true });
            string o = p.StandardOutput.ReadToEnd(); p.WaitForExit(); code = p.ExitCode; return o;
        }

        public static bool IsUefi()
        {
            try { int t = 0; return Native.GetFirmwareType(ref t) && t == 2; } catch { return false; }
        }

        // find the firmware's boot entry for this USB stick (if the firmware lists it)
        public static string FindUsbBootEntry(UsbDisk d)
        {
            int code;
            string o = RunOut("bcdedit.exe", "/enum firmware", out code);
            if (code != 0) return null;
            var words = Regex.Split(d.Name, @"\W+").Where(w => w.Length >= 4 && !Regex.IsMatch(w, "^(USB|Device|Disk|Drive)$",
                RegexOptions.IgnoreCase)).ToList();
            foreach (var block in Regex.Split(o, @"\r?\n\s*\r?\n"))
            {
                var m = Regex.Match(block, @"\{[0-9a-fA-F\-]{36}\}");
                if (!m.Success) continue;
                bool usb = Regex.IsMatch(block, @"\bUSB\b", RegexOptions.IgnoreCase) ||
                           words.Any(w => block.IndexOf(w, StringComparison.OrdinalIgnoreCase) >= 0);
                if (usb && block.IndexOf("Windows Boot Manager", StringComparison.OrdinalIgnoreCase) < 0)
                    return m.Value;
            }
            return null;
        }

        // returns a message describing what will happen, and an action to do it
        public static void Restart(UsbDisk d, IWin32Window owner)
        {
            int code;
            if (IsUefi())
            {
                string entry = FindUsbBootEntry(d);
                if (entry != null)
                {
                    RunOut("bcdedit.exe", "/set {fwbootmgr} bootsequence " + entry, out code);
                    if (code == 0)
                    {
                        RunOut("shutdown.exe", "/r /t 3 /c \"Restarting into Partition Swapper\"", out code);
                        return;
                    }
                }
                MessageBox.Show(owner,
                    "Your PC will now restart into its firmware (UEFI) settings.\n\n" +
                    "Open the Boot menu (or \"Boot Override\") and choose the USB drive:\n   " + d.Name + "\n\n" +
                    "Tip: next time you can also press the boot-menu key (F12, F11, F8, F9 or Esc) while the PC starts.",
                    "Restart", MessageBoxButtons.OK, MessageBoxIcon.Information);
                RunOut("shutdown.exe", "/r /fw /t 3", out code);
                if (code == 0) return;
            }
            MessageBox.Show(owner,
                "Your PC will now restart.\n\nAs it starts, press the boot-menu key - usually F12, F11, F8, F9 or Esc - " +
                "and choose the USB drive:\n   " + d.Name,
                "Restart", MessageBoxButtons.OK, MessageBoxIcon.Information);
            RunOut("shutdown.exe", "/r /t 5", out code);
        }
    }

    // ------------------------------------------------------------------ UI
    class MainForm : Form
    {
        static readonly Color HeaderC = Color.FromArgb(17, 24, 39), Accent = Color.FromArgb(37, 99, 235),
            AccentHi = Color.FromArgb(29, 78, 216), TextC = Color.FromArgb(31, 41, 55),
            Muted = Color.FromArgb(107, 114, 128), Bg = Color.FromArgb(244, 245, 247),
            WarnFg = Color.FromArgb(138, 75, 8), WarnBg = Color.FromArgb(255, 248, 235),
            Ok = Color.FromArgb(21, 128, 61), Bad = Color.FromArgb(185, 28, 28);

        ImageSource img; string imgErr;
        ListView list; Label lblImage, lblStatus, lblDetail; ProgressBar bar;
        Button btnCreate, btnClose; CheckBox chkRestart; LinkLabel lnkRefresh;
        bool busy, askedDonate;
        public const string DonateUrl = "https://appsbyus.store/partition-swapper/#donate";

        public MainForm()
        {
            Text = "Partition Swapper - USB Creator";
            Font = new Font("Segoe UI", 10F);
            AutoScaleMode = AutoScaleMode.Dpi;
            ClientSize = new Size(720, 600);
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Bg;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            var header = new Panel { Dock = DockStyle.Top, Height = 78, BackColor = HeaderC };
            int tx = 24;
            try
            {
                var logo = new PictureBox { Size = new Size(48, 48), Location = new Point(22, 15),
                    SizeMode = PictureBoxSizeMode.Zoom, BackColor = HeaderC,
                    Image = Image.FromStream(typeof(MainForm).Assembly.GetManifestResourceStream("logo96.png")) };
                header.Controls.Add(logo);
                tx = 84;
            }
            catch { }
            header.Controls.Add(new Label { Text = "Partition Swapper", ForeColor = Color.White,
                Font = new Font("Segoe UI Semibold", 16F), AutoSize = true, Location = new Point(tx, 12) });
            header.Controls.Add(new Label { Text = "USB Creator  ·  writes the boot USB and restarts into it",
                ForeColor = Color.FromArgb(156, 163, 175), AutoSize = true, Location = new Point(tx + 2, 46) });
            Controls.Add(header);

            var card = new Panel { Location = new Point(20, 94), Size = new Size(680, 490), BackColor = Color.White };
            card.Paint += (s, e) => e.Graphics.DrawRectangle(new Pen(Color.FromArgb(227, 230, 234)), 0, 0, card.Width - 1, card.Height - 1);
            Controls.Add(card);

            int y = 16;
            card.Controls.Add(Step(1, "Image", 20, y));
            lblImage = new Label { Location = new Point(56, y + 30), Size = new Size(600, 40), ForeColor = TextC };
            card.Controls.Add(lblImage);

            y = 96;
            card.Controls.Add(Step(2, "Choose the USB drive", 20, y));
            lnkRefresh = new LinkLabel { Text = "↻ Refresh", AutoSize = true, Location = new Point(590, y + 4),
                LinkColor = Accent, ActiveLinkColor = AccentHi, LinkBehavior = LinkBehavior.HoverUnderline };
            lnkRefresh.LinkClicked += (s, e) => LoadDisks();
            card.Controls.Add(lnkRefresh);
            list = new ListView { Location = new Point(20, y + 32), Size = new Size(640, 150), View = View.Details,
                FullRowSelect = true, HideSelection = false, MultiSelect = false, BorderStyle = BorderStyle.FixedSingle,
                HeaderStyle = ColumnHeaderStyle.Nonclickable };
            list.Columns.Add("Disk", 60); list.Columns.Add("USB drive", 330);
            list.Columns.Add("Size", 120, HorizontalAlignment.Right); list.Columns.Add("Drive letter", 120);
            list.SelectedIndexChanged += (s, e) => UpdateState();
            card.Controls.Add(list);

            var warn = new Label { Location = new Point(20, y + 192), Size = new Size(640, 34), BackColor = WarnBg,
                ForeColor = WarnFg, Padding = new Padding(10, 8, 10, 0),
                Text = "⚠  Everything on the selected USB drive will be erased. Your PC's own drives are never listed." };
            card.Controls.Add(warn);

            y = 340;
            card.Controls.Add(Step(3, "Create and restart", 20, y));
            chkRestart = new CheckBox { Text = "Restart the PC from the USB when it's ready", Checked = true,
                AutoSize = true, Location = new Point(56, y + 32), ForeColor = TextC };
            card.Controls.Add(chkRestart);
            bar = new ProgressBar { Location = new Point(20, y + 66), Size = new Size(640, 10), Maximum = 1000 };
            card.Controls.Add(bar);
            lblStatus = new Label { Location = new Point(20, y + 82), Size = new Size(420, 22), ForeColor = TextC,
                Font = new Font("Segoe UI Semibold", 10F) };
            lblDetail = new Label { Location = new Point(20, y + 104), Size = new Size(420, 22), ForeColor = Muted };
            card.Controls.Add(lblStatus); card.Controls.Add(lblDetail);

            btnCreate = new Button { Text = "Create USB", Location = new Point(470, y + 92), Size = new Size(120, 38),
                FlatStyle = FlatStyle.Flat, BackColor = Accent, ForeColor = Color.White,
                Font = new Font("Segoe UI Semibold", 10F), Cursor = Cursors.Hand };
            btnCreate.FlatAppearance.BorderSize = 0;
            btnCreate.FlatAppearance.MouseOverBackColor = AccentHi;
            btnCreate.Click += (s, e) => Create();
            btnClose = new Button { Text = "Close", Location = new Point(596, y + 92), Size = new Size(64, 38),
                FlatStyle = FlatStyle.Flat, BackColor = Color.White, ForeColor = TextC };
            btnClose.FlatAppearance.BorderColor = Color.FromArgb(227, 230, 234);
            btnClose.Click += (s, e) => Close();
            card.Controls.Add(btnCreate); card.Controls.Add(btnClose);
            AcceptButton = btnCreate;

            img = ImageSource.Find(out imgErr);
            if (img != null) { lblImage.Text = "✓  " + img.Describe; lblImage.ForeColor = Ok; }
            else
            {
                lblImage.Text = "The Partition Swapper image (about 470 MB) will be downloaded from GitHub and " +
                                "checked automatically when you click Create USB.";
                lblImage.ForeColor = Muted;
            }
            LoadDisks();
            FormClosing += (s, e) =>
            {
                if (busy) { e.Cancel = true; Warn("Please wait until the USB drive is finished."); return; }
                if (e.CloseReason != CloseReason.UserClosing || askedDonate) return;
                askedDonate = true;
                var r = MessageBox.Show(this,
                    "Thanks for using Partition Swapper!\n\nIt's free. If this tool helped you, please consider " +
                    "donating $3 through our website, appsbyus.store.\n\nOpen the donation page now?",
                    "Did Partition Swapper help?", MessageBoxButtons.YesNo, MessageBoxIcon.Information);
                if (r == DialogResult.Yes)
                {
                    try { Process.Start(new ProcessStartInfo(DonateUrl) { UseShellExecute = true }); } catch { }
                }
            };
        }

        Control Step(int n, string title, int x, int y)
        {
            var p = new Panel { Location = new Point(x, y), Size = new Size(400, 28), BackColor = Color.White };
            var dot = new Label { Text = n.ToString(), Size = new Size(26, 26), Location = new Point(0, 0),
                TextAlign = ContentAlignment.MiddleCenter, ForeColor = Color.White, BackColor = Accent,
                Font = new Font("Segoe UI Semibold", 10F) };
            var gp = new System.Drawing.Drawing2D.GraphicsPath(); gp.AddEllipse(0, 0, 26, 26);
            dot.Region = new Region(gp);
            p.Controls.Add(dot);
            p.Controls.Add(new Label { Text = title, AutoSize = true, Location = new Point(36, 2), ForeColor = TextC,
                Font = new Font("Segoe UI Semibold", 12F) });
            return p;
        }

        void LoadDisks()
        {
            if (busy) return;
            list.Items.Clear();
            foreach (var d in UsbDisk.List())
            {
                var it = new ListViewItem(new[] { "#" + d.Number, d.Name, string.Format("{0:N1} GB", d.Size / 1e9),
                    d.Letters == "" ? "—" : d.Letters }) { Tag = d };
                list.Items.Add(it);
            }
            if (list.Items.Count == 1) list.Items[0].Selected = true;
            lblStatus.Text = list.Items.Count == 0 ? "No USB drive found - plug one in and click Refresh." : "";
            lblStatus.ForeColor = TextC;
            lblDetail.Text = "";
            UpdateState();
        }

        UsbDisk Selected() { return list.SelectedItems.Count > 0 ? (UsbDisk)list.SelectedItems[0].Tag : null; }

        void UpdateState()
        {
            btnCreate.Enabled = !busy && Selected() != null;
            btnCreate.BackColor = btnCreate.Enabled ? Accent : Color.FromArgb(199, 210, 254);
            list.Enabled = !busy; chkRestart.Enabled = !busy; lnkRefresh.Enabled = !busy;
        }

        void Warn(string m) { MessageBox.Show(this, m, Text, MessageBoxButtons.OK, MessageBoxIcon.Warning); }

        void Create()
        {
            var d = Selected();
            if (d == null) return;
            if (d.Size < (img != null ? img.Length : 1000000000L)) { Warn("That USB drive is too small (it needs at least 1 GB)."); return; }
            var ok = MessageBox.Show(this,
                string.Format("Erase this USB drive and write Partition Swapper to it?\n\n   Disk #{0}  ·  {1}  ·  {2:N1} GB{3}\n\n" +
                              "EVERYTHING on it will be deleted.\n\nPartition Swapper is provided as-is, with no warranty. Apps By Us LLC " +
                              "accepts no liability for lost or damaged data on any drive. Back up first.", d.Number, d.Name, d.Size / 1e9,
                              d.Letters == "" ? "" : "  ·  " + d.Letters),
                "Erase USB drive?", MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2);
            if (ok != DialogResult.Yes) return;

            busy = true; UpdateState();
            bool restart = chkRestart.Checked;
            var t = new Thread(() =>
            {
                string err = null;
                Writer.Report rep = (what, pct, detail) => BeginInvoke((Action)(() =>
                {
                    lblStatus.Text = what; lblDetail.Text = detail;
                    bar.Value = Math.Max(0, Math.Min(1000, (int)(pct * 10)));
                }));
                try
                {
                    if (img == null)
                    {
                        var got = Program.Demo ? null : Downloader.Get(rep);
                        if (got != null)
                        {
                            img = got;
                            BeginInvoke((Action)(() => { lblImage.Text = "✓  " + img.Describe; lblImage.ForeColor = Ok; }));
                        }
                    }
                    if (img != null || Program.Demo) Writer.Write(d, img, rep);
                }
                catch (Exception ex) { err = ex.Message; }
                BeginInvoke((Action)(() => Finished(d, err, restart)));
            }) { IsBackground = true };
            t.Start();
        }

        void Finished(UsbDisk d, string err, bool restart)
        {
            busy = false; UpdateState();
            if (err != null)
            {
                lblStatus.Text = "Something went wrong"; lblStatus.ForeColor = Bad; lblDetail.Text = err;
                MessageBox.Show(this, err + "\n\nYou can try again, or use another USB drive.", "USB not created",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            bar.Value = 1000;
            lblStatus.Text = "✓  The USB drive is ready"; lblStatus.ForeColor = Ok;
            lblDetail.Text = "Written and verified.";
            if (!restart)
            {
                MessageBox.Show(this, "The USB drive is ready.\n\nTo use it, restart the PC and choose the USB drive " +
                    "in the boot menu (F12, F11, F8, F9 or Esc while it starts).\n\nIf Windows asks to format a drive, " +
                    "click Cancel - that's the USB's progress partition.", Text, MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }
            var go = MessageBox.Show(this,
                "The USB drive is ready.\n\nRestart now and start Partition Swapper?\n\n" +
                "• Save your work and close other programs first.\n" +
                "• Leave the USB drive plugged in.\n" +
                "• If your PC uses BitLocker, keep your recovery key handy - some PCs ask for it after booting from USB.\n\n" +
                "(Restarting also fully shuts Windows down, which the converter needs for NTFS drives.)",
                "Restart now?", MessageBoxButtons.YesNo, MessageBoxIcon.Question);
            if (go == DialogResult.Yes)
            {
                if (Program.Demo) { MessageBox.Show(this, "(demo) would restart now"); return; }
                Restarter.Restart(d, this);
            }
        }
    }
}
