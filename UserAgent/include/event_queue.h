#ifndef EVENT_QUEUE_H
#define EVENT_QUEUE_H

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif

#include <windows.h>
#include "RansomShared.h"

#ifdef __cplusplus
extern "C" {
#endif

#define EVENT_QUEUE_CAPACITY 32768

typedef struct _EVENT_QUEUE EVENT_QUEUE;

typedef struct _EVENT_QUEUE_STATS {
    LONG64 TotalPushed;  // Gồm cả bản ghi bị từ chối.
    LONG64 DroppedInvalid;
    LONG64 DroppedFull;
    LONG64 DroppedGroupExit;  // Đã tính trong DroppedFull.
    ULONG CurrentQueued;
} EVENT_QUEUE_STATS;

HRESULT EventQueue_Create(_Out_ EVENT_QUEUE **OutQueue, _In_ ULONG Capacity, _In_ USHORT Version);
USHORT EventQueue_Version(_In_ const EVENT_QUEUE *Queue);
BOOL EventQueue_Push(_In_ EVENT_QUEUE *Queue, _In_ const IRP_RECORD *Record);

// S_OK với Count = 0 khi hết thời gian chờ. S_FALSE khi đã đóng và đọc hết.
HRESULT EventQueue_PopBatch(
    _In_ EVENT_QUEUE *Queue,
    _Out_writes_to_(Capacity, *Count) IRP_RECORD *Batch,
    _In_ ULONG Capacity,
    _In_ DWORD TimeoutMs,
    _Out_ ULONG *Count);

void EventQueue_GetStats(_In_ EVENT_QUEUE *Queue, _Out_ EVENT_QUEUE_STATS *Stats);
// Bỏ dữ liệu cũ khi bắt đầu một kết nối realtime mới.
ULONG EventQueue_DiscardPending(_In_ EVENT_QUEUE *Queue);
void EventQueue_Close(_In_ EVENT_QUEUE *Queue);
// Chỉ giải phóng sau khi các luồng sử dụng hàng đợi đã dừng.
void EventQueue_Destroy(_In_opt_ EVENT_QUEUE *Queue);

#ifdef __cplusplus
}
#endif
#endif
