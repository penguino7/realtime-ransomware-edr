#include "irp_logger.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define LOGGER_BATCH_SIZE      256
#define LOGGER_FILE_BUF_BYTES  (64 * 1024)
#define LOGGER_PROC_CACHE_SIZE 1024
#define LOGGER_PROC_NAME_CAP   64

typedef struct _PROC_NAME_ENTRY {
    ULONG Pid;
    BOOLEAN Valid;
    char NameUtf8[LOGGER_PROC_NAME_CAP];
} PROC_NAME_ENTRY;

static PIRP_RECORD g_ringBuffer = NULL;
static LONG g_ringHead = 0;
static LONG g_ringTail = 0;
static LONG g_ringCount = 0;

static CRITICAL_SECTION g_ringLock;
static CONDITION_VARIABLE g_ringNotEmpty;
static INIT_ONCE g_lockOnce = INIT_ONCE_STATIC_INIT;

static FILE *g_csvFile = NULL;
static HANDLE g_writerThread = NULL;
static BOOLEAN g_initialized = FALSE;
static BOOLEAN g_stopRequested = FALSE;
static BOOLEAN g_verbose = FALSE;

static BOOLEAN g_hasBaseTimestamp = FALSE;
static LONGLONG g_baseTimestamp = 0;

static PROC_NAME_ENTRY *g_procCache = NULL;

/* Thống kê bộ đếm */
static volatile LONG64 g_totalPushed = 0;
static volatile LONG64 g_rowsWritten = 0;
static volatile LONG64 g_droppedFull = 0;
static volatile LONG64 g_writeErrors = 0;
static volatile LONG64 g_countCreate = 0;
static volatile LONG64 g_countWrite = 0;
static volatile LONG64 g_countRename = 0;
static volatile LONG64 g_countDelete = 0;
static volatile LONG64 g_countRead = 0;
static volatile LONG64 g_countOther = 0;

static BOOL CALLBACK InitRingSyncOnce(
    _Inout_ PINIT_ONCE InitOnce,
    _Inout_opt_ PVOID Parameter,
    _Outptr_opt_result_maybenull_ PVOID *Context)
{
    (void)InitOnce;
    (void)Parameter;
    if (Context) *Context = NULL;
    InitializeCriticalSection(&g_ringLock);
    InitializeConditionVariable(&g_ringNotEmpty);
    return TRUE;
}

static void EnsureRingSync(void)
{
    InitOnceExecuteOnce(&g_lockOnce, InitRingSyncOnce, NULL, NULL);
}

static const char *OperationToStr(_In_ UCHAR Op)
{
    switch (Op) {
        case OP_CREATE: return "CREATE";
        case OP_WRITE:  return "WRITE";
        case OP_RENAME: return "RENAME";
        case OP_DELETE: return "DELETE";
        case OP_READ:   return "READ";
        default:        return "UNKNOWN";
    }
}

static void SafeWideToUtf8(
    _In_reads_or_z_(MaxWideChars) const WCHAR *WideSrc,
    _In_ size_t MaxWideChars,
    _Out_writes_z_(Utf8Cap) char *Utf8Dst,
    _In_ size_t Utf8Cap)
{
    WCHAR safeBuf[MAX_PATH_CHARS];
    size_t copyChars = (MaxWideChars < MAX_PATH_CHARS) ? MaxWideChars : MAX_PATH_CHARS;

    if (Utf8Cap == 0) return;
    Utf8Dst[0] = '\0';
    if (WideSrc == NULL || copyChars == 0) return;

    wcsncpy_s(safeBuf, MAX_PATH_CHARS, WideSrc, copyChars - 1);
    safeBuf[copyChars - 1] = L'\0';

    if (safeBuf[0] == L'\0') {
        return;
    }

    int written = WideCharToMultiByte(
        CP_UTF8, 0, safeBuf, -1, Utf8Dst, (int)Utf8Cap, NULL, NULL);
    if (written <= 0) {
        Utf8Dst[0] = '\0';
    }
}

static void WriteCsvEscapedField(_Inout_ FILE *Fp, _In_z_ const char *Text)
{
    if (Text == NULL || Text[0] == '\0') {
        return;
    }

    BOOLEAN needsQuote = FALSE;
    for (const char *p = Text; *p != '\0'; p++) {
        if (*p == ',' || *p == '"' || *p == '\r' || *p == '\n') {
            needsQuote = TRUE;
            break;
        }
    }

    if (!needsQuote) {
        fputs(Text, Fp);
        return;
    }

    fputc('"', Fp);
    for (const char *p = Text; *p != '\0'; p++) {
        if (*p == '"') {
            fputc('"', Fp);
            fputc('"', Fp);
        } else {
            fputc(*p, Fp);
        }
    }
    fputc('"', Fp);
}

static void ResolveProcessNameUtf8(
    _In_ ULONG Pid,
    _Out_writes_z_(OutCap) char *OutUtf8,
    _In_ size_t OutCap)
{
    if (OutCap == 0) return;

    if (Pid == 0) {
        strncpy_s(OutUtf8, OutCap, "Idle", _TRUNCATE);
        return;
    }
    if (Pid == 4) {
        strncpy_s(OutUtf8, OutCap, "System", _TRUNCATE);
        return;
    }

    ULONG idx = Pid % LOGGER_PROC_CACHE_SIZE;
    if (g_procCache != NULL && g_procCache[idx].Valid && g_procCache[idx].Pid == Pid) {
        strncpy_s(OutUtf8, OutCap, g_procCache[idx].NameUtf8, _TRUNCATE);
        return;
    }

    char resolved[LOGGER_PROC_NAME_CAP];
    strncpy_s(resolved, sizeof(resolved), "unknown", _TRUNCATE);

    HANDLE hProc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, Pid);
    if (hProc != NULL) {
        WCHAR fullPath[MAX_PATH * 2];
        DWORD len = (DWORD)(sizeof(fullPath) / sizeof(fullPath[0]));
        if (QueryFullProcessImageNameW(hProc, 0, fullPath, &len) && len > 0) {
            const WCHAR *base = wcsrchr(fullPath, L'\\');
            const WCHAR *namePtr = (base != NULL) ? (base + 1) : fullPath;
            char utf8Tmp[LOGGER_PROC_NAME_CAP];
            SafeWideToUtf8(namePtr, wcslen(namePtr) + 1, utf8Tmp, sizeof(utf8Tmp));
            if (utf8Tmp[0] != '\0') {
                strncpy_s(resolved, sizeof(resolved), utf8Tmp, _TRUNCATE);
            }
        }
        CloseHandle(hProc);
    }

    /* Chỉ cache dài hạn nếu tra được tên thật (tránh giữ nhầm "unknown" khi PID xoay vòng) */
    if (g_procCache != NULL && strcmp(resolved, "unknown") != 0) {
        g_procCache[idx].Pid = Pid;
        g_procCache[idx].Valid = TRUE;
        strncpy_s(g_procCache[idx].NameUtf8, LOGGER_PROC_NAME_CAP, resolved, _TRUNCATE);
    }

    strncpy_s(OutUtf8, OutCap, resolved, _TRUNCATE);
}

static void WriteRecordRow(_In_ const IRP_RECORD *Rec)
{
    if (!g_hasBaseTimestamp) {
        g_baseTimestamp = Rec->Timestamp.QuadPart;
        g_hasBaseTimestamp = TRUE;
    }

    double relSec = (double)(Rec->Timestamp.QuadPart - g_baseTimestamp) / 10000000.0;
    const char *opStr = OperationToStr(Rec->OperationType);

    char procUtf8[LOGGER_PROC_NAME_CAP];
    char pathUtf8[MAX_PATH_CHARS * 4];
    char newPathUtf8[MAX_PATH_CHARS * 4];

    ResolveProcessNameUtf8(Rec->ProcessId, procUtf8, sizeof(procUtf8));
    SafeWideToUtf8(Rec->FilePath, MAX_PATH_CHARS, pathUtf8, sizeof(pathUtf8));
    SafeWideToUtf8(Rec->NewFilePath, MAX_PATH_CHARS, newPathUtf8, sizeof(newPathUtf8));

    int n = fprintf(
        g_csvFile,
        "%lld,%.6f,%lu,%lu,",
        Rec->Timestamp.QuadPart,
        relSec,
        Rec->ProcessId,
        Rec->GroupId);

    if (n < 0) {
        InterlockedIncrement64(&g_writeErrors);
        return;
    }

    WriteCsvEscapedField(g_csvFile, procUtf8);
    fprintf(
        g_csvFile,
        ",%s,%.6f,%lld,",
        opStr,
        (double)Rec->ShannonEntropy,
        Rec->DataLength.QuadPart);
    WriteCsvEscapedField(g_csvFile, pathUtf8);
    fputc(',', g_csvFile);
    WriteCsvEscapedField(g_csvFile, newPathUtf8);
    fputc('\n', g_csvFile);

    if (ferror(g_csvFile)) {
        clearerr(g_csvFile);
        InterlockedIncrement64(&g_writeErrors);
        return;
    }

    InterlockedIncrement64(&g_rowsWritten);

    if (g_verbose) {
        printf("[IRP] %-6s pid=%-5lu gid=%-3lu (%s) H=%6.3f len=%lld path=%s%s%s\n",
               opStr,
               Rec->ProcessId,
               Rec->GroupId,
               procUtf8,
               (double)Rec->ShannonEntropy,
               Rec->DataLength.QuadPart,
               pathUtf8,
               (newPathUtf8[0] != '\0') ? " -> " : "",
               newPathUtf8);
    }
}

static DWORD WINAPI LoggerWriterThreadProc(_In_ LPVOID Param)
{
    (void)Param;

    PIRP_RECORD batch = (PIRP_RECORD)HeapAlloc(
        GetProcessHeap(), 0, sizeof(IRP_RECORD) * LOGGER_BATCH_SIZE);
    if (batch == NULL) {
        InterlockedIncrement64(&g_writeErrors);
        return 1;
    }

    ULONGLONG lastFlushTick = GetTickCount64();

    for (;;) {
        LONG popped = 0;

        EnterCriticalSection(&g_ringLock);
        while (g_ringCount == 0 && !g_stopRequested) {
            /* Tỉnh dậy mỗi 500ms để fflush định kỳ ngay cả khi I/O yên ắng */
            SleepConditionVariableCS(&g_ringNotEmpty, &g_ringLock, 500);
            if (g_ringCount == 0 && !g_stopRequested) {
                ULONGLONG now = GetTickCount64();
                if (now - lastFlushTick >= 1000 && g_csvFile != NULL) {
                    LeaveCriticalSection(&g_ringLock);
                    fflush(g_csvFile);
                    lastFlushTick = now;
                    EnterCriticalSection(&g_ringLock);
                }
            }
        }

        while (g_ringCount > 0 && popped < LOGGER_BATCH_SIZE) {
            batch[popped++] = g_ringBuffer[g_ringHead];
            g_ringHead = (g_ringHead + 1) % IRP_LOGGER_RING_CAPACITY;
            g_ringCount--;
        }

        BOOLEAN shouldExit = (g_stopRequested && g_ringCount == 0 && popped == 0);
        LeaveCriticalSection(&g_ringLock);

        if (shouldExit) {
            break;
        }

        for (LONG i = 0; i < popped; i++) {
            WriteRecordRow(&batch[i]);
        }

        ULONGLONG now = GetTickCount64();
        if (now - lastFlushTick >= 1000 && g_csvFile != NULL) {
            fflush(g_csvFile);
            lastFlushTick = now;
        }
    }

    if (g_csvFile != NULL) {
        fflush(g_csvFile);
    }

    HeapFree(GetProcessHeap(), 0, batch);
    return 0;
}

HRESULT IrpLogger_Start(_In_z_ const WCHAR *CsvFilePath, _In_ BOOLEAN Verbose)
{
    if (CsvFilePath == NULL || CsvFilePath[0] == L'\0') {
        return E_INVALIDARG;
    }

    EnsureRingSync();
    EnterCriticalSection(&g_ringLock);

    if (g_initialized) {
        LeaveCriticalSection(&g_ringLock);
        return HRESULT_FROM_WIN32(ERROR_ALREADY_EXISTS);
    }

    /* Dùng "wb" chuẩn nhị phân để ghi đúng UTF-8 không BOM và newline '\n' gọn cho Pandas/C */
    FILE *fp = NULL;
    errno_t openErr = _wfopen_s(&fp, CsvFilePath, L"wb");
    if (openErr != 0 || fp == NULL) {
        LeaveCriticalSection(&g_ringLock);
        return HRESULT_FROM_WIN32(ERROR_OPEN_FAILED);
    }

    setvbuf(fp, NULL, _IOFBF, LOGGER_FILE_BUF_BYTES);
    fprintf(fp, "timestamp_raw,timestamp_sec,pid,gid,process_name,operation,entropy,data_length,file_path,new_file_path\n");
    fflush(fp);

    PIRP_RECORD ring = (PIRP_RECORD)HeapAlloc(
        GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(IRP_RECORD) * IRP_LOGGER_RING_CAPACITY);
    PROC_NAME_ENTRY *cache = (PROC_NAME_ENTRY *)HeapAlloc(
        GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(PROC_NAME_ENTRY) * LOGGER_PROC_CACHE_SIZE);

    if (ring == NULL || cache == NULL) {
        if (ring != NULL) HeapFree(GetProcessHeap(), 0, ring);
        if (cache != NULL) HeapFree(GetProcessHeap(), 0, cache);
        fclose(fp);
        LeaveCriticalSection(&g_ringLock);
        return E_OUTOFMEMORY;
    }

    g_ringBuffer = ring;
    g_procCache = cache;
    g_csvFile = fp;
    g_ringHead = 0;
    g_ringTail = 0;
    g_ringCount = 0;
    g_stopRequested = FALSE;
    g_verbose = Verbose;
    g_hasBaseTimestamp = FALSE;
    g_baseTimestamp = 0;

    InterlockedExchange64(&g_totalPushed, 0);
    InterlockedExchange64(&g_rowsWritten, 0);
    InterlockedExchange64(&g_droppedFull, 0);
    InterlockedExchange64(&g_writeErrors, 0);
    InterlockedExchange64(&g_countCreate, 0);
    InterlockedExchange64(&g_countWrite, 0);
    InterlockedExchange64(&g_countRename, 0);
    InterlockedExchange64(&g_countDelete, 0);
    InterlockedExchange64(&g_countRead, 0);
    InterlockedExchange64(&g_countOther, 0);

    g_initialized = TRUE;

    HANDLE hThread = CreateThread(NULL, 0, LoggerWriterThreadProc, NULL, 0, NULL);
    if (hThread == NULL) {
        HRESULT hr = HRESULT_FROM_WIN32(GetLastError());
        g_initialized = FALSE;
        HeapFree(GetProcessHeap(), 0, g_ringBuffer);
        HeapFree(GetProcessHeap(), 0, g_procCache);
        g_ringBuffer = NULL;
        g_procCache = NULL;
        fclose(g_csvFile);
        g_csvFile = NULL;
        LeaveCriticalSection(&g_ringLock);
        return hr;
    }

    g_writerThread = hThread;
    LeaveCriticalSection(&g_ringLock);
    return S_OK;
}

void IrpLogger_Push(_In_ const IRP_RECORD *Record)
{
    if (Record == NULL) {
        return;
    }

    EnsureRingSync();
    EnterCriticalSection(&g_ringLock);

    if (!g_initialized || g_stopRequested || g_ringBuffer == NULL) {
        LeaveCriticalSection(&g_ringLock);
        return;
    }

    InterlockedIncrement64(&g_totalPushed);

    switch (Record->OperationType) {
        case OP_CREATE: InterlockedIncrement64(&g_countCreate); break;
        case OP_WRITE:  InterlockedIncrement64(&g_countWrite);  break;
        case OP_RENAME: InterlockedIncrement64(&g_countRename); break;
        case OP_DELETE: InterlockedIncrement64(&g_countDelete); break;
        case OP_READ:   InterlockedIncrement64(&g_countRead);   break;
        default:        InterlockedIncrement64(&g_countOther);  break;
    }

    if (g_ringCount >= IRP_LOGGER_RING_CAPACITY) {
        InterlockedIncrement64(&g_droppedFull);
        LeaveCriticalSection(&g_ringLock);
        return;
    }

    g_ringBuffer[g_ringTail] = *Record;
    g_ringTail = (g_ringTail + 1) % IRP_LOGGER_RING_CAPACITY;
    g_ringCount++;

    WakeConditionVariable(&g_ringNotEmpty);
    LeaveCriticalSection(&g_ringLock);
}

void IrpLogger_Shutdown(void)
{
    EnsureRingSync();
    EnterCriticalSection(&g_ringLock);

    if (!g_initialized) {
        LeaveCriticalSection(&g_ringLock);
        return;
    }

    g_stopRequested = TRUE;
    HANDLE hThread = g_writerThread;
    WakeAllConditionVariable(&g_ringNotEmpty);
    LeaveCriticalSection(&g_ringLock);

    if (hThread != NULL) {
        WaitForSingleObject(hThread, INFINITE);
        CloseHandle(hThread);
    }

    EnterCriticalSection(&g_ringLock);
    g_writerThread = NULL;
    g_initialized = FALSE;
    g_stopRequested = FALSE;

    if (g_csvFile != NULL) {
        fflush(g_csvFile);
        fclose(g_csvFile);
        g_csvFile = NULL;
    }
    if (g_ringBuffer != NULL) {
        HeapFree(GetProcessHeap(), 0, g_ringBuffer);
        g_ringBuffer = NULL;
    }
    if (g_procCache != NULL) {
        HeapFree(GetProcessHeap(), 0, g_procCache);
        g_procCache = NULL;
    }
    g_ringHead = 0;
    g_ringTail = 0;
    g_ringCount = 0;
    LeaveCriticalSection(&g_ringLock);
}

void IrpLogger_GetStats(_Out_ PIRP_LOGGER_STATS OutStats)
{
    if (OutStats == NULL) {
        return;
    }

    EnsureRingSync();
    EnterCriticalSection(&g_ringLock);
    OutStats->TotalPushed = InterlockedCompareExchange64(&g_totalPushed, 0, 0);
    OutStats->RowsWritten = InterlockedCompareExchange64(&g_rowsWritten, 0, 0);
    OutStats->DroppedFull = InterlockedCompareExchange64(&g_droppedFull, 0, 0);
    OutStats->WriteErrors = InterlockedCompareExchange64(&g_writeErrors, 0, 0);
    OutStats->CountCreate = InterlockedCompareExchange64(&g_countCreate, 0, 0);
    OutStats->CountWrite = InterlockedCompareExchange64(&g_countWrite, 0, 0);
    OutStats->CountRename = InterlockedCompareExchange64(&g_countRename, 0, 0);
    OutStats->CountDelete = InterlockedCompareExchange64(&g_countDelete, 0, 0);
    OutStats->CountRead = InterlockedCompareExchange64(&g_countRead, 0, 0);
    OutStats->CountOther = InterlockedCompareExchange64(&g_countOther, 0, 0);
    OutStats->CurrentQueued = g_ringCount;
    LeaveCriticalSection(&g_ringLock);
}
