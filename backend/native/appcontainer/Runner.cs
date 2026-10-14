// 固定 Python 测试启动器：LPAC、无网络能力、只读输入、单进程 Job、有限输出。
// 子进程先以挂起状态创建，核对令牌并加入 Job 后才恢复；任何失败都终止，不降级。
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading;
using Microsoft.Win32.SafeHandles;

internal sealed class Runner {
    private readonly List<IntPtr> handles = new List<IntPtr>();
    private readonly List<IntPtr> buffers = new List<IntPtr>();
    private readonly List<IntPtr> localBuffers = new List<IntPtr>();
    private readonly List<Tuple<string, FileSystemAccessRule>> grants = new List<Tuple<string, FileSystemAccessRule>>();
    private IntPtr sid, attributes, job, process;
    private IntPtr childSecurity;
    private readonly RuntimeFiles pinnedFiles = new RuntimeFiles();
    private string profile, profilePath; private bool created, executed, cleaned, profileDeleted, appContainer, lpac;
    private volatile bool cancelled, outputLimit; private long outputBytes; private string status = "setup_failed";
    private int error; private uint exitCode; private int pid; private string stage = "arguments";
    private string recoveryControl;
    private static void DurableText(string path, string text) {
        byte[] bytes = Encoding.UTF8.GetBytes(text);
        using (var stream = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.Read)) {
            stream.Write(bytes, 0, bytes.Length); stream.Flush(true);
        }
    }

    private static void Check(bool ok) { if (!ok) throw new Win32Exception(Marshal.GetLastWin32Error()); }
    private IntPtr Keep(IntPtr h) {
        if (h == IntPtr.Zero || h == new IntPtr(-1)) throw new Win32Exception(Marshal.GetLastWin32Error());
        handles.Add(h); return h;
    }
    private void Close(IntPtr h) { if (h != IntPtr.Zero && handles.Remove(h)) Win32.CloseHandle(h); }
    private IntPtr Buffer(object value) {
        IntPtr p = Marshal.AllocHGlobal(Marshal.SizeOf(value)); buffers.Add(p); Marshal.StructureToPtr(value, p, false); return p;
    }
    private void Attribute(ulong key, object value) {
        Check(Win32.UpdateProcThreadAttribute(attributes, 0, new UIntPtr(key), Buffer(value),
            new UIntPtr((uint)Marshal.SizeOf(value)), IntPtr.Zero, IntPtr.Zero));
    }
    private void Grant(string path, SecurityIdentifier identity) {
        var rule = new FileSystemAccessRule(identity, FileSystemRights.ReadAndExecute,
            InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow);
        var acl = Directory.GetAccessControl(path); acl.AddAccessRule(rule); Directory.SetAccessControl(path, acl);
        grants.Add(Tuple.Create(path, rule));
    }
    private void DenyWrite(string path, SecurityIdentifier identity) {
        var rule = new FileSystemAccessRule(identity,
            FileSystemRights.Write | FileSystemRights.Delete | FileSystemRights.DeleteSubdirectoriesAndFiles |
            FileSystemRights.ChangePermissions | FileSystemRights.TakeOwnership,
            InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Deny);
        var acl = Directory.GetAccessControl(path); acl.AddAccessRule(rule); Directory.SetAccessControl(path, acl);
#if DEBUG_ACL
        Console.Error.WriteLine("ACL=" + acl.GetSecurityDescriptorSddlForm(AccessControlSections.Access));
        Console.Error.WriteLine("SID=" + identity.Value);
#endif
        grants.Add(Tuple.Create(path, rule));
    }
    private void RestrictProfile(SecurityIdentifier identity) {
        IntPtr raw; int hr = Win32.GetAppContainerFolderPath(identity.Value, out raw);
        if (hr < 0) Marshal.ThrowExceptionForHR(hr);
        string path; try { path = Marshal.PtrToStringUni(raw); } finally { Marshal.FreeCoTaskMem(raw); }
        profilePath = path;
        // 本版测试不提供磁盘输出。阻止本任务 AppContainer 对自己的临时配置目录写入。
        var acl = Directory.GetAccessControl(path);
        acl.AddAccessRule(new FileSystemAccessRule(identity,
            FileSystemRights.Write | FileSystemRights.Delete | FileSystemRights.DeleteSubdirectoriesAndFiles |
            FileSystemRights.ChangePermissions | FileSystemRights.TakeOwnership,
            InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Deny));
        Directory.SetAccessControl(path, acl);
    }
    private Thread Drain(IntPtr pipe, string destination, int maximum) {
        // 输出文件只由本启动器写，LPAC 只继承管道写端，不能修改证据文件。
        var stream = new FileStream(new SafeFileHandle(pipe, true), FileAccess.Read, 4096, false);
        handles.Remove(pipe);
        var thread = new Thread(delegate() {
            try {
                using (stream) using (var output = new FileStream(destination, FileMode.CreateNew, FileAccess.Write)) {
                    var bytes = new byte[4096]; int count;
                    while ((count = stream.Read(bytes, 0, bytes.Length)) > 0) {
                        long end = Interlocked.Add(ref outputBytes, count);
                        int accepted = (int)Math.Max(0, Math.Min(count, maximum - (end - count)));
                        if (accepted > 0) output.Write(bytes, 0, accepted);
                        if (end > maximum) { outputLimit = true; return; }
                    }
                }
            } catch { outputLimit = true; }
        });
        thread.IsBackground = true; thread.Start(); return thread;
    }
    private static string FullDirectory(string input) {
        string path = Path.GetFullPath(input).TrimEnd(Path.DirectorySeparatorChar);
        if (!Directory.Exists(path) || path.StartsWith(@"\\") || path.Length < 4) throw new ArgumentException();
        for (var dir = new DirectoryInfo(path); dir != null; dir = dir.Parent)
            if ((dir.Attributes & FileAttributes.ReparsePoint) != 0) throw new ArgumentException();
        return path;
    }
    private static string Quote(string path) {
        if (path.IndexOf('"') >= 0 || path.IndexOf('\0') >= 0) throw new ArgumentException();
        return "\"" + path + "\"";
    }
    private void Run(string[] args) {
        if (args.Length != 6) throw new ArgumentException();
        string runtime = FullDirectory(args[0]), run = FullDirectory(args[1]);
        string work = FullDirectory(Path.Combine(run, "work"));
        string control = FullDirectory(Path.Combine(run, "control"));
        if (Directory.GetFileSystemEntries(control).Length != 0) throw new ArgumentException();
        recoveryControl = control;
        using (var canary = new FileStream(Path.Combine(control, "isolation_canary.txt"), FileMode.CreateNew, FileAccess.Write)) {
            canary.WriteByte(42);
        }
        if (runtime.StartsWith(run + "\\", StringComparison.OrdinalIgnoreCase) ||
            run.StartsWith(runtime + "\\", StringComparison.OrdinalIgnoreCase) || runtime == run) throw new ArgumentException();
        int seconds = int.Parse(args[2]), memory = int.Parse(args[3]), maximum = int.Parse(args[4]);
        if (seconds < 1 || seconds > 120 || memory < 128 || memory > 512 || maximum < 1024 || maximum > 1048576)
            throw new ArgumentException();
        stage = "runtime_integrity";
        if (args[5].Length != 64 || pinnedFiles.Pin(runtime, true) != args[5]) throw new InvalidOperationException();
        stage = "work_integrity"; pinnedFiles.Pin(work, false);
        stage = "profile"; profile = "XingShu.Run." + Guid.NewGuid().ToString("N");
        // Durable identity precedes profile creation and every project process.
        DurableText(Path.Combine(control, "native-identity.json"), "{\"schema_version\":1,\"profile\":\"" + profile +
            "\",\"helper_pid\":" + Process.GetCurrentProcess().Id + ",\"helper_creation_ticks\":" +
            Process.GetCurrentProcess().StartTime.ToUniversalTime().Ticks + "}");
        int hr = Win32.CreateAppContainerProfile(profile, profile, "XingShu bounded Python tests", IntPtr.Zero, 0, out sid);
        if (hr < 0) Marshal.ThrowExceptionForHR(hr);
        created = true;
        var identity = new SecurityIdentifier(sid);
        stage = "acl"; RestrictProfile(identity); Grant(runtime, identity); Grant(work, identity); DenyWrite(work, identity);
        var sa = new Win32.SecurityAttributes { Length = Marshal.SizeOf(typeof(Win32.SecurityAttributes)), Inherit = 1 };
        stage = "pipes"; IntPtr outRead, outWrite, errRead, errWrite;
        Check(Win32.CreatePipe(out outRead, out outWrite, ref sa, 4096)); Keep(outRead); Keep(outWrite);
        Check(Win32.CreatePipe(out errRead, out errWrite, ref sa, 4096)); Keep(errRead); Keep(errWrite);
        Check(Win32.SetHandleInformation(outRead, 1, 0)); Check(Win32.SetHandleInformation(errRead, 1, 0));
        IntPtr input = Keep(Win32.CreateFile("NUL", 0x80000000, 3, ref sa, 3, 0, IntPtr.Zero));
        stage = "attributes"; UIntPtr size = UIntPtr.Zero; Win32.InitializeProcThreadAttributeList(IntPtr.Zero, 6, 0, ref size);
        attributes = Marshal.AllocHGlobal((int)size.ToUInt64());
        Check(Win32.InitializeProcThreadAttributeList(attributes, 6, 0, ref size));
        IntPtr groups, capabilities; uint groupCount, capabilityCount;
        Check(Win32.DeriveCapabilitySidsFromName("registryRead", out groups, out groupCount, out capabilities, out capabilityCount));
        localBuffers.Add(groups); localBuffers.Add(capabilities);
        for (int i = 0; i < groupCount; i++) localBuffers.Add(Marshal.ReadIntPtr(groups, i * IntPtr.Size));
        for (int i = 0; i < capabilityCount; i++) localBuffers.Add(Marshal.ReadIntPtr(capabilities, i * IntPtr.Size));
        if (capabilityCount != 1) throw new InvalidOperationException();
        Attribute(0x20009, new Win32.SecurityCapabilities { Sid = sid, Count = 1,
            Capabilities = Buffer(new Win32.SidAndAttributes { Sid = Marshal.ReadIntPtr(capabilities), Attributes = 4 }) });
        Attribute(0x2000f, (uint)1); // LPAC：不接受 ALL APPLICATION PACKAGES 的宽泛访问权。
        Attribute(0x2000e, (uint)1); // 禁止创建子进程，不仅依赖 Job 的默认继承。
        Attribute(0x20007, (ulong)0x10000000); // 禁止 win32k 系统调用；本版只支持无界面测试。
        IntPtr inherited = Marshal.AllocHGlobal(IntPtr.Size * 3); buffers.Add(inherited);
        Marshal.Copy(new IntPtr[] { input, outWrite, errWrite }, 0, inherited, 3);
        Check(Win32.UpdateProcThreadAttribute(attributes, 0, new UIntPtr(0x20002), inherited,
            new UIntPtr((uint)(IntPtr.Size * 3)), IntPtr.Zero, IntPtr.Zero));
        stage = "job"; job = Keep(Win32.CreateJobObject(IntPtr.Zero, null));
        var limits = new Win32.ExtendedLimit();
        limits.Basic.Flags = 0x2000 | 0x8 | 0x100 | 0x200; // kill-on-close、单进程、内存硬限制。
        limits.Basic.ActiveProcesses = 1;
        limits.ProcessMemory = limits.JobMemory = new UIntPtr((uint)memory * 1024 * 1024);
        Check(Win32.SetInformationJobObject(job, 9, ref limits, Marshal.SizeOf(limits)));
        Attribute(0x2000d, job); // 创建时原子加入 Job，避免启动器崩溃留下未入 Job 的挂起进程。
        var startup = new Win32.StartupInfoEx(); startup.Info.Size = Marshal.SizeOf(startup);
        startup.Info.Flags = 0x100; startup.Info.Input = input; startup.Info.Output = outWrite; startup.Info.Error = errWrite;
        startup.Attributes = attributes;
        // 固定命令：不接受 Shell、项目启动脚本或来自模型的参数；不继承宿主环境。
        string python = Path.Combine(runtime, "python.exe");
        string command = Quote(python) + " -I -S -B -u -X utf8 " + Quote(Path.Combine(runtime, "runner_bootstrap.py"));
        string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
        // 不把可写的 AppContainer 私有配置目录暴露给 Python；本版测试仅需只读 HOME。
        string environment = "APPDATA=" + work + "\0LOCALAPPDATA=" + work +
            "\0SystemDrive=" + Path.GetPathRoot(windows).TrimEnd('\\') + "\0SystemRoot=" + windows +
            "\0TEMP=" + work + "\0TMP=" + work + "\0USERPROFILE=" + work + "\0WINDIR=" + windows + "\0\0";
        IntPtr env = Marshal.StringToHGlobalUni(environment); buffers.Add(env);
        Win32.ProcessInfo pi;
        uint descriptorSize;
        string currentUser = WindowsIdentity.GetCurrent().User.Value;
        Check(Win32.ConvertStringSecurityDescriptorToSecurityDescriptor("D:(A;;GA;;;" + currentUser + ")(A;;GA;;;" +
            identity.Value + ")S:(ML;;NW;;;LW)", 1, out childSecurity, out descriptorSize));
        IntPtr childAttributes = Buffer(new Win32.SecurityAttributes {
            Length = Marshal.SizeOf(typeof(Win32.SecurityAttributes)), Descriptor = childSecurity, Inherit = 0 });
        stage = "create_process"; Check(Win32.CreateProcess(python, new StringBuilder(command), childAttributes, childAttributes, true,
            0x80000 | 0x400 | 0x4 | 0x8, env, work, ref startup, out pi));
        process = Keep(pi.Process); Keep(pi.Thread); pid = pi.ProcessId;
        stage = "verify_token"; IntPtr token; Check(Win32.OpenProcessToken(process, 8, out token)); Keep(token);
        int value, returned;
        Check(Win32.GetTokenInformation(token, 29, out value, 4, out returned)); appContainer = value == 1;
        lpac = TokenVerification.IsLpac(token);
        if (!appContainer || !lpac) throw new InvalidOperationException();
        stage = "verify_job"; bool inJob; Check(Win32.IsProcessInJob(process, job, out inJob));
        if (!inJob) throw new InvalidOperationException();
        Close(input); Close(outWrite); Close(errWrite);
        Thread stdout = Drain(outRead, Path.Combine(control, "stdout.txt"), maximum);
        Thread stderr = Drain(errRead, Path.Combine(control, "stderr.txt"), maximum);
        // 控制后端退出会关闭 stdin；启动器随即终止自己的 Job，避免孤儿代码执行。
        var watch = new Thread(delegate() { try { Console.ReadLine(); } catch {} cancelled = true; });
        watch.IsBackground = true; watch.Start();
        stage = "resume"; Check(Win32.ResumeThread(pi.Thread) != 0xffffffff); executed = true;
        var timer = Stopwatch.StartNew(); status = "exited"; stage = "wait";
        while (Win32.WaitForSingleObject(process, 20) == 258) {
            if (cancelled || outputLimit || timer.Elapsed.TotalSeconds >= seconds) {
                status = cancelled ? "cancelled" : outputLimit ? "output_limit" : "timed_out";
                Check(Win32.TerminateJobObject(job, 125)); break;
            }
        }
        Check(Win32.WaitForSingleObject(process, 5000) == 0);
        Check(Win32.GetExitCodeProcess(process, out exitCode));
        if (!stdout.Join(5000) || !stderr.Join(5000)) throw new InvalidOperationException();
        if (outputLimit && status == "exited") status = "output_limit";
        Win32.Accounting accounting;
        Check(Win32.QueryInformationJobObject(job, 1, out accounting, Marshal.SizeOf(typeof(Win32.Accounting)), IntPtr.Zero));
        cleaned = accounting.ActiveProcesses == 0;
    }
    private void Cleanup() {
        if (process != IntPtr.Zero) { Win32.TerminateProcess(process, 125); Win32.WaitForSingleObject(process, 5000); }
        if (job != IntPtr.Zero) Win32.TerminateJobObject(job, 125);
        foreach (var h in handles) Win32.CloseHandle(h);
        foreach (var grant in grants) {
            try { var acl = Directory.GetAccessControl(grant.Item1); acl.RemoveAccessRuleSpecific(grant.Item2); Directory.SetAccessControl(grant.Item1, acl); }
            catch { cleaned = false; }
        }
        if (attributes != IntPtr.Zero) { Win32.DeleteProcThreadAttributeList(attributes); Marshal.FreeHGlobal(attributes); }
        foreach (var p in buffers) Marshal.FreeHGlobal(p);
        foreach (var p in localBuffers) Win32.LocalFree(p);
        if (childSecurity != IntPtr.Zero) Win32.LocalFree(childSecurity);
        if (created) profileDeleted = Win32.DeleteAppContainerProfile(profile) >= 0;
        if (sid != IntPtr.Zero) Win32.FreeSid(sid);
        pinnedFiles.Dispose();
    }
    private static int Main(string[] args) {
        var runner = new Runner();
        try { runner.Run(args); }
        catch (Exception e) { runner.error = e is Win32Exception ? ((Win32Exception)e).NativeErrorCode : e.HResult; runner.status = "setup_or_runner_failed"; }
        finally { runner.Cleanup(); }
        string receipt = "{\"schema_version\":1,\"stage\":\"" + runner.stage + "\",\"status\":\"" + runner.status + "\",\"executed\":" +
            runner.executed.ToString().ToLowerInvariant() + ",\"exit_code\":" + runner.exitCode +
            ",\"pid\":" + runner.pid + ",\"appcontainer\":" + runner.appContainer.ToString().ToLowerInvariant() +
            ",\"lpac\":" + runner.lpac.ToString().ToLowerInvariant() + ",\"cleanup_verified\":" +
            runner.cleaned.ToString().ToLowerInvariant() + ",\"profile_deleted\":" + runner.profileDeleted.ToString().ToLowerInvariant() +
            ",\"output_bytes_seen\":" + runner.outputBytes + ",\"error_code\":" + runner.error + "}";
        try {
            if (runner.recoveryControl != null) DurableText(Path.Combine(runner.recoveryControl, "native-final.json"), receipt);
        } catch { return 2; }
        Console.WriteLine(receipt);
        return runner.executed && runner.cleaned && runner.profileDeleted ? 0 : 2;
    }
}
