#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif

#include <windows.h>
#include <stdio.h>
#include <wchar.h>

#include "driver_listener.h"
#include "irp_logger.h"

static HANDLE g_hStopEvent = NULL;
static HANDLE g_hCleanupDoneEvent = NULL;

static void OnKernelIrpRecord(_In_ const IRP_RECORD *Record, _In_opt_ void *Context)
{
    (void)Context;
    IrpLogger_Push(Record);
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

static void BuildOutputCsvPath(
    _In_ int Argc,
    _In_reads_(Argc) wchar_t *Argv[],
    _In_z_ const WCHAR *RawDir,
    _Out_writes_z_(CapChars) WCHAR *OutFullPath,
    _In_ DWORD CapChars)
{
    WCHAR fileName[MAX_PATH] = { 0 };
    const WCHAR *rawArg = NULL;

    for (int i = 1; i < Argc; i++) {
        if ((_wcsicmp(Argv[i], L"--out") == 0 || _wcsicmp(Argv[i], L"--collect") == 0) && (i + 1 < Argc)) {
            rawArg = Argv[i + 1];
            break;
        }
        if (Argv[i][0] != L'-') {
            rawArg = Argv[i];
            break;
        }
    }

    if (rawArg != NULL && rawArg[0] != L'\0') {
        /* Chi lay ten file neu nguoi dung truyen kem duong dan, de luon luu trong Data\Raw */
        const WCHAR *slash1 = wcsrchr(rawArg, L'\\');
        const WCHAR *slash2 = wcsrchr(rawArg, L'/');
        const WCHAR *base = rawArg;
        if (slash1 != NULL && (slash2 == NULL || slash1 > slash2)) {
            base = slash1 + 1;
        } else if (slash2 != NULL) {
            base = slash2 + 1;
        }
        wcsncpy_s(fileName, MAX_PATH, base, _TRUNCATE);
    }

    if (fileName[0] == L'\0') {
        SYSTEMTIME st;
        GetLocalTime(&st);
        swprintf_s(
            fileName,
            MAX_PATH,
            L"irp_%04u%02u%02u_%02u%02u%02u.csv",
            st.wYear, st.wMonth, st.wDay,
            st.wHour, st.wMinute, st.wSecond);
    } else {
        size_t len = wcslen(fileName);
        if (len < 4 || _wcsicmp(fileName + len - 4, L".csv") != 0) {
            wcsncat_s(fileName, MAX_PATH, L".csv", _TRUNCATE);
        }
    }

    swprintf_s(OutFullPath, CapChars, L"%ls\\%ls", RawDir, fileName);
}

static void PrintUsage(void)
{
    printf("Cach dung: RansomAgent.exe [ten_file.csv]\n");
    printf("  - Khong truyen tham so: tu luu Data\\Raw\\irp_YYYYMMDD_HHMMSS.csv\n");
    printf("  - Co ten file         : luu vao Data\\Raw\\<ten_file>.csv\n");
}

int wmain(int argc, wchar_t *argv[])
{
    SetConsoleOutputCP(CP_UTF8);

    if (argc >= 2 && (_wcsicmp(argv[1], L"-h") == 0 || _wcsicmp(argv[1], L"--help") == 0)) {
        PrintUsage();
        return 0;
    }

    WCHAR rawDir[MAX_PATH * 2];
    if (!ResolveAndEnsureRawDir(rawDir, (DWORD)(sizeof(rawDir) / sizeof(rawDir[0])))) {
        fprintf(stderr, "[ERROR] Khong the tao thu muc Data\\Raw (err=%lu).\n", GetLastError());
        return 1;
    }

    WCHAR csvPath[MAX_PATH * 2];
    BuildOutputCsvPath(argc, argv, rawDir, csvPath, (DWORD)(sizeof(csvPath) / sizeof(csvPath[0])));

    g_hStopEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    g_hCleanupDoneEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (g_hStopEvent == NULL || g_hCleanupDoneEvent == NULL) {
        fprintf(stderr, "[ERROR] CreateEventW that bai (err=%lu).\n", GetLastError());
        if (g_hStopEvent != NULL) CloseHandle(g_hStopEvent);
        if (g_hCleanupDoneEvent != NULL) CloseHandle(g_hCleanupDoneEvent);
        return 1;
    }

    SetConsoleCtrlHandler(ConsoleCtrlHandler, TRUE);

    HRESULT hr = IrpLogger_Start(csvPath);
    if (FAILED(hr)) {
        fprintf(stderr, "[ERROR] Khong mo duoc file CSV (hr=0x%08lX).\n", (unsigned long)hr);
        SetEvent(g_hCleanupDoneEvent);
        CloseHandle(g_hStopEvent);
        CloseHandle(g_hCleanupDoneEvent);
        return 1;
    }

    hr = DriverListener_Connect();
    if (FAILED(hr)) {
        fprintf(stderr, "[ERROR] Ket noi \\RansomAgentPort that bai (hr=0x%08lX).\n", (unsigned long)hr);
        if (hr == E_ACCESSDENIED) {
            fprintf(stderr, "        -> Hay chay CMD/PowerShell voi quyen Administrator.\n");
        } else if (hr == HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND)) {
            fprintf(stderr, "        -> Hay nap driver truoc bang lenh: fltmc load RansomAgent\n");
        }
        IrpLogger_Shutdown();
        DeleteFileW(csvPath);
        SetEvent(g_hCleanupDoneEvent);
        CloseHandle(g_hStopEvent);
        CloseHandle(g_hCleanupDoneEvent);
        return 1;
    }

    DWORD drvStatus = 0;
    hr = DriverListener_QueryStatus(&drvStatus);
    if (FAILED(hr) || drvStatus != 1) {
        fprintf(stderr, "[ERROR] CMD_QUERY_STATUS that bai (hr=0x%08lX, status=%lu).\n",
                (unsigned long)hr, drvStatus);
        DriverListener_Disconnect();
        IrpLogger_Shutdown();
        DeleteFileW(csvPath);
        SetEvent(g_hCleanupDoneEvent);
        CloseHandle(g_hStopEvent);
        CloseHandle(g_hCleanupDoneEvent);
        return 1;
    }

    hr = DriverListener_Start(OnKernelIrpRecord, NULL);
    if (FAILED(hr)) {
        fprintf(stderr, "[ERROR] Khoi chay listener that bai (hr=0x%08lX).\n", (unsigned long)hr);
        DriverListener_Disconnect();
        IrpLogger_Shutdown();
        DeleteFileW(csvPath);
        SetEvent(g_hCleanupDoneEvent);
        CloseHandle(g_hStopEvent);
        CloseHandle(g_hCleanupDoneEvent);
        return 1;
    }

    wprintf(L"[+] Ket noi thanh cong \\RansomAgentPort (Driver status = %lu)\n", drvStatus);
    wprintf(L"[+] Dang ghi log vao: %ls\n", csvPath);
    printf("[*] Nhan Ctrl+C de dung va luu file...\n");

    WaitForSingleObject(g_hStopEvent, INFINITE);

    printf("\n[*] Dang dung listener va xa du lieu xuong CSV...\n");
    DriverListener_Disconnect();
    IrpLogger_Shutdown();

    IRP_LOGGER_STATS stats;
    IrpLogger_GetStats(&stats);
    printf("[DONE] RowsWritten=%lld | TotalPushed=%lld | Dropped=%lld | WriteErrors=%lld\n",
           stats.RowsWritten,
           stats.TotalPushed,
           stats.DroppedFull,
           stats.WriteErrors);

    SetEvent(g_hCleanupDoneEvent);
    CloseHandle(g_hStopEvent);
    CloseHandle(g_hCleanupDoneEvent);
    return 0;
}
