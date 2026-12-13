// Run outside the PyInstaller process. Only the sibling TraceDesk.exe can be replaced.
using System;
using System.IO;
using System.Diagnostics;
using System.Security.Cryptography;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

class Updater {
    static bool Matches(string file, string expected) {
        using (var stream = File.OpenRead(file))
        using (var hash = SHA256.Create()) {
            return BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "").ToLowerInvariant() == expected;
        }
    }

    static int Main(string[] args) {
        int pid;
        if (args.Length != 3 || !Int32.TryParse(args[0], out pid)
            || !Regex.IsMatch(args[1], @"\A\.TraceDesk-[a-z0-9_]+\.part\z")
            || !Regex.IsMatch(args[2], @"\A[0-9a-f]{64}\z")) return 2;

        string root = AppDomain.CurrentDomain.BaseDirectory;
        string target = Path.Combine(root, "TraceDesk.exe");
        string staged = Path.Combine(root, args[1]);
        bool installed = false;
        try {
            try {
                using (var app = Process.GetProcessById(pid)) {
                    if (!app.WaitForExit(30000)) throw new TimeoutException();
                }
            } catch (ArgumentException) { /* Already closed. */ }

            // The one-file bootloader may still be cleaning up after its child.
            for (int i = 0; ; i++) {
                if ((File.GetAttributes(staged) & FileAttributes.ReparsePoint) != 0 ||
                    (File.GetAttributes(target) & FileAttributes.ReparsePoint) != 0 ||
                    !Matches(staged, args[2])) throw new InvalidDataException();
                try {
                    File.Replace(staged, target, null);
                    installed = true;
                    break;
                } catch (IOException) {
                    if (i >= 30) throw;
                } catch (UnauthorizedAccessException) {
                    if (i >= 30) throw;
                }
                Thread.Sleep(350);
            }
            Process.Start(new ProcessStartInfo(target) { UseShellExecute = false, WorkingDirectory = root });
            return 0;
        } catch (Exception) {
            MessageBox.Show(installed ? "已完成更新，請手動開啟循跡。" :
                "未完成更新。請確認資料夾可寫入，並關閉仍在使用主程式的舊版連線後重試。",
                "循跡更新", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return 1;
        } finally {
            try { File.Delete(staged); } catch (Exception) { }
        }
    }
}
