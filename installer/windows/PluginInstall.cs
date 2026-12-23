// Publish one reviewed archive. Never import, extract or run plugin code with elevated rights.
using System;
using System.Diagnostics;
using System.IO;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text.RegularExpressions;
using System.ComponentModel;
using System.Reflection;

[assembly: AssemblyTitle("Raman Phase Finder Plugin Installation")]
[assembly: AssemblyCompany("Artem B. Kuznetsov")]

internal static class PluginInstall
{
    private static string Digest(Stream file)
    {
        using (var sha = SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "").ToLowerInvariant();
    }

    private static int Main(string[] args)
    {
        if (args.Length != 5) return 2;
        string kind = args[0], id = args[1], version = args[2], hash = args[3], source = args[4];
        if ((kind != "packages" && kind != "workers") ||
            !Regex.IsMatch(id, @"\A[a-z0-9][a-z0-9-]{0,62}\z") ||
            Regex.IsMatch(id, @"\A(con|prn|aux|nul|com[0-9]|lpt[0-9])\z") ||
            !Regex.IsMatch(version, @"\A[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(-[a-zA-Z0-9-]{1,30})?\z") ||
            !Regex.IsMatch(hash, @"\A[0-9a-f]{64}\z") ||
            source.Contains("\"") || !File.Exists(source)) return 2;
        try
        {
            if (!new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator))
            {
                var start = new ProcessStartInfo(Assembly.GetExecutingAssembly().Location) {
                    UseShellExecute = true, Verb = "runas",
                    Arguments = String.Join(" ", kind, id, version, hash) + " \"" + Path.GetFullPath(source) + "\""
                };
                using (var child = Process.Start(start))
                {
                    child.WaitForExit();
                    return child.ExitCode;
                }
            }
            string root = AppDomain.CurrentDomain.BaseDirectory;
            foreach (var segment in new[] { "plugins", kind, id, version })
            {
                root = Path.Combine(root, segment);
                var directory = Directory.CreateDirectory(root);
                if ((directory.Attributes & FileAttributes.ReparsePoint) != 0) return 3;
            }
            string target = Path.Combine(root, "package.zip");
            string temp = Path.Combine(root, Guid.NewGuid().ToString("N") + ".tmp");
            using (var input = new FileStream(source, FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                if (Digest(input) != hash) return 4;
                input.Position = 0;
                try
                {
                    using (var output = new FileStream(temp, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.None))
                    {
                        input.CopyTo(output);
                        output.Position = 0;
                        if (Digest(output) != hash) return 4;
                    }
                    File.Move(temp, target); // Existing releases are immutable.
                }
                finally { if (File.Exists(temp)) File.Delete(temp); }
            }
            return 0;
        }
        catch (Win32Exception e) { return e.NativeErrorCode; }
        catch (UnauthorizedAccessException) { return 5; }
        catch (IOException) { return 6; }
    }
}
