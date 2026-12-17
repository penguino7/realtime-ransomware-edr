#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif

#include <windows.h>
#include <stdio.h>
#include <wchar.h>

#include "control_server.h"
#include "driver_listener.h"
#include "event_queue.h"
#include "irp_logger.h"
#include "pipe_server.h"

static HANDLE g_hStopEvent = NULL;
static HANDLE g_hCleanupDoneEvent = NULL;

static void OnKernelIrpRecord(_In_ const IRP_RECORD *Record, _In_opt_ void *Context)
{
    EventQueue_Push((EVENT_QUEUE *)Context, Record);
}

static HRESULT OnControlCommand(
    _In_ const COMMAND_RECORD *Command,
    _Out_ ULONG *OutValue,
    _In_opt_ void *Context)
{
    (void)Context;
    *OutValue = 0;

    switch (Command->CommandType) {
        case CMD_BLOCK_GID: {
            HRESULT hr = DriverListener_BlockGid(Command->TargetGroupId);
            if (SUCCEEDED(hr)) *OutValue = Command->TargetGroupId;
            return hr;
        }
        case CMD_UNBLOCK_GID: {
            HRESULT hr = DriverListener_UnblockGid(Command->TargetGroupId);
            if (SUCCEEDED(hr)) *OutValue = Command->TargetGroupId;
            return hr;
        }
        case CMD_QUERY_STATUS: {
            DWORD drvStatus = 0;
            HRESULT hr = DriverListener_QueryStatus(&drvStatus);
            if (SUCCEEDED(hr)) *OutValue = drvStatus;
            return hr;
        }
        default:
            return E_INVALIDARG;
    }
}

static BOOL WINAPI ConsoleCtrlHandler(_In_ DWORD CtrlType)
{
    switch (CtrlType) {
        case CTRL_C_EVENT:
        case CTRL_BREAK_EVENT:
            if (g_hStopEvent != NULL) {
                SetEvent(g_hStopEvent);
            }
            return TRUE;

        case CTRL_CLOSE_EVENT:
        case CTRL_LOGOFF_EVENT:
        case CTRL_SHUTDOWN_EVENT:
            if (g_hStopEvent != NULL) {
                SetEvent(g_hStopEvent);
            }
            // Chờ tối đa 3 giây để dừng các luồng.
            if (g_hCleanupDoneEvent != NULL) {
                WaitForSingleObject(g_hCleanupDoneEvent, 3000);
            }
            return TRUE;

        default:
            return FALSE;
    }
}

static BOOL DirExistsW(_In_z_ const WCHAR *Path)
{
    DWORD attr = GetFileAttributesW(Path);
    return (attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY) != 0);
}

static BOOL EnsureDirRecursivePair(_In_z_ const WCHAR *DataDir, _In_z_ const WCHAR *RawDir)
{
    if (!CreateDirectoryW(DataDir, NULL) && GetLastError() != ERROR_ALREADY_EXISTS) {
        return FALSE;
    }
    if (!CreateDirectoryW(RawDir, NULL) && GetLastError() != ERROR_ALREADY_EXISTS) {
        return FALSE;
    }
    return TRUE;
}

static BOOL ResolveAndEnsureRawDir(_Out_writes_z_(CapChars) WCHAR *OutRawDir, _In_ DWORD CapChars)
{
    WCHAR dataDir[MAX_PATH * 2];

    /* 1. Neu thu muc lam viec hien tai da co Data\ (vd root repo) -> dung Data\Raw tai cho */
    if (DirExistsW(L"Data")) {
        if (GetFullPathNameW(L"Data", (DWORD)(sizeof(dataDir) / sizeof(dataDir[0])), dataDir, NULL) > 0) {
            swprintf_s(OutRawDir, CapChars, L"%ls\\Raw", dataDir);
            return EnsureDirRecursivePair(dataDir, OutRawDir);
        }
    }

    /* 2. Lay thu muc chua RansomAgent.exe; neu o UserAgent\bin\ va thay ..\..\Data thi dung Data\Raw cua repo */
    WCHAR exeDir[MAX_PATH * 2] = { 0 };
    DWORD n = GetModuleFileNameW(NULL, exeDir, (DWORD)(sizeof(exeDir) / sizeof(exeDir[0])));
    if (n > 0 && n < (DWORD)(sizeof(exeDir) / sizeof(exeDir[0]))) {
        WCHAR *lastSlash = wcsrchr(exeDir, L'\\');
        if (lastSlash != NULL) {
            *lastSlash = L'\0';
        }

        WCHAR repoDataRel[MAX_PATH * 2];
        swprintf_s(repoDataRel, sizeof(repoDataRel) / sizeof(repoDataRel[0]), L"%ls\\..\\..\\Data", exeDir);
        if (DirExistsW(repoDataRel) &&
            GetFullPathNameW(repoDataRel, (DWORD)(sizeof(dataDir) / sizeof(dataDir[0])), dataDir, NULL) > 0) {
            swprintf_s(OutRawDir, CapChars, L"%ls\\Raw", dataDir);
            return EnsureDirRecursivePair(dataDir, OutRawDir);
        }

        /* 3. Truong hop chay doc lap tren VM -> tao Data\Raw ngay canh RansomAgent.exe (tranh roi vao System32) */
        swprintf_s(dataDir, sizeof(dataDir) / sizeof(dataDir[0]), L"%ls\\Data", exeDir);
        swprintf_s(OutRawDir, CapChars, L"%ls\\Raw", dataDir);
        return EnsureDirRecursivePair(dataDir, OutRawDir);
    }

    wcsncpy_s(dataDir, sizeof(dataDir) / sizeof(dataDir[0]), L"Data", _TRUNCATE);
    wcsncpy_s(OutRawDir, CapChars, L"Data\\Raw", _TRUNCATE);
    return EnsureDirRecursivePair(dataDir, OutRawDir);
}

static BOOL BuildOutputCsvPath(
    _In_opt_z_ const WCHAR *name,
    _Out_writes_z_(capacity) WCHAR *path,
    _In_ size_t capacity)
{
    WCHAR rawDir[MAX_PATH * 2];
    WCHAR fileName[MAX_PATH];
    if (!ResolveAndEnsureRawDir(rawDir, ARRAYSIZE(rawDir))) return FALSE;

    if (!name || !*name) {
        SYSTEMTIME st;
        GetLocalTime(&st);
        swprintf_s(fileName, ARRAYSIZE(fileName), L"irp_%04u%02u%02u_%02u%02u%02u.csv",
                   st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute, st.wSecond);
        name = fileName;
    } else {
        // Chỉ giữ tên file để lưu trong Data\Raw.
        const WCHAR *slash = wcsrchr(name, L'\\');
        if (slash) name = slash + 1;
        slash = wcsrchr(name, L'/');
        if (slash) name = slash + 1;
        if (!*name || wcschr(name, L':')) return FALSE;
    }

    size_t len = wcslen(name);
    const WCHAR *suffix = len >= 4 && _wcsicmp(name + len - 4, L".csv") == 0 ? L"" : L".csv";
    return _snwprintf_s(path, capacity, _TRUNCATE, L"%ls\\%ls%ls", rawDir, name, suffix) >= 0;
}

static void PrintUsage(void)
{
    printf("RansomAgent.exe [--collect] [ten_file.csv]\n"
           "RansomAgent.exe --out ten_file.csv\n"
           "  CSV mac dinh: Data\\Raw\\irp_YYYYMMDD_HHMMSS.csv\n"
           "RansomAgent.exe --monitor\n"
           "  Truyen I/O va vong doi PID/GID qua Named Pipe V2, can driver V2.\n");
}

static int RunAgent(_In_opt_z_ const WCHAR *csvPath)
{
    EVENT_QUEUE *queue = NULL;
    IRP_LOGGER *logger = NULL;
    PIPE_SERVER *server = NULL;
    CONTROL_SERVER *control = NULL;
    DWORD status = 0;
    int result = 1;
    HRESULT hr = DriverListener_Connect();
    if (FAILED(hr)) {
        fprintf(stderr, "[ERROR] Ket noi \\RansomAgentPort that bai (hr=0x%08lX).\n", (ULONG)hr);
        if (hr == E_ACCESSDENIED) {
            fprintf(stderr, "        -> Hay chay CMD/PowerShell voi quyen Administrator.\n");
        } else if (hr == HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND)) {
            fprintf(stderr, "        -> Hay nap driver truoc bang lenh: fltmc load RansomAgent\n");
        }
        return 1;
    }

    hr = DriverListener_QueryStatus(&status);
    if (FAILED(hr) || status != 1) {
        fprintf(stderr, "[ERROR] CMD_QUERY_STATUS that bai (hr=0x%08lX, status=%lu).\n", (ULONG)hr, status);
        goto cleanup;
    }

    USHORT version = RANSOM_PROTOCOL_IO;
    if (!csvPath) {
        hr = DriverListener_EnableLifecycle(&version);
        if (FAILED(hr)) {
            fprintf(stderr, "[ERROR] --monitor can driver V2. CMD_ENABLE_LIFECYCLE that bai "
                            "(hr=0x%08lX). Kiem tra phien ban driver dang nap.\n", (ULONG)hr);
            goto cleanup;
        }
    }

    hr = EventQueue_Create(&queue, EVENT_QUEUE_CAPACITY, version);
    if (FAILED(hr)) {
        fprintf(stderr, "[ERROR] Khoi tao hang doi that bai (hr=0x%08lX).\n", (ULONG)hr);
        goto cleanup;
    }

    // Chờ listener khởi động trước khi mở CSV có thể trùng tên.
    hr = DriverListener_Start(OnKernelIrpRecord, queue);
    if (FAILED(hr)) {
        fprintf(stderr, "[ERROR] Khoi chay listener that bai (hr=0x%08lX).\n", (ULONG)hr);
        goto cleanup;
    }

    hr = csvPath ? IrpLogger_Start(queue, csvPath, &logger) : PipeServer_Start(queue, &server);
    if (FAILED(hr)) {
        fprintf(stderr, "[ERROR] Khoi tao %s that bai (hr=0x%08lX).\n",
                csvPath ? "CSV" : "Named Pipe", (ULONG)hr);
        goto cleanup;
    }

    if (!csvPath) {
        hr = ControlServer_Start(OnControlCommand, NULL, &control);
        if (FAILED(hr)) {
            fprintf(stderr, "[ERROR] Khoi tao Control Pipe that bai (hr=0x%08lX).\n", (ULONG)hr);
            goto cleanup;
        }
    }

    wprintf(L"[+] Ket noi thanh cong %ls (Driver status = %lu, V%hu)\n", RANSOM_PORT_NAME, status, version);
    if (logger) wprintf(L"[+] Dang ghi log vao: %ls\n", csvPath);
    if (control) wprintf(L"[+] Kenh dieu khien san sang tai: %ls\n", AGENT_CONTROL_PIPE_NAME);
    wprintf(L"[*] Nhan Ctrl+C de dung...\n");
    while (DriverListener_IsRunning() &&
           (server ? PipeServer_IsRunning(server) : IrpLogger_IsRunning(logger)) &&
           (!control || ControlServer_IsRunning(control))) {
        DWORD wait = WaitForSingleObject(g_hStopEvent, 500);
        if (wait == WAIT_TIMEOUT) continue;
        if (wait == WAIT_OBJECT_0) result = 0;
        break;
    }
    if (result != 0) {
        DRIVER_LISTENER_STATS listener;
        DriverListener_GetStats(&listener);
        if (!listener.Running)
            fprintf(stderr, "[ERROR] Listener da dung (hr=0x%08lX, errors=%lld).\n",
                    (ULONG)listener.LastError, listener.MessageErrors);
        else
            fprintf(stderr, "[ERROR] Agent dung dot ngot.\n");
    }

cleanup:
    // Dừng kênh điều khiển trước khi ngắt kết nối cổng driver.
    if (control) {
        CONTROL_SERVER_STATS ctrlStats;
        HRESULT ctrlHr = ControlServer_Finish(control, &ctrlStats);
        wprintf(L"[CTRL] Connections=%lu | Commands=%lld | Blocks=%lld | Unblocks=%lld | Errors=%lld\n",
                ctrlStats.Connections, ctrlStats.CommandsReceived,
                ctrlStats.BlocksSucceeded, ctrlStats.UnblocksSucceeded, ctrlStats.Errors);
        if (FAILED(ctrlHr)) {
            fprintf(stderr, "[ERROR] Control Pipe (hr=0x%08lX).\n", (ULONG)ctrlHr);
            result = 1;
        }
    }
    // Dừng listener trước khi đóng hàng đợi.
    DriverListener_Disconnect();
    if (queue) EventQueue_Close(queue);
    if (logger) {
        IRP_LOGGER_STATS logStats;
        EVENT_QUEUE_STATS queueStats;
        IrpLogger_Finish(logger, &logStats);
        EventQueue_GetStats(queue, &queueStats);
        wprintf(L"[DONE] RowsWritten=%lld | TotalPushed=%lld | Dropped=%lld | WriteErrors=%lld\n",
                logStats.RowsWritten, queueStats.TotalPushed,
                queueStats.DroppedFull + queueStats.DroppedInvalid, logStats.WriteErrors);
        if (logStats.WriteErrors || queueStats.CurrentQueued) result = 1;
    }
    if (server) {
        PIPE_SERVER_STATS pipe;
        EVENT_QUEUE_STATS stats;
        hr = PipeServer_Finish(server, &pipe);
        EventQueue_GetStats(queue, &stats);
        LONG64 dropped = stats.DroppedFull + stats.DroppedInvalid +
                         pipe.Skipped + pipe.Failed + stats.CurrentQueued;
        wprintf(L"[DONE] TotalPushed=%lld | Sent=%lld | Dropped=%lld | Connections=%lu | SlowWrites=%lu\n"
                L"       QueueFull=%lld (GroupExit=%lld) | Invalid=%lld\n"
                L"       Skipped=%lld | Failed=%lld | Pending=%lu\n",
                stats.TotalPushed, pipe.Sent, dropped, pipe.Connections, pipe.SlowWrites,
                stats.DroppedFull, stats.DroppedGroupExit, stats.DroppedInvalid,
                pipe.Skipped, pipe.Failed, stats.CurrentQueued);
        if (FAILED(hr)) {
            fprintf(stderr, "[ERROR] Named Pipe (hr=0x%08lX).\n", (ULONG)hr);
            result = 1;
        }
    }
    EventQueue_Destroy(queue);
    return result;
}

int wmain(int argc, wchar_t *argv[])
{
    SetConsoleOutputCP(CP_UTF8);
    const WCHAR *name = NULL;
    if (argc == 2 && (!_wcsicmp(argv[1], L"-h") || !_wcsicmp(argv[1], L"--help"))) {
        PrintUsage();
        return 0;
    }
    BOOL monitor = argc > 1 && !_wcsicmp(argv[1], L"--monitor");
    int index = monitor ? 2 : 1;
    if (!monitor) {
        if (index < argc && !_wcsicmp(argv[index], L"--collect")) index++;
        if (index < argc && !_wcsicmp(argv[index], L"--out")) {
            index++;
            if (index == argc) {
                PrintUsage();
                return 2;
            }
        }
        if (index < argc) name = argv[index++];
    }
    if (index != argc || (name && name[0] == L'-')) {
        PrintUsage();
        return 2;
    }

    WCHAR csvPath[MAX_PATH * 2];
    if (!monitor && !BuildOutputCsvPath(name, csvPath, ARRAYSIZE(csvPath))) {
        fprintf(stderr, "[ERROR] Duong dan CSV trong Data\\Raw khong hop le.\n");
        return 1;
    }

    int result = 1;
    g_hStopEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    g_hCleanupDoneEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (g_hStopEvent && g_hCleanupDoneEvent && SetConsoleCtrlHandler(ConsoleCtrlHandler, TRUE)) {
        result = RunAgent(monitor ? NULL : csvPath);
        SetEvent(g_hCleanupDoneEvent);
        SetConsoleCtrlHandler(ConsoleCtrlHandler, FALSE);
    } else {
        fprintf(stderr, "[ERROR] Khoi tao console that bai (err=%lu).\n", GetLastError());
    }

    if (g_hStopEvent) CloseHandle(g_hStopEvent);
    if (g_hCleanupDoneEvent) CloseHandle(g_hCleanupDoneEvent);
    return result;
}
