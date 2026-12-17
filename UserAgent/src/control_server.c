#include "control_server.h"

#include <stdio.h>
#include <string.h>

#define CONTROL_IO_TIMEOUT_MS 5000

struct _CONTROL_SERVER {
    PFN_CONTROL_HANDLER Handler;
    void *Context;
    HANDLE Pipe;
    HANDLE Stop;
    HANDLE Ready;
    HANDLE Thread;
    CONTROL_SERVER_STATS Stats;
    HRESULT Result;
};

static HANDLE CreateControlPipe(void)
{
    // Chỉ tài khoản đang chạy agent mới được kết nối kênh điều khiển.
    union {
        TOKEN_USER Info;
        BYTE Buffer[sizeof(TOKEN_USER) + SECURITY_MAX_SID_SIZE];
    } token;
    union {
        ACL Acl;
        BYTE Buffer[sizeof(ACL) + sizeof(ACCESS_ALLOWED_ACE) + SECURITY_MAX_SID_SIZE];
    } access;
    DWORD bytes = 0;
    SECURITY_DESCRIPTOR descriptor;
    SECURITY_ATTRIBUTES attributes = { sizeof(attributes), &descriptor, FALSE };
    if (!GetTokenInformation(GetCurrentProcessToken(), TokenUser, &token, sizeof(token), &bytes) ||
        !InitializeAcl(&access.Acl, sizeof(access), ACL_REVISION) ||
        !AddAccessAllowedAce(&access.Acl, ACL_REVISION,
                             FILE_GENERIC_READ | FILE_GENERIC_WRITE,
                             token.Info.User.Sid) ||
        !InitializeSecurityDescriptor(&descriptor, SECURITY_DESCRIPTOR_REVISION) ||
        !SetSecurityDescriptorDacl(&descriptor, TRUE, &access.Acl, FALSE)) {
        return INVALID_HANDLE_VALUE;
    }

    return CreateNamedPipeW(
        AGENT_CONTROL_PIPE_NAME,
        PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED | FILE_FLAG_FIRST_PIPE_INSTANCE,
        PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
        1,
        sizeof(CONTROL_RESPONSE) * 16,
        sizeof(CONTROL_REQUEST) * 16,
        0,
        &attributes);
}

static DWORD WaitForControlIo(CONTROL_SERVER *s, OVERLAPPED *ov, DWORD timeoutMs, DWORD *bytes)
{
    HANDLE events[] = { s->Stop, s->Ready };
    DWORD wait = WaitForMultipleObjects(ARRAYSIZE(events), events, FALSE, timeoutMs);
    if (wait == WAIT_OBJECT_0 + 1) {
        return GetOverlappedResult(s->Pipe, ov, bytes, FALSE) ? ERROR_SUCCESS : GetLastError();
    }

    DWORD error = ERROR_OPERATION_ABORTED;
    if (wait == WAIT_TIMEOUT) {
        error = ERROR_TIMEOUT;
    } else if (wait == WAIT_FAILED) {
        error = GetLastError();
    }
    CancelIoEx(s->Pipe, ov);
    if (GetOverlappedResult(s->Pipe, ov, bytes, TRUE)) {
        return ERROR_SUCCESS;
    }
    return error;
}

static DWORD AcceptControlClient(CONTROL_SERVER *s)
{
    OVERLAPPED ov = { 0 };
    ov.hEvent = s->Ready;
    ResetEvent(s->Ready);
    if (ConnectNamedPipe(s->Pipe, &ov)) return ERROR_SUCCESS;
    DWORD error = GetLastError();
    if (error == ERROR_PIPE_CONNECTED) return ERROR_SUCCESS;
    if (error != ERROR_IO_PENDING) return error;
    DWORD bytes = 0;
    return WaitForControlIo(s, &ov, INFINITE, &bytes);
}

static DWORD ReadExact(CONTROL_SERVER *s, void *buffer, DWORD length, DWORD firstTimeoutMs)
{
    BYTE *dst = (BYTE *)buffer;
    DWORD total = 0;
    while (total < length) {
        DWORD readBytes = 0;
        OVERLAPPED ov = { 0 };
        ov.hEvent = s->Ready;
        ResetEvent(s->Ready);
        if (!ReadFile(s->Pipe, dst + total, length - total, &readBytes, &ov)) {
            DWORD error = GetLastError();
            if (error != ERROR_IO_PENDING) return error;
            DWORD timeout = (total == 0) ? firstTimeoutMs : CONTROL_IO_TIMEOUT_MS;
            error = WaitForControlIo(s, &ov, timeout, &readBytes);
            if (error != ERROR_SUCCESS) return error;
        }
        if (readBytes == 0) return ERROR_BROKEN_PIPE;
        total += readBytes;
    }
    return ERROR_SUCCESS;
}

static DWORD WriteExact(CONTROL_SERVER *s, const void *buffer, DWORD length)
{
    const BYTE *src = (const BYTE *)buffer;
    DWORD total = 0;
    while (total < length) {
        DWORD written = 0;
        OVERLAPPED ov = { 0 };
        ov.hEvent = s->Ready;
        ResetEvent(s->Ready);
        if (!WriteFile(s->Pipe, src + total, length - total, &written, &ov)) {
            DWORD error = GetLastError();
            if (error != ERROR_IO_PENDING) return error;
            error = WaitForControlIo(s, &ov, CONTROL_IO_TIMEOUT_MS, &written);
            if (error != ERROR_SUCCESS) return error;
        }
        if (written == 0) return ERROR_WRITE_FAULT;
        total += written;
    }
    return ERROR_SUCCESS;
}

static BOOL IsClientDisconnectError(DWORD error)
{
    return error == ERROR_BROKEN_PIPE ||
           error == ERROR_NO_DATA ||
           error == ERROR_PIPE_NOT_CONNECTED;
}

static HRESULT ValidateRequest(const CONTROL_REQUEST *req)
{
    if (memcmp(req->Magic, "RCTL", 4) != 0 ||
        req->Version != CONTROL_PROTOCOL_VERSION ||
        req->Reserved != 0) {
        return HRESULT_FROM_WIN32(ERROR_INVALID_DATA);
    }

    switch (req->CommandType) {
        case CMD_BLOCK_GID:
        case CMD_UNBLOCK_GID:
            return req->TargetGroupId != 0 ? S_OK : E_INVALIDARG;
        case CMD_QUERY_STATUS:
            return req->TargetGroupId == 0 ? S_OK : E_INVALIDARG;
        default:
            return E_INVALIDARG;
    }
}

static DWORD HandleControlSession(CONTROL_SERVER *s)
{
    s->Stats.Connections++;
    while (WaitForSingleObject(s->Stop, 0) == WAIT_TIMEOUT) {
        CONTROL_REQUEST req;
        DWORD error = ReadExact(s, &req, (DWORD)sizeof(req), INFINITE);
        if (error != ERROR_SUCCESS) {
            return error;
        }

        s->Stats.CommandsReceived++;
        CONTROL_RESPONSE resp;
        ZeroMemory(&resp, sizeof(resp));
        memcpy(resp.Magic, "RCTL", 4);
        resp.Version = CONTROL_PROTOCOL_VERSION;

        HRESULT hr = ValidateRequest(&req);
        ULONG value = 0;
        if (SUCCEEDED(hr)) {
            COMMAND_RECORD cmd;
            cmd.CommandType = req.CommandType;
            cmd.TargetGroupId = req.TargetGroupId;
            hr = s->Handler(&cmd, &value, s->Context);
        }

        resp.Status = (LONG)hr;
        resp.Value = value;
        if (SUCCEEDED(hr)) {
            if (req.CommandType == CMD_BLOCK_GID) {
                s->Stats.BlocksSucceeded++;
                wprintf(L"[CTRL] Da chan GID=%lu tai Minifilter.\n", req.TargetGroupId);
            } else if (req.CommandType == CMD_UNBLOCK_GID) {
                s->Stats.UnblocksSucceeded++;
                wprintf(L"[CTRL] Da go chan GID=%lu tai Minifilter.\n", req.TargetGroupId);
            }
        } else {
            s->Stats.Errors++;
            fprintf(stderr, "[CTRL] Lenh cmd=%lu gid=%lu that bai (hr=0x%08lX).\n",
                    req.CommandType, req.TargetGroupId, (ULONG)hr);
        }

        error = WriteExact(s, &resp, (DWORD)sizeof(resp));
        if (error != ERROR_SUCCESS) {
            return error;
        }
    }
    return ERROR_SUCCESS;
}

static HRESULT ServeControlClients(CONTROL_SERVER *s)
{
    while (WaitForSingleObject(s->Stop, 0) == WAIT_TIMEOUT) {
        DWORD error = AcceptControlClient(s);
        if (error == ERROR_SUCCESS) {
            error = HandleControlSession(s);
        }
        if (error == ERROR_SUCCESS || error == ERROR_OPERATION_ABORTED) {
            break;
        }
        if (!IsClientDisconnectError(error) && error != ERROR_TIMEOUT) {
            return HRESULT_FROM_WIN32(error);
        }
        if (!DisconnectNamedPipe(s->Pipe)) {
            DWORD discErr = GetLastError();
            if (discErr != ERROR_PIPE_NOT_CONNECTED) {
                return HRESULT_FROM_WIN32(discErr);
            }
        }
    }
    return S_OK;
}

static DWORD WINAPI ControlThreadProc(LPVOID context)
{
    CONTROL_SERVER *s = (CONTROL_SERVER *)context;
    s->Result = ServeControlClients(s);
    return FAILED(s->Result) ? 1 : 0;
}

static void DestroyControlServer(CONTROL_SERVER *s)
{
    if (s->Thread) CloseHandle(s->Thread);
    if (s->Ready) CloseHandle(s->Ready);
    if (s->Stop) CloseHandle(s->Stop);
    if (s->Pipe != INVALID_HANDLE_VALUE) CloseHandle(s->Pipe);
    HeapFree(GetProcessHeap(), 0, s);
}

HRESULT ControlServer_Start(
    _In_ PFN_CONTROL_HANDLER Handler,
    _In_opt_ void *Context,
    _Out_ CONTROL_SERVER **OutServer)
{
    if (!OutServer) return E_POINTER;
    *OutServer = NULL;
    if (!Handler) return E_INVALIDARG;

    CONTROL_SERVER *s = (CONTROL_SERVER *)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(*s));
    if (!s) return E_OUTOFMEMORY;

    s->Handler = Handler;
    s->Context = Context;
    s->Pipe = CreateControlPipe();
    if (s->Pipe == INVALID_HANDLE_VALUE) goto fail;
    s->Stop = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!s->Stop) goto fail;
    s->Ready = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!s->Ready) goto fail;
    s->Thread = CreateThread(NULL, 0, ControlThreadProc, s, 0, NULL);
    if (!s->Thread) goto fail;

    *OutServer = s;
    return S_OK;

fail:
    {
        HRESULT hr = HRESULT_FROM_WIN32(GetLastError());
        DestroyControlServer(s);
        return hr;
    }
}

BOOL ControlServer_IsRunning(_In_ const CONTROL_SERVER *Server)
{
    return WaitForSingleObject(Server->Thread, 0) == WAIT_TIMEOUT;
}

HRESULT ControlServer_Finish(
    _In_ CONTROL_SERVER *Server,
    _Out_ CONTROL_SERVER_STATS *Stats)
{
    SetEvent(Server->Stop);
    WaitForSingleObject(Server->Thread, INFINITE);
    if (Stats) {
        *Stats = Server->Stats;
    }
    HRESULT hr = Server->Result;
    DestroyControlServer(Server);
    return hr;
}
