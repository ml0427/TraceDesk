// Keep the stdio connection alive without pinning the desktop image between requests.
// TraceDesk's JSON-RPC handler is stateless. Its replies are UTF-8, one per line.
using System;
using System.IO;
using System.Diagnostics;
using System.Text;

class Mcp {
    static int Main(string[] args) {
        if (args.Length != 1 || args[0] != "--mcp") return 2;
        var exe = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "TraceDesk.exe");
        var utf8 = new UTF8Encoding(false);
        using (var input = new StreamReader(Console.OpenStandardInput(), utf8))
        using (var output = Console.OpenStandardOutput()) {
            string line;
            while ((line = input.ReadLine()) != null) {
                var info = new ProcessStartInfo(exe, "--mcp") {
                    UseShellExecute = false, CreateNoWindow = true,
                    RedirectStandardInput = true, RedirectStandardOutput = true,
                    WorkingDirectory = Path.GetTempPath()
                };
                using (var child = Process.Start(info)) {
                    var bytes = utf8.GetBytes(line + "\n");
                    using (var writer = child.StandardInput.BaseStream)
                        writer.Write(bytes, 0, bytes.Length);
                    child.StandardOutput.BaseStream.CopyTo(output);
                    output.Flush();
                    child.WaitForExit();
                    if (child.ExitCode != 0) return 1;
                }
            }
        }
        return 0;
    }
}
