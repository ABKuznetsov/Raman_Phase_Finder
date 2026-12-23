// Windowed entry point for the same bootstrap used by run_finder.bat.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("Raman Phase Finder")]
[assembly: AssemblyProduct("Raman Phase Finder")]
[assembly: AssemblyCompany("Artem B. Kuznetsov")]

internal static class Launcher
{
    private static string Setting(string name, string fallback)
    {
        string value = Environment.GetEnvironmentVariable(name);
        return String.IsNullOrEmpty(value) ? fallback : value;
    }

    private static void EnsureUserProfile()
    {
        string local = Setting("LOCALAPPDATA", Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData));
        string sci = Setting("IR_RAMAN_SCI_ROOT", Path.Combine(local, "Sci"));
        string profile = Path.Combine(sci, "apps", "Raman Phase Finder");
        string data = Setting("IR_RAMAN_DATA_DIR", Path.Combine(profile, "data"));
        Directory.CreateDirectory(Path.Combine(data, "settings", "qt"));
        Directory.CreateDirectory(Setting("IR_RAMAN_PHASE_FINDER_CACHE_DIR", Path.Combine(data, "cache")));
        Directory.CreateDirectory(Setting("IR_RAMAN_LOG_DIR", Path.Combine(profile, "logs")));
    }

    [STAThread]
    private static int Main(string[] args)
    {
        bool smoke = args.Length == 1 && args[0] == "--smoke-test";
        try
        {
            EnsureUserProfile();
            string root = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "Raman");
            string script = Path.Combine(root, "toolkit", "native_python.ps1");
            string powershell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
            string options = "";
            if (smoke)
                options = " --frontend tkinter --smoke-test";
            else if (args.Length == 1 && args[0] == "--configure")
                options = " --configure --setup-only";
            else
                foreach (string file in args)
                {
                    string path = Path.GetFullPath(file);
                    if (!File.Exists(path))
                        throw new FileNotFoundException(path);
                    options += " \"" + path + "\"";
                }

            var start = new ProcessStartInfo(powershell) {
                WorkingDirectory = root,
                Arguments = "-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File \"" + script + "\"" + options,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardError = true
            };
            using (Process child = Process.Start(start))
            {
                string error = child.StandardError.ReadToEnd();
                child.WaitForExit();
                if (child.ExitCode != 0)
                    throw new InvalidOperationException(String.IsNullOrWhiteSpace(error)
                        ? "Raman Phase Finder (" + child.ExitCode + ")" : error.Trim());
                return 0;
            }
        }
        catch (Exception ex)
        {
            if (smoke)
                Console.Error.WriteLine(ex.Message);
            else
                MessageBox.Show(ex.Message, "Raman Phase Finder", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
