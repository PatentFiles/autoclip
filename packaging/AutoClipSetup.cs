using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Threading;
using System.Collections.Generic;
class AutoClipSetup {
    const string Version = "__PAYLOAD_VERSION__";
    static string Root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "AutoClip");
    static string AppDir = Path.Combine(Root, "app-" + Version);
    static string Venv = Path.Combine(Root,"venv");
    static string Python = Path.Combine(Venv,"Scripts","python.exe");
    static string Marker = Path.Combine(Root,"installed-version.txt");
    static string Quote(string s) { return "\"" + s.Replace("\"","\\\"") + "\""; }
    static int Run(string exe,string args,string dir) {
        Console.WriteLine("> " + Path.GetFileName(exe) + " " + args);
        using(var p=Process.Start(new ProcessStartInfo(exe,args){UseShellExecute=false,WorkingDirectory=dir})) {p.WaitForExit();return p.ExitCode;}
    }
    static void Must(string exe,string args,string dir) {
        if(Run(exe,args,dir)!=0) throw new Exception(Path.GetFileName(exe)+" failed. Check the error above and run setup again.");
    }
    static void RefreshPath() {
        var pieces=new List<string>();
        pieces.Add(Environment.GetEnvironmentVariable("PATH",EnvironmentVariableTarget.Machine)??"");
        pieces.Add(Environment.GetEnvironmentVariable("PATH",EnvironmentVariableTarget.User)??"");
        pieces.Add(Environment.GetEnvironmentVariable("PATH")??"");
        pieces.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Programs","Ollama"));
        pieces.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Microsoft","WinGet","Links"));
        var py=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Programs","Python","Python311");
        pieces.Add(py);
        var ffRoot=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Microsoft","WinGet","Packages");
        if(Directory.Exists(ffRoot)) foreach(var p in Directory.GetDirectories(ffRoot,"Gyan.FFmpeg_*")) foreach(var f in Directory.GetFiles(p,"ffmpeg.exe",SearchOption.AllDirectories)) pieces.Add(Path.GetDirectoryName(f));
        var nv=Path.Combine(Venv,"Lib","site-packages","nvidia");
        if(Directory.Exists(nv)) foreach(var p in Directory.GetDirectories(nv)) if(Directory.Exists(Path.Combine(p,"bin"))) pieces.Add(Path.Combine(p,"bin"));
        Environment.SetEnvironmentVariable("PATH",String.Join(";",pieces));
    }
    static string Find(string name) {
        foreach(var dir in (Environment.GetEnvironmentVariable("PATH")??"").Split(';')) {
            try { var p=Path.Combine(dir.Trim().Trim('"'),name); if(File.Exists(p)) return p; } catch {}
        }
        return null;
    }
    static void Install(string package) {
        var winget=Find("winget.exe");
        if(winget==null) throw new Exception("Windows App Installer (winget) is required. Install it from Microsoft Store and retry.");
        Must(winget,"install --id "+package+" --exact",Root);RefreshPath();
    }
    static string Python311() {
        var py=Find("py.exe");
        if(py!=null && Run(py,"-3.11 --version",Root)==0) return py;
        var path=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Programs","Python","Python311","python.exe");
        return File.Exists(path)?path:null;
    }
    static bool IsOnline(string url) {
        try { using(var client=new WebClient()) return client.DownloadString(url).Length>0; } catch {return false;}
    }
    static bool CompatibleServer() {
        try {
            var request = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:8000/api/health");
            request.Timeout = 2000;
            request.Proxy = null;
            using (var response = request.GetResponse())
            using (var reader = new StreamReader(response.GetResponseStream()))
                return System.Text.RegularExpressions.Regex.IsMatch(reader.ReadToEnd(), @"""edition""\s*:\s*""creator-studio-v8""");
        } catch { return false; }
    }
    static string LocalModel() {
        var start = new ProcessStartInfo(Python, "-m autoclip.desktop_setup local-model");
        start.UseShellExecute = false;
        start.RedirectStandardOutput = true;
        start.WorkingDirectory = AppDir;
        using (var process = Process.Start(start)) {
            string model = process.StandardOutput.ReadToEnd().Trim();
            process.WaitForExit();
            if (process.ExitCode != 0) throw new Exception("Could not read AutoClip provider settings.");
            return model;
        }
    }
    static void StartLocalProvider(string model) {
        if (String.IsNullOrEmpty(model)) return;
        if (!System.Text.RegularExpressions.Regex.IsMatch(model, @"^[a-zA-Z0-9][a-zA-Z0-9_.:/-]*$")) {
            Console.WriteLine("Choose an installed Ollama model in Settings.");
            return;
        }
        try {
            var ollama=Find("ollama.exe");
            if(ollama==null){Install("Ollama.Ollama");ollama=Find("ollama.exe");}
            if(ollama==null)throw new Exception("Install Ollama to use local highlight selection.");
            if(!IsOnline("http://127.0.0.1:11434/api/tags")) {
                Process.Start(new ProcessStartInfo(ollama,"serve"){UseShellExecute=false,CreateNoWindow=true});
                for(int i=0;i<30&&!IsOnline("http://127.0.0.1:11434/api/tags");i++)Thread.Sleep(1000);
            }
            if(!IsOnline("http://127.0.0.1:11434/api/tags"))throw new Exception("Ollama did not start.");
            // An installed model can launch offline, including a custom model on upgrade.
            var show = new ProcessStartInfo(ollama, "show " + Quote(model));
            show.UseShellExecute = false; show.CreateNoWindow = true; show.RedirectStandardOutput = true;
            using(var process=Process.Start(show)) {
                process.StandardOutput.ReadToEnd(); process.WaitForExit();
                if(process.ExitCode!=0) Must(ollama, "pull " + Quote(model), Root);
            }
        } catch(Exception error) {
            Console.WriteLine("Ollama setup: " + error.Message + " AutoClip will open so you can adjust Settings.");
        }
    }
    static bool PortInUse() {
        var listener = new TcpListener(IPAddress.Loopback, 8000);
        try { listener.Start(); return false; } catch (SocketException) { return true; }
        finally { listener.Stop(); }
    }
    static void Extract(string target) {
        Directory.CreateDirectory(target);
        using(var stream=Assembly.GetExecutingAssembly().GetManifestResourceStream("AutoClip.Payload"))
        using(var zip=new ZipArchive(stream,ZipArchiveMode.Read)) {
            string safe=Path.GetFullPath(target)+Path.DirectorySeparatorChar;
            foreach(var entry in zip.Entries) {
                var dest=Path.GetFullPath(Path.Combine(target,entry.FullName.Replace('/',Path.DirectorySeparatorChar)));
                if(!dest.StartsWith(safe,StringComparison.OrdinalIgnoreCase)) throw new Exception("Invalid payload path");
                if(String.IsNullOrEmpty(entry.Name)) {Directory.CreateDirectory(dest);continue;}
                Directory.CreateDirectory(Path.GetDirectoryName(dest));
                entry.ExtractToFile(dest,true);
            }
        }
    }
    static int Main(string[] args) {
        try {
            if(args.Length==1 && args[0]=="--verify") {
                var temp=Path.Combine(Path.GetTempPath(),"autoclip-verify-"+Guid.NewGuid().ToString("N"));
                try {Extract(temp);if(!File.Exists(Path.Combine(temp,"backend","autoclip","static","index.html"))||!File.Exists(Path.Combine(temp,"backend","autoclip","api","google.py"))||!File.Exists(Path.Combine(temp,"backend","autoclip","api","studio.py"))||!File.Exists(Path.Combine(temp,"pyproject.toml"))) throw new Exception("Incomplete payload");Console.WriteLine("Embedded application verified.");return 0;}
                finally {if(Directory.Exists(temp))Directory.Delete(temp,true);}
            }
            Directory.CreateDirectory(Root);RefreshPath();
            bool fresh=!File.Exists(Marker)||File.ReadAllText(Marker)!=Version||!File.Exists(Python);
            if (PortInUse()) {
                if (!fresh && CompatibleServer()) {Process.Start("http://127.0.0.1:8000/online"); return 0;}
                throw new Exception("Port 8000 is in use. Close the earlier AutoClip server or the app using this port, then open AutoClip again.");
            }
            if(fresh) {
                Console.WriteLine("Installing AutoClip editing and transcription tools.");
                Extract(AppDir);
                var py=Python311();if(py==null){Install("Python.Python.3.11");py=Python311();}
                if(py==null)throw new Exception("Python 3.11 not found after installation. Reopen setup.");
                if(Find("ffmpeg.exe")==null||Find("ffprobe.exe")==null)Install("Gyan.FFmpeg");
                if(Find("deno.exe")==null) {
                    try {Install("DenoLand.Deno");}
                    catch(Exception error) {Console.WriteLine("YouTube runtime setup: " + error.Message +
                        " For full YouTube support, install Deno or Node 22 or later.");}
                }
                if(!File.Exists(Python))Must(py,(Path.GetFileName(py).Equals("py.exe",StringComparison.OrdinalIgnoreCase)?"-3.11 ":"")+"-m venv "+Quote(Venv),Root);
                bool nvidia=Find("nvidia-smi.exe")!=null;
                Must(Python,"-m pip install --upgrade pip",AppDir);
                Must(Python,"-m pip install "+(nvidia?"\".[gpu]\"":"."),AppDir);
                RefreshPath();
            }
            Must(Python,"-m autoclip.desktop_setup choose",AppDir);
            StartLocalProvider(LocalModel());
            if(fresh) {
                File.WriteAllText(Marker,Version);
                var self=Assembly.GetExecutingAssembly().Location;
                var launch=Path.Combine(Root,"AutoClip.exe");
                if(!String.Equals(Path.GetFullPath(self),Path.GetFullPath(launch),StringComparison.OrdinalIgnoreCase))File.Copy(self,launch,true);
                var desktop=Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                if(Directory.Exists(desktop))File.WriteAllText(Path.Combine(desktop,"AutoClip.cmd"),"@echo off\r\nstart \"\" \""+launch+"\"\r\n");
            }
            var cli=Path.Combine(Venv,"Scripts","autoclip.exe");
            Console.WriteLine("Starting AutoClip. Keep this window open while editing videos.");
            Environment.SetEnvironmentVariable("AUTOCLIP_OPEN_WORKSPACE", "1");
            Must(cli,"serve --host 127.0.0.1 --port 8000",AppDir);
            return 0;
        } catch(Exception e) { Console.Error.WriteLine(e.Message);Console.WriteLine("Press Enter to close.");Console.ReadLine();return 1; }
    }
}