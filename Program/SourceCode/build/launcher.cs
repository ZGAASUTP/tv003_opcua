// Запускатель «Весового монитора ТВ-003/05Н».
//
// Vesy.exe — тонкая обёртка: она находит рядом с собой папку Runtime
// (переносимый Python) и запускает нужный модуль приложения.
//
//   Vesy.exe              — окно монитора (pythonw -m app.gui)
//   Vesy.exe --headless   — без окна, только опрос и OPC UA (pythonw -m app.main)
//
// Все остальные аргументы передаются приложению как есть (например,
// --port 4841 или --config config.json).
//
// Сборка: csc /target:winexe /out:Vesy.exe launcher.cs

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;

internal static class Launcher
{
    private const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000;
    private const int JobObjectExtendedLimitInformation = 9;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr CreateJobObject(IntPtr attributes, string name);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetInformationJobObject(IntPtr job, int infoClass,
        IntPtr info, uint infoLength);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr handle);

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
    {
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
    private struct IO_COUNTERS
    {
        public ulong ReadOperationCount;
        public ulong WriteOperationCount;
        public ulong OtherOperationCount;
        public ulong ReadTransferCount;
        public ulong WriteTransferCount;
        public ulong OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }

    private static IntPtr _job = IntPtr.Zero;
    private static string _baseDir = "";

    private static void Log(string message)
    {
        try
        {
            File.AppendAllText(Path.Combine(_baseDir, "launcher.log"),
                DateTime.Now.ToString("HH:mm:ss.fff ") + message + "\r\n");
        }
        catch (Exception)
        {
        }
    }

    private static void EnableKillOnClose(IntPtr process)
    {
        try
        {
            _job = CreateJobObject(IntPtr.Zero, null);
            if (_job == IntPtr.Zero)
            {
                return;
            }
            var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            int length = Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
            IntPtr pointer = Marshal.AllocHGlobal(length);
            try
            {
                Marshal.StructureToPtr(info, pointer, false);
                SetInformationJobObject(_job, JobObjectExtendedLimitInformation, pointer, (uint)length);
            }
            finally
            {
                Marshal.FreeHGlobal(pointer);
            }
            AssignProcessToJobObject(_job, process);
        }
        catch (Exception)
        {
            // Объект заданий — необязательная страховка: без него программа работает.
        }
    }

    private static string Quote(string value)
    {
        if (value.IndexOf(' ') < 0 && value.IndexOf('"') < 0)
        {
            return value;
        }
        return "\"" + value.Replace("\"", "\\\"") + "\"";
    }

    [STAThread]
    private static int Main(string[] args)
    {
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        _baseDir = baseDir;
        Log("старт, каталог " + baseDir);
        string pythonw = Path.Combine(Path.Combine(baseDir, "Runtime"), "pythonw.exe");
        if (!File.Exists(pythonw))
        {
            MessageBox.Show(
                "Не найден Runtime\\pythonw.exe рядом с программой.\n" +
                "Распакуйте архив с программой целиком, не разрывая папку Runtime.",
                "Весовой монитор", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 2;
        }

        bool headless = false;
        var forwarded = new List<string>();
        foreach (string arg in args)
        {
            if (string.Equals(arg, "--headless", StringComparison.OrdinalIgnoreCase))
            {
                headless = true;
            }
            else
            {
                forwarded.Add(arg);
            }
        }

        // Имя exe выбирает режим: VesyEmulator.exe — эмулятор терминала,
        // Vesy.exe --headless — сервер без окна, иначе обычное окно монитора.
        string exeName = Path.GetFileNameWithoutExtension(Application.ExecutablePath);
        bool emulator = exeName.IndexOf("Emulator", StringComparison.OrdinalIgnoreCase) >= 0;

        var command = new System.Text.StringBuilder();
        if (emulator)
        {
            command.Append("-m app.emulator");
        }
        else
        {
            command.Append(headless ? "-m app.main" : "-m app.gui");
        }
        foreach (string arg in forwarded)
        {
            command.Append(' ').Append(Quote(arg));
        }

        var startInfo = new ProcessStartInfo(pythonw, command.ToString());
        startInfo.WorkingDirectory = baseDir;
        startInfo.UseShellExecute = false;
        startInfo.CreateNoWindow = true;

        Process process;
        try
        {
            process = Process.Start(startInfo);
        }
        catch (Exception error)
        {
            MessageBox.Show("Не удалось запустить программу:\n" + error.Message,
                "Весовой монитор", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 3;
        }
        if (process == null)
        {
            return 3;
        }

        Log("запущен pid " + process.Id + ", аргументы: " + command);
        EnableKillOnClose(process.Handle);
        process.WaitForExit();
        Log("процесс завершился, код " + process.ExitCode);
        if (_job != IntPtr.Zero)
        {
            CloseHandle(_job);
        }
        return process.ExitCode;
    }
}
