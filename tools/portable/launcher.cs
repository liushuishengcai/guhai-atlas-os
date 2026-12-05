// 股海星图开源版免安装包的启动器「股海星图.exe」：用包里的 python\pythonw.exe 运行 `atlas_os desktop`，自己马上退出。
// 由 tools/build_portable.py 用 Windows 自带的 .NET Framework csc.exe 编译（不用另装编译器）。
// 参数原样转给 desktop（开机自启用 --background）；--uninstall 改为运行卸载。
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("股海星图开源版")]
[assembly: System.Reflection.AssemblyProduct("Guhai Atlas OS")]

static class Launcher
{
    static string Quote(string a)
    {
        if (a.Length > 0 && a.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) return a;
        return "\"" + a.Replace("\"", "\\\"") + "\"";
    }

    [STAThread]
    static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string py = Path.Combine(root, "python", "pythonw.exe");
        if (!File.Exists(py))
        {
            MessageBox.Show("找不到 python\\pythonw.exe。请把下载的压缩包完整解压后再运行（不要直接在压缩包里双击）。",
                            "股海星图开源版", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        var cmd = new StringBuilder("-m atlas_os ");
        bool uninstall = args.Length > 0 && args[0] == "--uninstall";
        cmd.Append(uninstall ? "uninstall" : "desktop");
        for (int i = uninstall ? 1 : 0; i < args.Length; i++) cmd.Append(' ').Append(Quote(args[i]));
        var psi = new ProcessStartInfo(py, cmd.ToString());
        psi.WorkingDirectory = root;
        psi.UseShellExecute = false;
        psi.EnvironmentVariables["PYTHONUTF8"] = "1";
        psi.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
        try
        {
            Process.Start(psi);
        }
        catch (Exception e)
        {
            MessageBox.Show("启动失败：" + e.Message, "股海星图开源版", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        return 0;
    }
}
