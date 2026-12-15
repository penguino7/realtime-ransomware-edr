#ifndef PIPE_SERVER_H
#define PIPE_SERVER_H

#include "event_queue.h"

#ifdef __cplusplus
extern "C" {
#endif

#define AGENT_PIPE_NAME L"\\\\.\\pipe\\RansomAgentEvents"
#define PIPE_BATCH_SIZE 64

// Little-endian. Đọc đủ header rồi đọc Count * RecordBytes byte.
// Count = 0 khi mở kết nối hoặc khi không có sự kiện trong 1 giây.
#pragma pack(push, 1)
typedef struct _PIPE_FRAME_HEADER {
    char Magic[4];          // RAGT
    USHORT Version;         // Theo phiên bản đã xác nhận với driver.
    USHORT RecordBytes;     // IRP_RECORD, 1069 byte
    ULONG Count;
    ULONGLONG Dropped;      // Tổng số bỏ từ khi agent chạy.
} PIPE_FRAME_HEADER;
#pragma pack(pop)

typedef struct _PIPE_SERVER PIPE_SERVER;

typedef struct _PIPE_SERVER_STATS {
    LONG64 Sent;            // Đã ghi trọn frame vào pipe.
    LONG64 Skipped;         // Tồn từ trước khi kết nối.
    LONG64 Failed;          // Bản ghi trong frame ghi lỗi hoặc bị hủy.
    ULONG Connections;
    ULONG SlowWrites;       // Số lần ghi phải chờ trên 2 giây.
} PIPE_SERVER_STATS;

HRESULT PipeServer_Start(_In_ EVENT_QUEUE *Queue, _Out_ PIPE_SERVER **OutServer);
BOOL PipeServer_IsRunning(_In_ const PIPE_SERVER *Server);
// Gọi sau EventQueue_Close. Hủy I/O đang chờ và thu thống kê.
HRESULT PipeServer_Finish(_In_ PIPE_SERVER *Server, _Out_ PIPE_SERVER_STATS *Stats);

#ifdef __cplusplus
}
#endif
#endif
