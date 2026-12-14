#include "driver_listener.h"

#include <stddef.h>
#include <stdlib.h>

#pragma pack(push, 1)
typedef struct _DRIVER_MESSAGE {
    FILTER_MESSAGE_HEADER Header;
    IRP_RECORD Record;
} DRIVER_MESSAGE, *PDRIVER_MESSAGE;
#pragma pack(pop)

/* Bảo đảm FilterGetMessage ghi Record ngay sau FILTER_MESSAGE_HEADER (không lệch byte). */
C_ASSERT(sizeof(FILTER_MESSAGE_HEADER) == 16);
C_ASSERT(offsetof(DRIVER_MESSAGE, Record) == sizeof(FILTER_MESSAGE_HEADER));

static HANDLE g_hPort = NULL;
static HANDLE g_hListenerThread = NULL;
static HANDLE g_hStopEvent = NULL;

static PFN_IRP_RECORD_CALLBACK g_callback = NULL;
static void *g_callbackContext = NULL;

static CRITICAL_SECTION g_stateLock;
static INIT_ONCE g_lockInitOnce = INIT_ONCE_STATIC_INIT;

static volatile LONG64 g_messagesReceived = 0;
static volatile LONG64 g_messageErrors = 0;
static volatile LONG64 g_commandsSent = 0;
static volatile LONG g_running = 0;
static HRESULT g_lastError = S_OK;

static BOOL CALLBACK InitStateLockOnce(
    _Inout_ PINIT_ONCE InitOnce,
    _Inout_opt_ PVOID Parameter,
    _Outptr_opt_result_maybenull_ PVOID *Context)
{
    (void)InitOnce;
    (void)Parameter;
    if (Context) *Context = NULL;
    InitializeCriticalSection(&g_stateLock);
    return TRUE;
}

static void EnsureStateLock(void)
{
    InitOnceExecuteOnce(&g_lockInitOnce, InitStateLockOnce, NULL, NULL);
}

static void DispatchIrpRecord(_In_ const DRIVER_MESSAGE *Msg)
{
    PFN_IRP_RECORD_CALLBACK cb = g_callback;
    void *ctx = g_callbackContext;

    InterlockedIncrement64(&g_messagesReceived);
    if (cb != NULL) {
        cb(&Msg->Record, ctx);
    }
}

static DWORD WINAPI ListenerThreadProc(_In_ LPVOID Param)
{
    HANDLE hPort = (HANDLE)Param;
    HANDLE hOvEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    PDRIVER_MESSAGE msg = (PDRIVER_MESSAGE)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(DRIVER_MESSAGE));

    if (hOvEvent == NULL || msg == NULL) {
        HRESULT allocErr = HRESULT_FROM_WIN32(GetLastError());
        if (SUCCEEDED(allocErr)) allocErr = E_OUTOFMEMORY;
        g_lastError = allocErr;
        InterlockedIncrement64(&g_messageErrors);
        if (hOvEvent != NULL) CloseHandle(hOvEvent);
        if (msg != NULL) HeapFree(GetProcessHeap(), 0, msg);
        InterlockedExchange(&g_running, 0);
        return 1;
    }

    for (;;) {
        if (WaitForSingleObject(g_hStopEvent, 0) == WAIT_OBJECT_0) {
            break;
        }

        ResetEvent(hOvEvent);
        OVERLAPPED ov;
        ZeroMemory(&ov, sizeof(ov));
        ov.hEvent = hOvEvent;

        HRESULT hr = FilterGetMessage(hPort, &msg->Header, (DWORD)sizeof(DRIVER_MESSAGE), &ov);
        if (hr == HRESULT_FROM_WIN32(ERROR_IO_PENDING)) {
            HANDLE waitHandles[2] = { g_hStopEvent, hOvEvent };
            DWORD wait = WaitForMultipleObjects(2, waitHandles, FALSE, INFINITE);
            if (wait != WAIT_OBJECT_0 + 1) {
                if (wait != WAIT_OBJECT_0) {
                    g_lastError = HRESULT_FROM_WIN32(GetLastError());
                    InterlockedIncrement64(&g_messageErrors);
                }
                // Chờ hủy xong trước khi giải phóng bộ đệm.
                CancelIoEx(hPort, &ov);
                DWORD ignored;
                (void)GetOverlappedResult(hPort, &ov, &ignored, TRUE);
                break;
            }
        } else if (hr != S_OK) {
            g_lastError = hr;
            InterlockedIncrement64(&g_messageErrors);
            break;
        }

        // Kiểm tra cả trường hợp nhận xong ngay lập tức.
        DWORD bytesTransferred = 0;
        if (!GetOverlappedResult(hPort, &ov, &bytesTransferred, FALSE)) {
            DWORD winErr = GetLastError();
            g_lastError = HRESULT_FROM_WIN32(winErr);
            if (winErr != ERROR_OPERATION_ABORTED) {
                InterlockedIncrement64(&g_messageErrors);
            }
            break;
        }

        if (bytesTransferred != sizeof(*msg)) {
            g_lastError = HRESULT_FROM_WIN32(ERROR_INVALID_DATA);
            InterlockedIncrement64(&g_messageErrors);
            break;
        }
        DispatchIrpRecord(msg);
    }

    HeapFree(GetProcessHeap(), 0, msg);
    CloseHandle(hOvEvent);
    InterlockedExchange(&g_running, 0);
    return 0;
}

HRESULT DriverListener_Connect(void)
{
    EnsureStateLock();
    EnterCriticalSection(&g_stateLock);

    if (g_hPort != NULL) {
        LeaveCriticalSection(&g_stateLock);
        return S_OK;
    }

    HANDLE hPort = NULL;
    /* dwOptions = 0 để mở Port ở chế độ Overlapped/Async (cho phép CancelIoEx) */
    HRESULT hr = FilterConnectCommunicationPort(
        RANSOM_PORT_NAME,
        0,
        NULL,
        0,
        NULL,
        &hPort);

    if (SUCCEEDED(hr) && hPort != NULL && hPort != INVALID_HANDLE_VALUE) {
        g_hPort = hPort;
        g_lastError = S_OK;
        hr = S_OK;
    } else {
        if (SUCCEEDED(hr)) {
            hr = E_HANDLE;
        }
        g_lastError = hr;
    }

    LeaveCriticalSection(&g_stateLock);
    return hr;
}

HRESULT DriverListener_Start(
    _In_ PFN_IRP_RECORD_CALLBACK Callback,
    _In_opt_ void *Context)
{
    if (Callback == NULL) {
        return E_INVALIDARG;
    }

    EnsureStateLock();
    EnterCriticalSection(&g_stateLock);

    if (g_hPort == NULL) {
        LeaveCriticalSection(&g_stateLock);
        return HRESULT_FROM_WIN32(ERROR_NOT_CONNECTED);
    }
    if (g_hListenerThread != NULL) {
        LeaveCriticalSection(&g_stateLock);
        return HRESULT_FROM_WIN32(ERROR_ALREADY_EXISTS);
    }

    HANDLE hStop = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (hStop == NULL) {
        HRESULT hr = HRESULT_FROM_WIN32(GetLastError());
        g_lastError = hr;
        LeaveCriticalSection(&g_stateLock);
        return hr;
    }

    g_callback = Callback;
    g_callbackContext = Context;
    g_hStopEvent = hStop;
    InterlockedExchange64(&g_messagesReceived, 0);
    InterlockedExchange64(&g_messageErrors, 0);
    InterlockedExchange(&g_running, 1);

    HANDLE hThread = CreateThread(NULL, 0, ListenerThreadProc, (LPVOID)g_hPort, 0, NULL);
    if (hThread == NULL) {
        HRESULT hr = HRESULT_FROM_WIN32(GetLastError());
        InterlockedExchange(&g_running, 0);
        CloseHandle(g_hStopEvent);
        g_hStopEvent = NULL;
        g_callback = NULL;
        g_callbackContext = NULL;
        g_lastError = hr;
        LeaveCriticalSection(&g_stateLock);
        return hr;
    }

    g_hListenerThread = hThread;
    LeaveCriticalSection(&g_stateLock);
    return S_OK;
}

void DriverListener_Stop(void)
{
    EnsureStateLock();
    EnterCriticalSection(&g_stateLock);

    HANDLE hStop = g_hStopEvent;
    HANDLE hThread = g_hListenerThread;
    LeaveCriticalSection(&g_stateLock);

    if (hStop != NULL) {
        SetEvent(hStop);
    }
    if (hThread != NULL) {
        WaitForSingleObject(hThread, INFINITE);
    }

    EnterCriticalSection(&g_stateLock);
    if (g_hListenerThread != NULL) {
        CloseHandle(g_hListenerThread);
        g_hListenerThread = NULL;
    }
    if (g_hStopEvent != NULL) {
        CloseHandle(g_hStopEvent);
        g_hStopEvent = NULL;
    }
    g_callback = NULL;
    g_callbackContext = NULL;
    InterlockedExchange(&g_running, 0);
    LeaveCriticalSection(&g_stateLock);
}

void DriverListener_Disconnect(void)
{
    DriverListener_Stop();

    EnsureStateLock();
    EnterCriticalSection(&g_stateLock);
    if (g_hPort != NULL) {
        CloseHandle(g_hPort);
        g_hPort = NULL;
    }
    LeaveCriticalSection(&g_stateLock);
}

HRESULT DriverListener_SendCommand(
    _In_ const COMMAND_RECORD *Command,
    _Out_writes_bytes_opt_(OutBufferSize) void *OutBuffer,
    _In_ DWORD OutBufferSize,
    _Out_opt_ DWORD *BytesReturned)
{
    if (Command == NULL) {
        return E_INVALIDARG;
    }
    if (BytesReturned != NULL) {
        *BytesReturned = 0;
    }

    EnsureStateLock();
    EnterCriticalSection(&g_stateLock);

    if (g_hPort == NULL) {
        LeaveCriticalSection(&g_stateLock);
        return HRESULT_FROM_WIN32(ERROR_NOT_CONNECTED);
    }

    DWORD bytes = 0;
    HRESULT hr = FilterSendMessage(
        g_hPort,
        (LPVOID)Command,
        (DWORD)sizeof(COMMAND_RECORD),
        OutBuffer,
        OutBufferSize,
        &bytes);

    if (SUCCEEDED(hr)) {
        InterlockedIncrement64(&g_commandsSent);
    } else {
        g_lastError = hr;
    }

    if (BytesReturned != NULL) {
        *BytesReturned = bytes;
    }

    LeaveCriticalSection(&g_stateLock);
    return hr;
}

HRESULT DriverListener_EnableLifecycle(USHORT *version)
{
    if (!version) return E_POINTER;
    *version = 0;
    COMMAND_RECORD cmd = { CMD_ENABLE_LIFECYCLE, 0 };
    ULONG reply = 0;
    DWORD bytes = 0;
    HRESULT hr = DriverListener_SendCommand(&cmd, &reply, sizeof(reply), &bytes);
    if (FAILED(hr)) return hr;
    if (hr != S_OK || bytes != sizeof(reply) || reply != RANSOM_PROTOCOL_LIFECYCLE)
        return HRESULT_FROM_WIN32(ERROR_INVALID_DATA);

    *version = (USHORT)reply;
    return S_OK;
}

HRESULT DriverListener_QueryStatus(_Out_ DWORD *OutDriverStatus)
{
    if (OutDriverStatus == NULL) {
        return E_INVALIDARG;
    }
    *OutDriverStatus = 0;

    COMMAND_RECORD cmd;
    cmd.CommandType = CMD_QUERY_STATUS;
    cmd.TargetGroupId = 0;

    DWORD bytesReturned = 0;
    HRESULT hr = DriverListener_SendCommand(&cmd, OutDriverStatus, sizeof(DWORD), &bytesReturned);
    if (FAILED(hr)) {
        return hr;
    }
    if (bytesReturned < sizeof(DWORD)) {
        return HRESULT_FROM_WIN32(ERROR_INVALID_DATA);
    }
    return S_OK;
}

HRESULT DriverListener_BlockGid(_In_ ULONG GroupId)
{
    COMMAND_RECORD cmd;
    cmd.CommandType = CMD_BLOCK_GID;
    cmd.TargetGroupId = GroupId;
    return DriverListener_SendCommand(&cmd, NULL, 0, NULL);
}

HRESULT DriverListener_UnblockGid(_In_ ULONG GroupId)
{
    COMMAND_RECORD cmd;
    cmd.CommandType = CMD_UNBLOCK_GID;
    cmd.TargetGroupId = GroupId;
    return DriverListener_SendCommand(&cmd, NULL, 0, NULL);
}

void DriverListener_GetStats(_Out_ PDRIVER_LISTENER_STATS OutStats)
{
    if (OutStats == NULL) {
        return;
    }

    EnsureStateLock();
    EnterCriticalSection(&g_stateLock);
    OutStats->MessagesReceived = InterlockedCompareExchange64(&g_messagesReceived, 0, 0);
    OutStats->MessageErrors = InterlockedCompareExchange64(&g_messageErrors, 0, 0);
    OutStats->CommandsSent = InterlockedCompareExchange64(&g_commandsSent, 0, 0);
    OutStats->LastError = g_lastError;
    OutStats->Connected = (g_hPort != NULL) ? TRUE : FALSE;
    OutStats->Running = (InterlockedCompareExchange(&g_running, 0, 0) != 0) ? TRUE : FALSE;
    LeaveCriticalSection(&g_stateLock);
}

BOOLEAN DriverListener_IsRunning(void)
{
    return (InterlockedCompareExchange(&g_running, 0, 0) != 0) ? TRUE : FALSE;
}
