# Inno's launcher exits before its second phase finishes usPostUninstall.
# The tracker starts the launcher itself: suspended, then placed in a Windows Job Object,
# and only then resumed. So every process of the uninstall tree is in the job from its
# birth: the launcher, everything it starts and everything below that. The job allows no
# breakaway, and a job that a process makes for its own children nests inside ours.
# The launcher inherits no handle of the caller's, so no process of the tree can hold the
# caller's output open.
# The wait ends when the job's own accounting counts no running process. That count is
# exact and needs no message. Microsoft's documentation says the job's completion-port
# messages are notifications whose delivery is not guaranteed, so they never decide the
# end of the wait; they only record who was in the job.
# Members are recorded two ways: from each "new process" message, and from the job's
# process id list, read on every update (it includes nested jobs). Either way a process is
# opened at once and recorded only if IsProcessInJob confirms it is in our job, with a
# handle held so its exit code can be read after it ends. An id that has ended or been
# reused fails that open or IsProcessInJob and is ignored, so it does not matter whether the
# list keeps ended processes. When the job has no running process, the messages already
# queued are read once more. A process that lost its message and ended between two reads
# of the list is not recorded; the job's counts in every failure message show such a gap.
# Never infer completion from the disappearance of files or registry values, and never use
# a fixed delay.
# If the start, the placing in the job or the resume fails, New-UninstallTracker fails
# with that step and the Windows error number, and the suspended launcher is ended, never
# left behind.
# Failure messages show process ids, the counts and the image file names of the tree only,
# never a path.
# For tests only, never in real scripts: -DiscoverAfterRootExit makes the first look wait
# until the launcher has exited, as a slow first look would; -DropMessagesForTest reads the
# messages but records none, so members come from the process id list alone.
# -WorkerExpected (the uninstall scripts): Assert fails unless the actual worker,
# _unins.tmp, was seen in the job with a known exit code. A console host or any other
# process is never taken for the worker.

if (-not ('DustyUninstallJob' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Collections.Concurrent;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

public sealed class DustyUninstallJobEntry {
    public Process Process;
    public string Name;
    public bool Worker;
    public bool ExitKnown;
    public bool FromList;
}

// For test scripts: ends this PowerShell after the given time, writing a line to the
// state file first, so a stalled script reports where it was instead of meeting an
// outer limit with nothing to show.
public static class DustyUninstallWatchdog {
    static Timer timer;

    public static void Start(int milliseconds, string stateFile) {
        timer = new Timer(delegate {
            try {
                File.AppendAllText(stateFile, "watchdog: ended PowerShell after " + milliseconds + " ms\n");
            } catch (IOException) {
            } catch (UnauthorizedAccessException) {
            }
            Process.GetCurrentProcess().Kill();
        }, null, milliseconds, Timeout.Infinite);
    }
}

// The launcher, read through the handle CreateProcess gave the tracker.
public sealed class DustyUninstallLauncher {
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetExitCodeProcess(IntPtr process, out uint code);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool CloseHandle(IntPtr handle);

    readonly object gate = new object();
    IntPtr handle;
    int code;
    bool exited;
    public readonly int Id;

    internal DustyUninstallLauncher(IntPtr handle, int id) {
        this.handle = handle;
        Id = id;
    }

    public bool WaitForExit(int milliseconds) {
        lock (gate) {
            if (exited) return true;
            if (handle == IntPtr.Zero) return false;
            uint result = WaitForSingleObject(handle, (uint)milliseconds);
            if (result == uint.MaxValue) {
                int error = Marshal.GetLastWin32Error();
                throw new Win32Exception(error, "WaitForSingleObject for the launcher failed, Windows error " + error);
            }
            if (result != 0) return false;
            uint value;
            if (!GetExitCodeProcess(handle, out value)) {
                int error = Marshal.GetLastWin32Error();
                throw new Win32Exception(error, "GetExitCodeProcess for the launcher failed, Windows error " + error);
            }
            code = (int)value;
            exited = true;
            return true;
        }
    }

    public bool HasExited { get { return WaitForExit(0); } }

    public int ExitCode {
        get {
            if (!HasExited) throw new InvalidOperationException("The uninstall launcher has not exited");
            return code;
        }
    }

    // The exit code stays readable after the handle is closed.
    public void Close() {
        lock (gate) {
            if (handle == IntPtr.Zero) return;
            WaitForExit(0);
            CloseHandle(handle);
            handle = IntPtr.Zero;
        }
    }
}

public sealed class DustyUninstallJob : IDisposable {
    [StructLayout(LayoutKind.Sequential)]
    struct BasicLimit {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize;
        public UIntPtr MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct IoCounters {
        public ulong ReadOperationCount;
        public ulong WriteOperationCount;
        public ulong OtherOperationCount;
        public ulong ReadTransferCount;
        public ulong WriteTransferCount;
        public ulong OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct ExtendedLimit {
        public BasicLimit Basic;
        public IoCounters Io;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct Accounting {
        public long TotalUserTime;
        public long TotalKernelTime;
        public long ThisPeriodTotalUserTime;
        public long ThisPeriodTotalKernelTime;
        public uint TotalPageFaultCount;
        public uint TotalProcesses;
        public uint ActiveProcesses;
        public uint TotalTerminatedProcesses;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct PortLink {
        public IntPtr CompletionKey;
        public IntPtr Port;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct StartupInfo {
        public uint cb;
        public string lpReserved;
        public string lpDesktop;
        public string lpTitle;
        public uint dwX;
        public uint dwY;
        public uint dwXSize;
        public uint dwYSize;
        public uint dwXCountChars;
        public uint dwYCountChars;
        public uint dwFillAttribute;
        public uint dwFlags;
        public ushort wShowWindow;
        public ushort cbReserved2;
        public IntPtr lpReserved2;
        public IntPtr hStdInput;
        public IntPtr hStdOutput;
        public IntPtr hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct ProcessInformation {
        public IntPtr hProcess;
        public IntPtr hThread;
        public uint dwProcessId;
        public uint dwThreadId;
    }

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern IntPtr CreateJobObjectW(IntPtr attributes, string name);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref ExtendedLimit info, uint length);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref PortLink info, uint length);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool QueryInformationJobObject(IntPtr job, int infoClass, out Accounting info, uint length, IntPtr returned);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool QueryInformationJobObject(IntPtr job, int infoClass, IntPtr info, uint length, IntPtr returned);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool IsProcessInJob(IntPtr process, IntPtr job, out bool result);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern IntPtr CreateIoCompletionPort(IntPtr file, IntPtr existing, UIntPtr key, uint threads);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetQueuedCompletionStatus(IntPtr port, out uint message, out UIntPtr key, out IntPtr data, uint milliseconds);
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool CreateProcessW(
        string application, StringBuilder commandLine, IntPtr processAttributes, IntPtr threadAttributes,
        bool inheritHandles, uint flags, IntPtr environment, string directory,
        ref StartupInfo startup, out ProcessInformation created);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern uint ResumeThread(IntPtr thread);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool TerminateProcess(IntPtr process, uint code);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool QueryFullProcessImageNameW(IntPtr process, uint flags, StringBuilder name, ref uint size);

    const int AccountingClass = 1;
    const int ProcessIdListClass = 3;
    const int MoreData = 234;
    const int PortClass = 7;
    const int ExtendedLimitClass = 9;
    const uint KillOnJobClose = 0x2000;
    const uint NewProcessMessage = 6;
    const uint Suspended = 0x00000004;
    const uint NoWindow = 0x08000000;
    const uint UseShowWindow = 0x00000001;
    const ushort HideWindow = 0;
    const string WorkerImage = "_unins.tmp";

    readonly IntPtr job;
    readonly IntPtr port;
    readonly Thread listener;
    readonly bool dropMessages;
    volatile bool closing;
    int messages;
    int fromMessages;
    int fromList;
    DustyUninstallLauncher launcher;
    public readonly ConcurrentDictionary<int, DustyUninstallJobEntry> Members =
        new ConcurrentDictionary<int, DustyUninstallJobEntry>();

    public DustyUninstallJob(bool dropMessagesForTest) {
        dropMessages = dropMessagesForTest;
        job = CreateJobObjectW(IntPtr.Zero, null);
        if (job == IntPtr.Zero) throw Failure("CreateJobObject");
        ExtendedLimit limit = new ExtendedLimit();
        limit.Basic.LimitFlags = KillOnJobClose; // no breakaway flag: nothing leaves the job
        if (!SetInformationJobObject(job, ExtendedLimitClass, ref limit, (uint)Marshal.SizeOf(typeof(ExtendedLimit))))
            throw Failure("SetInformationJobObject limits");
        port = CreateIoCompletionPort(new IntPtr(-1), IntPtr.Zero, UIntPtr.Zero, 1);
        if (port == IntPtr.Zero) throw Failure("CreateIoCompletionPort");
        PortLink link = new PortLink();
        link.CompletionKey = job;
        link.Port = port;
        if (!SetInformationJobObject(job, PortClass, ref link, (uint)Marshal.SizeOf(typeof(PortLink))))
            throw Failure("SetInformationJobObject port");
        listener = new Thread(Listen);
        listener.IsBackground = true;
        listener.Start();
    }

    // Call at once after the failing call, while the error number is still its own.
    static Win32Exception Failure(string step) {
        int error = Marshal.GetLastWin32Error();
        return new Win32Exception(error, step + " failed, Windows error " + error);
    }

    // Starts the launcher suspended, places it in the job, then resumes it, so nothing of
    // the tree is born beyond the job. On any failure the suspended process is ended.
    public DustyUninstallLauncher Start(
        string program, string[] arguments, string directory, bool noWindow, bool hidden) {
        if (launcher != null) throw new InvalidOperationException("The uninstall launcher was already started");
        StringBuilder line = new StringBuilder();
        line.Append('"').Append(program).Append('"');
        foreach (string argument in arguments) AppendArgument(line, argument);
        StartupInfo startup = new StartupInfo();
        startup.cb = (uint)Marshal.SizeOf(typeof(StartupInfo));
        if (hidden) {
            startup.dwFlags = UseShowWindow;
            startup.wShowWindow = HideWindow;
        }
        ProcessInformation created;
        if (!CreateProcessW(
                program, line, IntPtr.Zero, IntPtr.Zero, false, Suspended | (noWindow ? NoWindow : 0),
                IntPtr.Zero, string.IsNullOrEmpty(directory) ? null : directory, ref startup, out created))
            throw Failure("CreateProcess for the launcher");
        try {
            if (!AssignProcessToJobObject(job, created.hProcess)) throw Failure("AssignProcessToJobObject for the launcher");
            if (ResumeThread(created.hThread) == uint.MaxValue) throw Failure("ResumeThread for the launcher");
        } catch {
            TerminateProcess(created.hProcess, 1);
            WaitForSingleObject(created.hProcess, 5000);
            CloseHandle(created.hThread);
            CloseHandle(created.hProcess);
            throw;
        }
        CloseHandle(created.hThread);
        launcher = new DustyUninstallLauncher(created.hProcess, (int)created.dwProcessId);
        return launcher;
    }

    // The quoting .NET's ProcessStartInfo.ArgumentList uses, which the C runtime and
    // Inno's own parameter reading both undo.
    static void AppendArgument(StringBuilder line, string argument) {
        line.Append(' ');
        if (argument.Length > 0 && argument.IndexOfAny(new char[] { ' ', '\t', '\n', '\v', '"' }) < 0) {
            line.Append(argument);
            return;
        }
        line.Append('"');
        int i = 0;
        while (i < argument.Length) {
            char c = argument[i++];
            if (c == '\\') {
                int slashes = 1;
                while (i < argument.Length && argument[i] == '\\') { i++; slashes++; }
                if (i == argument.Length) {
                    line.Append('\\', slashes * 2);
                } else if (argument[i] == '"') {
                    line.Append('\\', slashes * 2 + 1).Append('"');
                    i++;
                } else {
                    line.Append('\\', slashes);
                }
            } else if (c == '"') {
                line.Append('\\').Append('"');
            } else {
                line.Append(c);
            }
        }
        line.Append('"');
    }

    // Reads the port until closing; each "new process" message records its process.
    void Listen() {
        while (!closing) {
            uint message;
            UIntPtr key;
            IntPtr data;
            if (GetQueuedCompletionStatus(port, out message, out key, out data, 100)) Take(message, data);
        }
    }

    void Take(uint message, IntPtr data) {
        if (message != NewProcessMessage) return;
        Interlocked.Increment(ref messages);
        if (!dropMessages) Note((int)data.ToInt64(), false);
    }

    // Records a process once, by its own id, only if it is in this job; a handle is held
    // open so that its exit code can still be read after it ends. An id that has ended or
    // been reused fails the open or IsProcessInJob, and is ignored.
    void Note(int processId, bool listed) {
        if (Members.ContainsKey(processId)) return;
        Process process;
        try {
            process = Process.GetProcessById(processId);
        } catch (ArgumentException) {
            return;
        } catch (InvalidOperationException) {
            return;
        }
        DustyUninstallJobEntry entry = new DustyUninstallJobEntry();
        try {
            IntPtr handle = process.Handle;
            bool inJob;
            if (!IsProcessInJob(handle, job, out inJob) || !inJob) {
                process.Dispose();
                return;
            }
            entry.Process = process;
            entry.ExitKnown = true;
            entry.FromList = listed;
            StringBuilder name = new StringBuilder(1024);
            uint size = (uint)name.Capacity;
            if (QueryFullProcessImageNameW(handle, 0, name, ref size)) {
                entry.Name = Path.GetFileName(name.ToString());
                entry.Worker = string.Equals(entry.Name, WorkerImage, StringComparison.OrdinalIgnoreCase);
            }
        } catch (InvalidOperationException) {
            process.Dispose();
            return;
        } catch (Win32Exception) {
            process.Dispose();
            return;
        }
        if (Members.TryAdd(processId, entry)) {
            if (listed) Interlocked.Increment(ref fromList);
            else Interlocked.Increment(ref fromMessages);
        } else {
            process.Dispose();
        }
    }

    // Records every process the job's process id list names (nested jobs included).
    public void Poll() {
        int slots = 64;
        while (true) {
            int length = 8 + slots * IntPtr.Size;
            IntPtr buffer = Marshal.AllocHGlobal(length);
            try {
                if (!QueryInformationJobObject(job, ProcessIdListClass, buffer, (uint)length, IntPtr.Zero)) {
                    int error = Marshal.GetLastWin32Error();
                    if (error == MoreData && slots < 65536) {
                        slots *= 4;
                        continue;
                    }
                    throw new Win32Exception(error, "QueryInformationJobObject process list failed, Windows error " + error);
                }
                int count = Marshal.ReadInt32(buffer, 4);
                for (int i = 0; i < count; i++) {
                    Note((int)Marshal.ReadIntPtr(buffer, 8 + i * IntPtr.Size).ToInt64(), true);
                }
                return;
            } finally {
                Marshal.FreeHGlobal(buffer);
            }
        }
    }

    // Reads the messages already queued, without waiting.
    public void Drain() {
        uint message;
        UIntPtr key;
        IntPtr data;
        while (GetQueuedCompletionStatus(port, out message, out key, out data, 0)) Take(message, data);
    }

    Accounting Account() {
        Accounting info;
        if (!QueryInformationJobObject(job, AccountingClass, out info, (uint)Marshal.SizeOf(typeof(Accounting)), IntPtr.Zero))
            throw Failure("QueryInformationJobObject");
        return info;
    }

    // True when the job's own accounting counts no running process. No message is needed.
    public bool Settled() {
        return Account().ActiveProcesses == 0;
    }

    public int MessagesRead { get { return Volatile.Read(ref messages); } }
    public int RecordedFromMessages { get { return Volatile.Read(ref fromMessages); } }
    public int RecordedFromList { get { return Volatile.Read(ref fromList); } }

    // The job's own counts beside what was recorded, for every failure message.
    public string Counts() {
        Accounting info = Account();
        return "job counted " + info.TotalProcesses + " processes (" + info.ActiveProcesses + " running), recorded "
            + Members.Count + " (" + RecordedFromMessages + " from messages, " + RecordedFromList
            + " from the process list; " + MessagesRead + " messages read)";
    }

    // Closing the job ends every process still in it (kill on close), the launcher too.
    public void Dispose() {
        if (closing) return; // once only: a second close could hit a reused handle value
        closing = true;
        listener.Join(1000);
        CloseHandle(job);
        CloseHandle(port);
    }
}
'@
}

function New-UninstallTracker(
    [string]$FilePath, [string[]]$ArgumentList = @(), [string]$WorkingDirectory = '',
    [switch]$NoWindow, [switch]$Hidden, [switch]$DiscoverAfterRootExit, [switch]$WorkerExpected,
    [switch]$DropMessagesForTest
) {
    if (-not $FilePath) { throw 'New-UninstallTracker needs the launcher program' }
    $job = [DustyUninstallJob]::new([bool]$DropMessagesForTest)
    try {
        $root = $job.Start(
            [IO.Path]::GetFullPath($FilePath), [string[]]@($ArgumentList), $WorkingDirectory,
            [bool]$NoWindow, [bool]$Hidden)
    } catch {
        $job.Dispose()
        throw "Uninstall tracker: $($_.Exception.GetBaseException().Message)"
    }
    return @{
        Root=$root; Job=$job; Children=@{}
        DiscoverAfterRootExit=[bool]$DiscoverAfterRootExit; WorkerExpected=[bool]$WorkerExpected
    }
}

# What the job held: image file names and process ids only, never a path; and the job's
# own counts beside them.
function Get-UninstallTrackerHeld($Tracker) {
    $rows = @($Tracker.Job.Members.ToArray() | Sort-Object { [int]$_.Key } | ForEach-Object {
        $name = if ($_.Value.Name) { $_.Value.Name } else { '(name unread)' }
        "$name ($($_.Key))"
    })
    return "held $($rows.Count): $($rows -join ', '); $($Tracker.Job.Counts())"
}

function Update-UninstallTracker($Tracker) {
    if ($Tracker.DiscoverAfterRootExit) {
        $Tracker.DiscoverAfterRootExit = $false
        if (-not $Tracker.Root.WaitForExit(10000)) { throw 'Launcher did not exit before discovery' }
    }
    $Tracker.Job.Poll()
    $active = -not $Tracker.Job.Settled()
    if (-not $active) { $Tracker.Job.Drain() }
    foreach ($pair in $Tracker.Job.Members.ToArray()) {
        $childId = [int]$pair.Key
        if ($childId -eq $Tracker.Root.Id -or $Tracker.Children.ContainsKey($childId)) { continue }
        $Tracker.Children[$childId] = @{
            Process=$pair.Value.Process; Name=$pair.Value.Name; Worker=$pair.Value.Worker
            ExitKnown=$pair.Value.ExitKnown
        }
    }
    return ($active -or -not $Tracker.Root.HasExited)
}

function Assert-UninstallTrackerExit($Tracker, [int]$ExpectedExit) {
    $running = Update-UninstallTracker $Tracker
    $held = Get-UninstallTrackerHeld $Tracker
    if ($running) { throw "Uninstall worker is still running; $held" }
    if ($Tracker.Root.ExitCode -ne $ExpectedExit) {
        throw "Uninstall launcher exit code mismatch: $($Tracker.Root.ExitCode), expected $ExpectedExit; $held"
    }
    $workers = @($Tracker.Children.Values | Where-Object { $_.Worker })
    if ($Tracker.WorkerExpected -and $workers.Count -lt 1) { throw "Uninstall worker expected but none started; $held" }
    foreach ($entry in $workers) {
        if (-not $entry.ExitKnown) { throw "Actual uninstall worker exit code unknown; $held" }
        if ($entry.Process.ExitCode -ne $ExpectedExit) {
            throw "Actual uninstall worker exit code mismatch: $($entry.Process.ExitCode), expected $ExpectedExit; $held"
        }
    }
}

# Closing the job ends whatever of the tree still runs, the launcher included.
function Close-UninstallTracker($Tracker) {
    $Tracker.Job.Dispose()
    [void]$Tracker.Root.WaitForExit(5000)
    $Tracker.Root.Close()
    foreach ($entry in @($Tracker.Children.Values)) {
        if ($null -ne $entry.Process) {
            [void]$entry.Process.WaitForExit(5000)
            $entry.Process.Dispose()
            $entry.Process = $null # a second Close finds nothing left to wait on
        }
    }
}
