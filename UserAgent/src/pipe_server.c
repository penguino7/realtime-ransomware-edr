#include "pipe_server.h"

#include <stddef.h>
#include <stdio.h>

#define PIPE_SLOW_WRITE_MS 2000
#define PIPE_HEARTBEAT_MS 1000

typedef struct _PIPE_FRAME {
    PIPE_FRAME_HEADER Header;
    IRP_RECORD Records[PIPE_BATCH_SIZE];
} PIPE_FRAME;

C_ASSERT(sizeof(PIPE_FRAME_HEADER) == 20);
C_ASSERT(sizeof(IRP_RECORD) == 1069);
C_ASSERT(offsetof(PIPE_FRAME, Records) == sizeof(PIPE_FRAME_HEADER));

struct _PIPE_SERVER {
    EVENT_QUEUE *Queue;
    HANDLE Pipe;
    HANDLE Stop;
    HANDLE Ready;
    HANDLE Thread;
    PIPE_FRAME Frame;
    PIPE_SERVER_STATS Stats;
    HRESULT Result;
};

static HANDLE CreateLocalPipe(void)
{
    // Chỉ tài khoản chạy agent được mở pipe.
    union {
        TOKEN_USER Info;
        BYTE Buffer[sizeof(TOKEN_USER) + SECURITY_MAX_SID_SIZE];
    } token;
    union {
        ACL Acl;
        BYTE Buffer[sizeof(ACL) + sizeof(ACCESS_ALLOWED_ACE) + SECURITY_MAX_SID_SIZE];
    } access;
    DWORD bytes;
    SECURITY_DESCRIPTOR descriptor;
    SECURITY_ATTRIBUTES attributes = { sizeof(attributes), &descriptor, FALSE };
    if (!GetTokenInformation(GetCurrentProcessToken(), TokenUser, &token, sizeof(token), &bytes) ||
        !InitializeAcl(&access.Acl, sizeof(access), ACL_REVISION) ||
        !AddAccessAllowedAce(&access.Acl, ACL_REVISION, FILE_GENERIC_READ, token.Info.User.Sid) ||
        !InitializeSecurityDescriptor(&descriptor, SECURITY_DESCRIPTOR_REVISION) ||
        !SetSecurityDescriptorDacl(&descriptor, TRUE, &access.Acl, FALSE)) {
        return INVALID_HANDLE_VALUE;
    }

    return CreateNamedPipeW(AGENT_PIPE_NAME,
        PIPE_ACCESS_OUTBOUND | FILE_FLAG_OVERLAPPED | FILE_FLAG_FIRST_PIPE_INSTANCE,
        PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
        1, sizeof(PIPE_FRAME) * 4, 0, 0, &attributes);
}

// Mỗi lần chỉ có một thao tác I/O trên pipe.
static DWORD WaitForIo(PIPE_SERVER *s, OVERLAPPED *ov, DWORD slowMs, DWORD *bytes)
{
    HANDLE events[] = { s->Stop, s->Ready };
    DWORD wait = WaitForMultipleObjects(ARRAYSIZE(events), events, FALSE, slowMs);
    if (wait == WAIT_TIMEOUT) {
        // Client đọc chậm. Giữ nguyên lần ghi, vẫn cho phép Ctrl+C.
        s->Stats.SlowWrites++;
        wait = WaitForMultipleObjects(ARRAYSIZE(events), events, FALSE, INFINITE);
    }
    if (wait == WAIT_OBJECT_0 + 1) {
        return GetOverlappedResult(s->Pipe, ov, bytes, FALSE) ? ERROR_SUCCESS : GetLastError();
    }

    DWORD error = wait == WAIT_FAILED ? GetLastError() : ERROR_OPERATION_ABORTED;
    // Chờ kết thúc trước khi dùng lại OVERLAPPED và bộ đệm.
    CancelIoEx(s->Pipe, ov);
    if (GetOverlappedResult(s->Pipe, ov, bytes, TRUE)) return ERROR_SUCCESS;
    return error;
}

static DWORD AcceptClient(PIPE_SERVER *s)
{
    OVERLAPPED ov = { 0 };
    ov.hEvent = s->Ready;
    ResetEvent(s->Ready);
    if (ConnectNamedPipe(s->Pipe, &ov)) return ERROR_SUCCESS;
    DWORD error = GetLastError();
    if (error == ERROR_PIPE_CONNECTED) return ERROR_SUCCESS;
    if (error != ERROR_IO_PENDING) return error;
    DWORD bytes;
    return WaitForIo(s, &ov, INFINITE, &bytes);
}

static DWORD WriteFrame(PIPE_SERVER *s, ULONG count)
{
    EVENT_QUEUE_STATS queueStats;
    EventQueue_GetStats(s->Queue, &queueStats);
    s->Frame.Header.Count = count;
    s->Frame.Header.Dropped = queueStats.DroppedFull + queueStats.DroppedInvalid +
                              s->Stats.Skipped + s->Stats.Failed;

    DWORD length = (DWORD)(sizeof(PIPE_FRAME_HEADER) + count * sizeof(IRP_RECORD));
    DWORD written = 0;
    OVERLAPPED ov = { 0 };
    ov.hEvent = s->Ready;
    ResetEvent(s->Ready);
    if (!WriteFile(s->Pipe, &s->Frame, length, &written, &ov)) {
        DWORD error = GetLastError();
        if (error != ERROR_IO_PENDING) return error;
        error = WaitForIo(s, &ov, PIPE_SLOW_WRITE_MS, &written);
        if (error) return error;
    }
    return written == length ? ERROR_SUCCESS : ERROR_WRITE_FAULT;
}

static BOOL ClientDisconnected(DWORD error)
{
    return error == ERROR_NO_DATA || error == ERROR_BROKEN_PIPE ||
           error == ERROR_PIPE_NOT_CONNECTED;
}

static DWORD StreamEvents(PIPE_SERVER *s)
{
    s->Stats.Connections++;
    s->Stats.Skipped += EventQueue_DiscardPending(s->Queue);
    wprintf(L"[+] Client #%lu da ket noi.\n", s->Stats.Connections);
    DWORD error = WriteFrame(s, 0);
    while (!error && WaitForSingleObject(s->Stop, 0) == WAIT_TIMEOUT) {
        ULONG count;
        HRESULT hr = EventQueue_PopBatch(s->Queue, s->Frame.Records,
                                         PIPE_BATCH_SIZE, PIPE_HEARTBEAT_MS, &count);
        if (hr == S_FALSE) break;
        if (FAILED(hr)) return HRESULT_CODE(hr);
        error = WriteFrame(s, count);
        if (error) s->Stats.Failed += count;
        else s->Stats.Sent += count;
    }
    return error;
}

static HRESULT ServeClients(PIPE_SERVER *s)
{
    while (WaitForSingleObject(s->Stop, 0) == WAIT_TIMEOUT) {
        wprintf(L"[*] Cho client tai %ls\n", AGENT_PIPE_NAME);
        DWORD error = AcceptClient(s);
        if (!error) error = StreamEvents(s);
        if (!error || error == ERROR_OPERATION_ABORTED) break;
        if (!ClientDisconnected(error)) return HRESULT_FROM_WIN32(error);

        wprintf(L"[-] Mat ket noi client (err=%lu).\n", error);
        if (!DisconnectNamedPipe(s->Pipe)) {
            error = GetLastError();
            if (error != ERROR_PIPE_NOT_CONNECTED) return HRESULT_FROM_WIN32(error);
        }
    }
    return S_OK;
}

static DWORD WINAPI PipeThread(LPVOID context)
{
    PIPE_SERVER *s = context;
    s->Result = ServeClients(s);
    return FAILED(s->Result) ? 1 : 0;
}

static void DestroyServer(PIPE_SERVER *s)
{
    if (s->Thread) CloseHandle(s->Thread);
    if (s->Ready) CloseHandle(s->Ready);
    if (s->Stop) CloseHandle(s->Stop);
    if (s->Pipe != INVALID_HANDLE_VALUE) CloseHandle(s->Pipe);
    HeapFree(GetProcessHeap(), 0, s);
}

HRESULT PipeServer_Start(EVENT_QUEUE *queue, PIPE_SERVER **outServer)
{
    if (!outServer) return E_POINTER;
    *outServer = NULL;
    if (!queue) return E_INVALIDARG;
    PIPE_SERVER *s = HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(*s));
    if (!s) return E_OUTOFMEMORY;
    s->Queue = queue;
    PIPE_FRAME_HEADER header = {
        {'R', 'A', 'G', 'T'}, EventQueue_Version(queue), sizeof(IRP_RECORD), 0, 0
    };
    s->Frame.Header = header;
    s->Pipe = CreateLocalPipe();
    if (s->Pipe == INVALID_HANDLE_VALUE) goto fail;
    s->Stop = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!s->Stop) goto fail;
    s->Ready = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!s->Ready) goto fail;
    s->Thread = CreateThread(NULL, 0, PipeThread, s, 0, NULL);
    if (!s->Thread) goto fail;
    *outServer = s;
    return S_OK;

fail:
    {
        HRESULT hr = HRESULT_FROM_WIN32(GetLastError());
        DestroyServer(s);
        return hr;
    }
}

BOOL PipeServer_IsRunning(const PIPE_SERVER *s)
{
    return WaitForSingleObject(s->Thread, 0) == WAIT_TIMEOUT;
}

HRESULT PipeServer_Finish(PIPE_SERVER *s, PIPE_SERVER_STATS *stats)
{
    SetEvent(s->Stop);
    WaitForSingleObject(s->Thread, INFINITE);
    *stats = s->Stats;
    HRESULT hr = s->Result;
    DestroyServer(s);
    return hr;
}
