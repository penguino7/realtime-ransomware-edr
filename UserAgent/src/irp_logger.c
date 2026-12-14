#include "irp_logger.h"

#include <stdio.h>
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

struct _IRP_LOGGER {
    EVENT_QUEUE *Queue;
    HANDLE Thread;
    FILE *File;
    BOOLEAN HasBaseTimestamp;
    LONGLONG BaseTimestamp;
    PROC_NAME_ENTRY Cache[LOGGER_PROC_CACHE_SIZE];
    IRP_RECORD Batch[LOGGER_BATCH_SIZE];
    IRP_LOGGER_STATS Stats;
};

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
    _Inout_ IRP_LOGGER *logger,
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
    if (logger->Cache[idx].Valid && logger->Cache[idx].Pid == Pid) {
        strncpy_s(OutUtf8, OutCap, logger->Cache[idx].NameUtf8, _TRUNCATE);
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
    if (strcmp(resolved, "unknown") != 0) {
        logger->Cache[idx].Pid = Pid;
        logger->Cache[idx].Valid = TRUE;
        strncpy_s(logger->Cache[idx].NameUtf8, LOGGER_PROC_NAME_CAP, resolved, _TRUNCATE);
    }

    strncpy_s(OutUtf8, OutCap, resolved, _TRUNCATE);
}

static void WriteRecordRow(_Inout_ IRP_LOGGER *logger, _In_ const IRP_RECORD *Rec)
{
    if (!logger->HasBaseTimestamp) {
        logger->BaseTimestamp = Rec->Timestamp.QuadPart;
        logger->HasBaseTimestamp = TRUE;
    }

    double relSec = (double)(Rec->Timestamp.QuadPart - logger->BaseTimestamp) / 10000000.0;
    const char *opStr = OperationToStr(Rec->OperationType);

    char procUtf8[LOGGER_PROC_NAME_CAP];
    char pathUtf8[MAX_PATH_CHARS * 4];
    char newPathUtf8[MAX_PATH_CHARS * 4];

    ResolveProcessNameUtf8(logger, Rec->ProcessId, procUtf8, sizeof(procUtf8));
    SafeWideToUtf8(Rec->FilePath, MAX_PATH_CHARS, pathUtf8, sizeof(pathUtf8));
    SafeWideToUtf8(Rec->NewFilePath, MAX_PATH_CHARS, newPathUtf8, sizeof(newPathUtf8));

    int n = fprintf(
        logger->File,
        "%lld,%.6f,%lu,%lu,",
        Rec->Timestamp.QuadPart,
        relSec,
        Rec->ProcessId,
        Rec->GroupId);

    if (n < 0) {
        logger->Stats.WriteErrors++;
        return;
    }

    WriteCsvEscapedField(logger->File, procUtf8);
    fprintf(
        logger->File,
        ",%s,%.6f,%lld,",
        opStr,
        (double)Rec->ShannonEntropy,
        Rec->DataLength.QuadPart);
    WriteCsvEscapedField(logger->File, pathUtf8);
    fputc(',', logger->File);
    WriteCsvEscapedField(logger->File, newPathUtf8);
    fputc('\n', logger->File);

    if (ferror(logger->File)) {
        clearerr(logger->File);
        logger->Stats.WriteErrors++;
        return;
    }

    logger->Stats.RowsWritten++;
}

static DWORD WINAPI LoggerWriterThreadProc(LPVOID param)
{
    IRP_LOGGER *logger = param;
    ULONGLONG lastFlush = GetTickCount64();
    for (;;) {
        ULONG count;
        HRESULT hr = EventQueue_PopBatch(logger->Queue, logger->Batch, LOGGER_BATCH_SIZE, 500, &count);
        if (hr == S_FALSE) break;
        if (FAILED(hr)) {
            logger->Stats.WriteErrors++;
            return 1;
        }
        for (ULONG i = 0; i < count; ++i) {
            WriteRecordRow(logger, &logger->Batch[i]);
        }

        ULONGLONG now = GetTickCount64();
        if (now - lastFlush >= 1000) {
            if (fflush(logger->File) != 0) logger->Stats.WriteErrors++;
            lastFlush = now;
        }
    }
    return 0;
}

HRESULT IrpLogger_Start(EVENT_QUEUE *queue, const WCHAR *csvFilePath, IRP_LOGGER **outLogger)
{
    if (!outLogger) return E_POINTER;
    *outLogger = NULL;
    if (!queue || !csvFilePath || !*csvFilePath) return E_INVALIDARG;

    IRP_LOGGER *logger = HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(*logger));
    if (!logger) return E_OUTOFMEMORY;
    logger->Queue = queue;

    HRESULT hr = HRESULT_FROM_WIN32(ERROR_OPEN_FAILED);
    if (_wfopen_s(&logger->File, csvFilePath, L"wb") != 0) goto fail;

    setvbuf(logger->File, NULL, _IOFBF, LOGGER_FILE_BUF_BYTES);
    if (fputs("timestamp_raw,timestamp_sec,pid,gid,process_name,operation,entropy,data_length,file_path,new_file_path\n",
              logger->File) == EOF || fflush(logger->File) != 0) {
        hr = HRESULT_FROM_WIN32(ERROR_WRITE_FAULT);
        goto fail;
    }

    logger->Thread = CreateThread(NULL, 0, LoggerWriterThreadProc, logger, 0, NULL);
    if (!logger->Thread) {
        hr = HRESULT_FROM_WIN32(GetLastError());
        goto fail;
    }
    *outLogger = logger;
    return S_OK;

fail:
    if (logger->File) fclose(logger->File);
    HeapFree(GetProcessHeap(), 0, logger);
    return hr;
}

BOOL IrpLogger_IsRunning(const IRP_LOGGER *logger)
{
    return WaitForSingleObject(logger->Thread, 0) == WAIT_TIMEOUT;
}

void IrpLogger_Finish(IRP_LOGGER *logger, IRP_LOGGER_STATS *stats)
{
    WaitForSingleObject(logger->Thread, INFINITE);
    CloseHandle(logger->Thread);
    if (fclose(logger->File) != 0) logger->Stats.WriteErrors++;
    *stats = logger->Stats;
    HeapFree(GetProcessHeap(), 0, logger);
}
