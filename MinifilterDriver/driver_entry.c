#include "driver_entry.h"
#include "filter_callbacks.h"
#include "process_manager.h"
#include "RansomShared.h"

// node trong hàng đợi truyền gói tin từ kernel tới user mode

typedef struct _COMM_QUEUE_NODE
{
    LIST_ENTRY Link;
    IRP_RECORD Record;

} COMM_QUEUE_NODE, *PCOMM_QUEUE_NODE;

// Biến toàn cục quản lý vòng đời Filter, Port và Hàng đợi
static PFLT_FILTER gFilterHandle = NULL;
static PFLT_PORT gServerPort = NULL;
// gQueueLock bảo vệ kết nối hiện tại và hàng đợi. Không lấy gProcessLock khi đang giữ nó.
typedef struct _CLIENT_SESSION
{
    PFLT_PORT Port;
    EX_RUNDOWN_REF Sends;
    ULONGLONG Id;
    ULONG Version;
    BOOLEAN Closing;
} CLIENT_SESSION, *PCLIENT_SESSION;

static PCLIENT_SESSION gClient = NULL;
static ULONGLONG gNextSession = 0;
static volatile LONG64 gDroppedIo;
static volatile LONG64 gDroppedLifecycle;

// Dành chỗ cho sự kiện vòng đời khi V2 nhận nhiều I/O.
#define LIFECYCLE_RESERVE 32

static LIST_ENTRY gQueueHead;
static ULONG gQueueCount = 0;
static KSPIN_LOCK gQueueLock;
static KEVENT gQueueEvent;
static BOOLEAN gQueueInitialized = FALSE;

static volatile LONG gWorkerStopFlag = 0;
static PKTHREAD gWorkerThreadObj = NULL;
static BOOLEAN gProcessManagerInitialized = FALSE;
static BOOLEAN gProcessNotifyRegistered = FALSE;

// Lấy và gỡ 1 node đầu hàng đợi dưới khóa SpinLock (trả về NULL nếu hàng đợi rỗng)
static PCOMM_QUEUE_NODE DriverComm_PopNode(_Out_opt_ PCLIENT_SESSION *Client)
{
    PCOMM_QUEUE_NODE node = NULL;
    if (Client) *Client = NULL;
    KIRQL oldIrql;

    KeAcquireSpinLock(&gQueueLock, &oldIrql);
    if (!IsListEmpty(&gQueueHead))
    {
        PLIST_ENTRY entry = RemoveHeadList(&gQueueHead);
        node = CONTAINING_RECORD(entry, COMM_QUEUE_NODE, Link);
        if (Client && gClient && !gClient->Closing && ExAcquireRundownProtection(&gClient->Sends))
            *Client = gClient;
        if (gQueueCount > 0)
        {
            gQueueCount--;
        }
    }
    KeReleaseSpinLock(&gQueueLock, oldIrql);

    return node;
}

// Giải phóng toàn bộ bản ghi còn tồn tại trong hàng đợi
static VOID DriverComm_DrainQueue(VOID)
{
    PCOMM_QUEUE_NODE node;

    if (!gQueueInitialized)
    {
        return;
    }

    while ((node = DriverComm_PopNode(NULL)) != NULL)
    {
        ExFreePoolWithTag(node, COMM_POOL_TAG);
    }
}

ULONGLONG DriverComm_GetSession(_In_ BOOLEAN LifecycleOnly)
{
    KIRQL irql;
    ULONGLONG id = 0;
    KeAcquireSpinLock(&gQueueLock, &irql);
    if (gClient && !gClient->Closing &&
        (!LifecycleOnly || gClient->Version == RANSOM_PROTOCOL_LIFECYCLE))
        id = gClient->Id;
    KeReleaseSpinLock(&gQueueLock, irql);
    return id;
}

static VOID CountDropped(_In_ UCHAR Op)
{
    if (RansomIsLifecycleOperation(Op))
        InterlockedIncrement64(&gDroppedLifecycle);
    else
        InterlockedIncrement64(&gDroppedIo);
}

// Nhận quyền sở hữu Node kể cả khi xếp hàng thất bại.
static NTSTATUS EnqueueRecord(_In_ ULONGLONG Session, _In_ PCOMM_QUEUE_NODE Node)
{
    KIRQL irql;
    NTSTATUS status = STATUS_SUCCESS;
    UCHAR op = Node->Record.OperationType;
    KeAcquireSpinLock(&gQueueLock, &irql);
    if (!gClient || gClient->Closing || gClient->Id != Session ||
        InterlockedCompareExchange(&gWorkerStopFlag, 0, 0) != 0)
    {
        status = STATUS_PORT_DISCONNECTED;
    }
    else if (!RansomIsOperationSupported(gClient->Version, op))
    {
        status = STATUS_INVALID_PARAMETER;
    }
    else
    {
        ULONG limit = COMM_QUEUE_MAX_ITEMS;
        if (gClient->Version == RANSOM_PROTOCOL_LIFECYCLE && RansomIsFileOperation(op))
            limit -= LIFECYCLE_RESERVE;
        if (gQueueCount >= limit)
            status = STATUS_INSUFFICIENT_RESOURCES;
        else
        {
            InsertTailList(&gQueueHead, &Node->Link);
            gQueueCount++;
        }
    }
    KeReleaseSpinLock(&gQueueLock, irql);
    if (!NT_SUCCESS(status))
    {
        CountDropped(op);
        ExFreePoolWithTag(Node, COMM_POOL_TAG);
        return status;
    }
    KeSetEvent(&gQueueEvent, IO_NO_INCREMENT, FALSE);
    return STATUS_SUCCESS;
}

NTSTATUS DriverComm_SendRecord(_In_ ULONGLONG Session, _In_ const IRP_RECORD *Record)
{
    if (!Session) return STATUS_PORT_DISCONNECTED;
    if (!Record || !RansomIsFileOperation(Record->OperationType)) return STATUS_INVALID_PARAMETER;
    PCOMM_QUEUE_NODE node = ExAllocatePool2(POOL_FLAG_NON_PAGED, sizeof(*node), COMM_POOL_TAG);
    if (!node)
    {
        CountDropped(Record->OperationType);
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    RtlCopyMemory(&node->Record, Record, sizeof(*Record));
    return EnqueueRecord(Session, node);
}

VOID DriverComm_SendLifecycle(
    _In_ ULONGLONG Session, _In_ UCHAR Op, _In_ ULONG Pid, _In_ ULONG Gid,
    _In_ ULONG ParentPid, _In_reads_opt_(ImageChars) const WCHAR *Image,
    _In_ USHORT ImageChars)
{
    if (!Session) return;
    PCOMM_QUEUE_NODE node = ExAllocatePool2(POOL_FLAG_NON_PAGED, sizeof(*node), COMM_POOL_TAG);
    if (!node)
    {
        CountDropped(Op);
        return;
    }

    LARGE_INTEGER stamp;
    KeQuerySystemTimePrecise(&stamp);
    if (!RansomInitLifecycleRecord(&node->Record, Op, Pid, Gid, ParentPid, stamp))
    {
        ExFreePoolWithTag(node, COMM_POOL_TAG);
        return;
    }
    if (Op == OP_PROCESS_CREATE && Image && ImageChars)
    {
        USHORT chars = min(ImageChars, MAX_PATH_CHARS - 1);
        RtlCopyMemory(node->Record.FilePath, Image, chars * sizeof(WCHAR));
    }
    (VOID)EnqueueRecord(Session, node);
}

// System Worker Thread chạy nền ở PASSIVE_LEVEL rút hàng đợi gửi lên User-Mode
static VOID CommWorkerThread(
    _In_ PVOID StartContext)
{
    LARGE_INTEGER sendTimeout;

    UNREFERENCED_PARAMETER(StartContext);

    // Timeout tương đối = 200ms (số âm tính theo bội 100-nanosecond)
    sendTimeout.QuadPart = -200LL * 10000LL;

    while (TRUE)
    {
        PCOMM_QUEUE_NODE node;

        // Không giữ spinlock khi chờ UserAgent.
        PCLIENT_SESSION client;
        while ((node = DriverComm_PopNode(&client)) != NULL)
        {
            if (client)
            {
                if (InterlockedCompareExchange(&gWorkerStopFlag, 0, 0) == 0 && gFilterHandle)
                {
                    NTSTATUS sent = FltSendMessage(gFilterHandle, &client->Port,
                        &node->Record, sizeof(IRP_RECORD), NULL, NULL, &sendTimeout);
                    // STATUS_TIMEOUT cũng là một lần không giao được bản ghi.
                    if (sent != STATUS_SUCCESS) CountDropped(node->Record.OperationType);
                }
                ExReleaseRundownProtection(&client->Sends);
            }
            ExFreePoolWithTag(node, COMM_POOL_TAG);
        }

        if (InterlockedCompareExchange(&gWorkerStopFlag, 0, 0) != 0)
        {
            break;
        }

        (VOID)KeWaitForSingleObject(&gQueueEvent, Executive, KernelMode, FALSE, NULL);
    }

    DriverComm_DrainQueue();
    PsTerminateSystemThread(STATUS_SUCCESS);
}

// Callback khi UserAgent (RansomAgent.exe) kết nối tới \RansomAgentPort
static NTSTATUS FLTAPI PortConnectNotify(
    _In_ PFLT_PORT ClientPort,
    _In_opt_ PVOID ServerPortCookie,
    _In_reads_bytes_opt_(SizeOfContext) PVOID ConnectionContext,
    _In_ ULONG SizeOfContext,
    _Outptr_result_maybenull_ PVOID *ConnectionPortCookie)
{
    UNREFERENCED_PARAMETER(ServerPortCookie);
    UNREFERENCED_PARAMETER(ConnectionContext);
    UNREFERENCED_PARAMETER(SizeOfContext);

    *ConnectionPortCookie = NULL;

    PCLIENT_SESSION client = ExAllocatePool2(POOL_FLAG_NON_PAGED, sizeof(*client), COMM_POOL_TAG);
    if (!client) return STATUS_INSUFFICIENT_RESOURCES;
    client->Port = ClientPort;
    client->Version = RANSOM_PROTOCOL_IO;
    ExInitializeRundownProtection(&client->Sends);

    KIRQL irql;
    KeAcquireSpinLock(&gQueueLock, &irql);
    if (gClient || InterlockedCompareExchange(&gWorkerStopFlag, 0, 0))
    {
        KeReleaseSpinLock(&gQueueLock, irql);
        ExFreePoolWithTag(client, COMM_POOL_TAG);
        return STATUS_CONNECTION_REFUSED;
    }
    if (++gNextSession == 0) ++gNextSession;
    client->Id = gNextSession;
    gClient = client;
    *ConnectionPortCookie = client;
    KeReleaseSpinLock(&gQueueLock, irql);
    return STATUS_SUCCESS;
}

static VOID FLTAPI PortDisconnectNotify(_In_opt_ PVOID ConnectionCookie)
{
    PCLIENT_SESSION client = ConnectionCookie;
    if (!client) return;
    KIRQL irql;
    KeAcquireSpinLock(&gQueueLock, &irql);
    client->Closing = TRUE;
    KeReleaseSpinLock(&gQueueLock, irql);

    // Ngăn worker gửi bản ghi của phiên cũ sang client mới.
    FltCloseClientPort(gFilterHandle, &client->Port);
    ExWaitForRundownProtectionRelease(&client->Sends);
    DriverComm_DrainQueue();

    KeAcquireSpinLock(&gQueueLock, &irql);
    gClient = NULL;
    KeReleaseSpinLock(&gQueueLock, irql);
    ExFreePoolWithTag(client, COMM_POOL_TAG);
}

// Callback nhận lệnh điều khiển (COMMAND_RECORD) từ UserAgent gửi xuống
static NTSTATUS FLTAPI PortMessageNotify(
    _In_opt_ PVOID PortCookie,
    _In_reads_bytes_opt_(InputBufferLength) PVOID InputBuffer,
    _In_ ULONG InputBufferLength,
    _Out_writes_bytes_to_opt_(OutputBufferLength, *ReturnOutputBufferLength) PVOID OutputBuffer,
    _In_ ULONG OutputBufferLength,
    _Out_ PULONG ReturnOutputBufferLength)
{
    COMMAND_RECORD cmd;

    PCLIENT_SESSION client = PortCookie;

    if (ReturnOutputBufferLength == NULL)
    {
        return STATUS_INVALID_PARAMETER;
    }
    *ReturnOutputBufferLength = 0;

    if (InputBuffer == NULL || InputBufferLength < sizeof(COMMAND_RECORD))
    {
        return STATUS_INVALID_PARAMETER;
    }

    // InputBuffer là con trỏ User-Mode -> bắt buộc ProbeForRead trong __try/__except
    __try
    {
        ProbeForRead(InputBuffer, sizeof(COMMAND_RECORD), 1);
        RtlCopyMemory(&cmd, InputBuffer, sizeof(COMMAND_RECORD));
    }
    __except (EXCEPTION_EXECUTE_HANDLER)
    {
        return GetExceptionCode();
    }

    switch (cmd.CommandType)
    {
        case CMD_BLOCK_GID:
            return ProcessManager_SetBlacklistGID(cmd.TargetGroupId, TRUE);

        case CMD_UNBLOCK_GID:
            return ProcessManager_SetBlacklistGID(cmd.TargetGroupId, FALSE);

        case CMD_ENABLE_LIFECYCLE:
        {
            if (!client || cmd.TargetGroupId != 0 || InputBufferLength != sizeof(cmd))
                return STATUS_INVALID_PARAMETER;
            if (!OutputBuffer || OutputBufferLength < sizeof(ULONG))
                return STATUS_BUFFER_TOO_SMALL;

            ULONG version = RANSOM_PROTOCOL_LIFECYCLE;
            __try
            {
                ProbeForWrite(OutputBuffer, sizeof(version), 1);
                RtlCopyMemory(OutputBuffer, &version, sizeof(version));
            }
            __except (EXCEPTION_EXECUTE_HANDLER)
            {
                return GetExceptionCode();
            }

            KIRQL irql;
            KeAcquireSpinLock(&gQueueLock, &irql);
            if (client != gClient || client->Closing)
            {
                KeReleaseSpinLock(&gQueueLock, irql);
                return STATUS_PORT_DISCONNECTED;
            }
            client->Version = version;
            KeReleaseSpinLock(&gQueueLock, irql);
            *ReturnOutputBufferLength = sizeof(version);
            return STATUS_SUCCESS;
        }

        case CMD_QUERY_STATUS:
            if (OutputBuffer != NULL && OutputBufferLength >= sizeof(ULONG))
            {
                __try
                {
                    ProbeForWrite(OutputBuffer, sizeof(ULONG), 1);
                    *(PULONG)OutputBuffer = 1; // 1 = Driver đang hoạt động bình thường
                    *ReturnOutputBufferLength = sizeof(ULONG);
                }
                __except (EXCEPTION_EXECUTE_HANDLER)
                {
                    return GetExceptionCode();
                }
            }
            return STATUS_SUCCESS;

        default:
            return STATUS_INVALID_PARAMETER;
    }
}

// Dọn dẹp tài nguyên theo thứ tự an toàn (dùng chung cho MiniUnload và rollback khi DriverEntry lỗi)
static VOID DriverCleanupResources(VOID)
{
    // 1. Ngừng nhận thông báo tạo/thoát tiến trình mới
    if (gProcessNotifyRegistered)
    {
        (VOID)PsSetCreateProcessNotifyRoutineEx(ProcessNotifyCallback, TRUE);
        gProcessNotifyRegistered = FALSE;
    }

    // 2. Đóng cổng Server Port (ngăn kết nối/lệnh mới từ User-Mode)
    if (gServerPort != NULL)
    {
        FltCloseCommunicationPort(gServerPort);
        gServerPort = NULL;
    }

    // 3. Dừng và đợi Worker Thread thoát hẳn trước khi FltUnregisterFilter
    //    để đảm bảo gFilterHandle vẫn hợp lệ trong lúc luồng kết thúc
    if (gWorkerThreadObj != NULL)
    {
        InterlockedExchange(&gWorkerStopFlag, 1);
        if (gQueueInitialized)
        {
            KeSetEvent(&gQueueEvent, IO_NO_INCREMENT, FALSE);
        }

        (VOID)KeWaitForSingleObject(gWorkerThreadObj, Executive, KernelMode, FALSE, NULL);
        ObDereferenceObject(gWorkerThreadObj);
        gWorkerThreadObj = NULL;
    }

    // 4. Hủy đăng ký Minifilter (đợi toàn bộ callback I/O đang chạy dở kết thúc)
    if (gFilterHandle != NULL)
    {
        FltUnregisterFilter(gFilterHandle);
        gFilterHandle = NULL;
    }

    // 5. Xả sạch các node còn tồn trong hàng đợi & giải phóng bảng tiến trình
    DriverComm_DrainQueue();
    gQueueInitialized = FALSE;

    if (gProcessManagerInitialized)
    {
        ProcessManager_Cleanup();
        gProcessManagerInitialized = FALSE;
    }
}

// Callback được Filter Manager gọi khi gỡ driver (fltmc unload / net stop)
static NTSTATUS FLTAPI MiniUnload(
    _In_ FLT_FILTER_UNLOAD_FLAGS Flags)
{
    UNREFERENCED_PARAMETER(Flags);

    DriverCleanupResources();
    return STATUS_SUCCESS;
}

// Hồ sơ đăng ký Minifilter truyền cho FltRegisterFilter
static CONST FLT_REGISTRATION FilterRegistration = {
    .Size = sizeof(FLT_REGISTRATION),
    .Version = FLT_REGISTRATION_VERSION,
    .Flags = 0,
    .OperationRegistration = Callbacks,
    .FilterUnloadCallback = MiniUnload
};

// Điểm vào chính của Kernel Minifilter Driver (RansomAgent.sys)
NTSTATUS DriverEntry(
    _In_ PDRIVER_OBJECT DriverObject,
    _In_ PUNICODE_STRING RegistryPath)
{
    NTSTATUS status;
    PSECURITY_DESCRIPTOR sd = NULL;
    OBJECT_ATTRIBUTES oa;
    UNICODE_STRING portName;
    HANDLE threadHandle = NULL;

    UNREFERENCED_PARAMETER(RegistryPath);

    // Bước 1: Khởi tạo SpinLock và danh sách liên kết PID -> GID & Blacklist
    status = ProcessManager_Init();
    if (!NT_SUCCESS(status))
    {
        return status;
    }
    gProcessManagerInitialized = TRUE;

    // Bước 2: Khởi tạo Bounded Queue & Event đánh thức Worker Thread
    InitializeListHead(&gQueueHead);
    gQueueCount = 0;
    KeInitializeSpinLock(&gQueueLock);
    KeInitializeEvent(&gQueueEvent, SynchronizationEvent, FALSE);
    InterlockedExchange(&gWorkerStopFlag, 0);
    gQueueInitialized = TRUE;

    // Bước 3: Đăng ký Minifilter với Filter Manager
    status = FltRegisterFilter(DriverObject, &FilterRegistration, &gFilterHandle);
    if (!NT_SUCCESS(status))
    {
        DriverCleanupResources();
        return status;
    }

    // Bước 4: Mở Communication Port \RansomAgentPort (chỉ cho Admin / System kết nối)
    status = FltBuildDefaultSecurityDescriptor(&sd, FLT_PORT_ALL_ACCESS);
    if (!NT_SUCCESS(status))
    {
        DriverCleanupResources();
        return status;
    }

    RtlInitUnicodeString(&portName, RANSOM_PORT_NAME);
    InitializeObjectAttributes(
        &oa,
        &portName,
        OBJ_CASE_INSENSITIVE | OBJ_KERNEL_HANDLE,
        NULL,
        sd);

    status = FltCreateCommunicationPort(
        gFilterHandle,
        &gServerPort,
        &oa,
        NULL,
        PortConnectNotify,
        PortDisconnectNotify,
        PortMessageNotify,
        1);

    FltFreeSecurityDescriptor(sd);
    sd = NULL;

    if (!NT_SUCCESS(status))
    {
        DriverCleanupResources();
        return status;
    }

    // Bước 5: Tạo System Worker Thread chạy nền ở PASSIVE_LEVEL
    status = PsCreateSystemThread(
        &threadHandle,
        THREAD_ALL_ACCESS,
        NULL,
        NULL,
        NULL,
        CommWorkerThread,
        NULL);
    if (!NT_SUCCESS(status))
    {
        DriverCleanupResources();
        return status;
    }

    status = ObReferenceObjectByHandle(
        threadHandle,
        SYNCHRONIZE,
        *PsThreadType,
        KernelMode,
        (PVOID *)&gWorkerThreadObj,
        NULL);
    if (!NT_SUCCESS(status))
    {
        gWorkerThreadObj = NULL;
        InterlockedExchange(&gWorkerStopFlag, 1);
        KeSetEvent(&gQueueEvent, IO_NO_INCREMENT, FALSE);
        // Chờ worker qua handle khi chưa giữ được tham chiếu tới thread.
        (VOID)ZwWaitForSingleObject(threadHandle, FALSE, NULL);
        ZwClose(threadHandle);
        DriverCleanupResources();
        return status;
    }
    ZwClose(threadHandle);

    // Bước 6: Đăng ký callback theo dõi tạo/thoát tiến trình (cần cờ linker /INTEGRITYCHECK)
    status = PsSetCreateProcessNotifyRoutineEx(ProcessNotifyCallback, FALSE);
    if (!NT_SUCCESS(status))
    {
        DriverCleanupResources();
        return status;
    }
    gProcessNotifyRegistered = TRUE;

    // Bước 7: Kích hoạt lọc I/O sau khi mọi thành phần đã sẵn sàng
    status = FltStartFiltering(gFilterHandle);
    if (!NT_SUCCESS(status))
    {
        DriverCleanupResources();
        return status;
    }

    return STATUS_SUCCESS;
}