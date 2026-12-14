#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif

#include <windows.h>
#include <stdio.h>
#include <wchar.h>

#include "driver_listener.h"
#include "event_queue.h"
#include "irp_logger.h"

static HANDLE g_hStopEvent = NULL;
static HANDLE g_hCleanupDoneEvent = NULL;

static void OnKernelIrpRecord(_In_ const IRP_RECORD *Record, _In_opt_ void *Context)
{
    EventQueue_Push((EVENT_QUEUE *)Context, Record);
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
            /* Cho luong chinh toi da 3s de xa Ring Buffer va dong file CSV truoc khi OS tat console */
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
           "Mac dinh: Data\\Raw\\irp_YYYYMMDD_HHMMSS.csv\n");
}

static int RunCollection(const WCHAR *csvPath)
{
    EVENT_QUEUE *queue = NULL;
    IRP_LOGGER *logger = NULL;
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

    hr = EventQueue_Create(&queue, EVENT_QUEUE_CAPACITY);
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

    hr = IrpLogger_Start(queue, csvPath, &logger);
    if (FAILED(hr)) {
        fprintf(stderr, "[ERROR] Khoi tao CSV that bai (hr=0x%08lX).\n", (ULONG)hr);
        goto cleanup;
    }

    wprintf(L"[+] Ket noi thanh cong %ls (Driver status = %lu)\n", RANSOM_PORT_NAME, status);
    wprintf(L"[+] Dang ghi log vao: %ls\n[*] Nhan Ctrl+C de dung va luu file...\n", csvPath);
    while (DriverListener_IsRunning() && IrpLogger_IsRunning(logger)) {
        DWORD wait = WaitForSingleObject(g_hStopEvent, 500);
        if (wait == WAIT_TIMEOUT) continue;
        if (wait == WAIT_OBJECT_0) result = 0;
        break;
    }
    if (result != 0) fprintf(stderr, "[ERROR] Phien thu dung dot ngot.\n");

cleanup:
    // Dừng bên gửi trước, sau đó xả hàng đợi và đóng CSV.
    DriverListener_Disconnect();
    if (queue) EventQueue_Close(queue);
    if (logger) {
        IRP_LOGGER_STATS logStats;
        EVENT_QUEUE_STATS queueStats;
        IrpLogger_Finish(logger, &logStats);
        EventQueue_GetStats(queue, &queueStats);
        wprintf(L"[DONE] RowsWritten=%lld | TotalPushed=%lld | Dropped=%lld | WriteErrors=%lld\n",
                logStats.RowsWritten, queueStats.TotalPushed, queueStats.DroppedFull, logStats.WriteErrors);
        if (logStats.WriteErrors || queueStats.CurrentQueued) result = 1;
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
    if (argc > 1 && !_wcsicmp(argv[1], L"--monitor")) {
        fprintf(stderr, "[ERROR] Che do --monitor chua duoc ho tro.\n");
        return 2;
    }

    int index = 1;
    if (index < argc && !_wcsicmp(argv[index], L"--collect")) index++;
    if (index < argc && !_wcsicmp(argv[index], L"--out")) {
        if (++index == argc) {
            PrintUsage();
            return 2;
        }
    }
    if (index < argc) name = argv[index++];
    if (index != argc || (name && name[0] == L'-')) {
        PrintUsage();
        return 2;
    }

    WCHAR csvPath[MAX_PATH * 2];
    if (!BuildOutputCsvPath(name, csvPath, ARRAYSIZE(csvPath))) {
        fprintf(stderr, "[ERROR] Duong dan CSV trong Data\\Raw khong hop le.\n");
        return 1;
    }

    int result = 1;
    g_hStopEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    g_hCleanupDoneEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (g_hStopEvent && g_hCleanupDoneEvent && SetConsoleCtrlHandler(ConsoleCtrlHandler, TRUE)) {
        result = RunCollection(csvPath);
        SetEvent(g_hCleanupDoneEvent);
        SetConsoleCtrlHandler(ConsoleCtrlHandler, FALSE);
    } else {
        fprintf(stderr, "[ERROR] Khoi tao console that bai (err=%lu).\n", GetLastError());
    }

    if (g_hStopEvent) CloseHandle(g_hStopEvent);
    if (g_hCleanupDoneEvent) CloseHandle(g_hCleanupDoneEvent);
    return result;
}
