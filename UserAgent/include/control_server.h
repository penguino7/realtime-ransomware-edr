#ifndef CONTROL_SERVER_H
#define CONTROL_SERVER_H

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif

#include <windows.h>
#include "RansomShared.h"

#ifdef __cplusplus
extern "C" {
#endif

#define AGENT_CONTROL_PIPE_NAME L"\\\\.\\pipe\\RansomAgentControl"
#define CONTROL_PROTOCOL_VERSION 1

// Khung lệnh nhị phân cố định 16 byte (little-endian) giữa Python và UserAgent.
#pragma pack(push, 1)
typedef struct _CONTROL_REQUEST {
    char Magic[4];          // 'R', 'C', 'T', 'L'
    USHORT Version;         // CONTROL_PROTOCOL_VERSION (1)
    USHORT Reserved;        // 0
    ULONG CommandType;      // CMD_BLOCK_GID / CMD_UNBLOCK_GID / CMD_QUERY_STATUS
    ULONG TargetGroupId;    // GID mục tiêu (>0 với BLOCK/UNBLOCK, 0 với QUERY_STATUS)
} CONTROL_REQUEST;

typedef struct _CONTROL_RESPONSE {
    char Magic[4];          // 'R', 'C', 'T', 'L'
    USHORT Version;         // CONTROL_PROTOCOL_VERSION (1)
    USHORT Reserved;        // 0
    LONG Status;            // HRESULT (0 = S_OK)
    ULONG Value;            // Giá trị phản hồi (status driver hoặc GID đã xử lý)
} CONTROL_RESPONSE;
#pragma pack(pop)

C_ASSERT(sizeof(CONTROL_REQUEST) == 16);
C_ASSERT(sizeof(CONTROL_RESPONSE) == 16);

typedef HRESULT (*PFN_CONTROL_HANDLER)(
    _In_ const COMMAND_RECORD *Command,
    _Out_ ULONG *OutValue,
    _In_opt_ void *Context);

typedef struct _CONTROL_SERVER CONTROL_SERVER;

typedef struct _CONTROL_SERVER_STATS {
    ULONG Connections;
    LONG64 CommandsReceived;
    LONG64 BlocksSucceeded;
    LONG64 UnblocksSucceeded;
    LONG64 Errors;
} CONTROL_SERVER_STATS;

HRESULT ControlServer_Start(
    _In_ PFN_CONTROL_HANDLER Handler,
    _In_opt_ void *Context,
    _Out_ CONTROL_SERVER **OutServer);

BOOL ControlServer_IsRunning(_In_ const CONTROL_SERVER *Server);

// Ra hiệu dừng, hủy I/O đang chờ và thu thống kê.
HRESULT ControlServer_Finish(
    _In_ CONTROL_SERVER *Server,
    _Out_ CONTROL_SERVER_STATS *Stats);

#ifdef __cplusplus
}
#endif
#endif
