#include "event_queue.h"

struct _EVENT_QUEUE {
    SRWLOCK Lock;
    CONDITION_VARIABLE NotEmpty;
    IRP_RECORD *Records;
    USHORT Version;
    ULONG Capacity;
    ULONG IoLimit;
    ULONG ProcessLimit;
    ULONG Head;
    ULONG Tail;
    BOOL Closed;
    EVENT_QUEUE_STATS Stats;
};

HRESULT EventQueue_Create(EVENT_QUEUE **OutQueue, ULONG Capacity, USHORT Version)
{
    if (!OutQueue) return E_POINTER;
    *OutQueue = NULL;
    if (Version != RANSOM_PROTOCOL_IO && Version != RANSOM_PROTOCOL_LIFECYCLE) return E_INVALIDARG;
    if (!Capacity || Capacity > MAXULONG_PTR / sizeof(IRP_RECORD)) return E_INVALIDARG;

    EVENT_QUEUE *q = HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(*q));
    if (!q) return E_OUTOFMEMORY;

    q->Records = HeapAlloc(GetProcessHeap(), 0, sizeof(IRP_RECORD) * Capacity);
    if (!q->Records) {
        HeapFree(GetProcessHeap(), 0, q);
        return E_OUTOFMEMORY;
    }
    InitializeSRWLock(&q->Lock);
    InitializeConditionVariable(&q->NotEmpty);
    q->Version = Version;
    q->Capacity = Capacity;
    // V2 dành 1/64 hàng đợi cho vòng đời, trong đó 1/4 dành riêng cho GROUP_EXIT.
    ULONG reserve = Version == RANSOM_PROTOCOL_LIFECYCLE ? Capacity / 64 : 0;
    q->IoLimit = Capacity - reserve;
    q->ProcessLimit = Capacity - reserve / 4;
    *OutQueue = q;
    return S_OK;
}

USHORT EventQueue_Version(const EVENT_QUEUE *q)
{
    return q->Version;
}

BOOL EventQueue_Push(EVENT_QUEUE *q, const IRP_RECORD *record)
{
    if (!q || !record) return FALSE;
    AcquireSRWLockExclusive(&q->Lock);
    if (q->Closed) {
        ReleaseSRWLockExclusive(&q->Lock);
        return FALSE;
    }
    q->Stats.TotalPushed++;
    UCHAR op = record->OperationType;
    if (!RansomIsOperationSupported(q->Version, op) ||
        (RansomIsLifecycleOperation(op) && !RansomIsValidLifecycleRecord(record))) {
        q->Stats.DroppedInvalid++;
        ReleaseSRWLockExclusive(&q->Lock);
        return FALSE;
    }

    // Giữ nguyên FIFO để GROUP_EXIT luôn đứng sau I/O của nhóm.
    ULONG limit = q->Capacity;
    if (RansomIsFileOperation(op)) limit = q->IoLimit;
    else if (op != OP_GROUP_EXIT) limit = q->ProcessLimit;
    if (q->Stats.CurrentQueued >= limit) {
        q->Stats.DroppedFull++;
        if (op == OP_GROUP_EXIT) q->Stats.DroppedGroupExit++;
        ReleaseSRWLockExclusive(&q->Lock);
        return FALSE;
    }

    // Listener tái sử dụng vùng nhớ ngay sau callback.
    q->Records[q->Tail] = *record;
    q->Tail = (q->Tail + 1) % q->Capacity;
    q->Stats.CurrentQueued++;
    ReleaseSRWLockExclusive(&q->Lock);
    WakeConditionVariable(&q->NotEmpty);
    return TRUE;
}

HRESULT EventQueue_PopBatch(EVENT_QUEUE *q, IRP_RECORD *batch, ULONG capacity,
                            DWORD timeoutMs, ULONG *count)
{
    if (!count) return E_POINTER;
    *count = 0;
    if (!q || !batch || !capacity) return E_INVALIDARG;

    AcquireSRWLockExclusive(&q->Lock);
    ULONGLONG start = GetTickCount64();
    while (!q->Stats.CurrentQueued && !q->Closed) {
        DWORD wait = timeoutMs;
        if (timeoutMs != INFINITE) {
            ULONGLONG elapsed = GetTickCount64() - start;
            if (elapsed >= timeoutMs) break;
            wait -= (DWORD)elapsed;
        }
        if (!SleepConditionVariableSRW(&q->NotEmpty, &q->Lock, wait, 0)) {
            DWORD error = GetLastError();
            if (error == ERROR_TIMEOUT) break;
            ReleaseSRWLockExclusive(&q->Lock);
            return HRESULT_FROM_WIN32(error);
        }
    }

    // Tối đa hai đoạn liên tục khi vòng đệm quay về đầu.
    ULONG n = min(capacity, q->Stats.CurrentQueued);
    ULONG first = min(n, q->Capacity - q->Head);
    CopyMemory(batch, q->Records + q->Head, first * sizeof(*batch));
    if (n > first) {
        CopyMemory(batch + first, q->Records, (n - first) * sizeof(*batch));
    }
    q->Head = (q->Head + first == q->Capacity) ? n - first : q->Head + first;
    q->Stats.CurrentQueued -= n;
    *count = n;
    HRESULT hr = (!n && q->Closed) ? S_FALSE : S_OK;
    ReleaseSRWLockExclusive(&q->Lock);
    return hr;
}

ULONG EventQueue_DiscardPending(EVENT_QUEUE *q)
{
    AcquireSRWLockExclusive(&q->Lock);
    ULONG count = q->Stats.CurrentQueued;
    q->Head = q->Tail;
    q->Stats.CurrentQueued = 0;
    ReleaseSRWLockExclusive(&q->Lock);
    return count;
}

void EventQueue_Close(EVENT_QUEUE *q)
{
    AcquireSRWLockExclusive(&q->Lock);
    q->Closed = TRUE;
    ReleaseSRWLockExclusive(&q->Lock);
    WakeAllConditionVariable(&q->NotEmpty);
}

void EventQueue_GetStats(EVENT_QUEUE *q, EVENT_QUEUE_STATS *stats)
{
    AcquireSRWLockShared(&q->Lock);
    *stats = q->Stats;
    ReleaseSRWLockShared(&q->Lock);
}

void EventQueue_Destroy(EVENT_QUEUE *q)
{
    if (!q) return;
    HeapFree(GetProcessHeap(), 0, q->Records);
    HeapFree(GetProcessHeap(), 0, q);
}
