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
static PFLT_PORT gClientPort = NULL;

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
static PCOMM_QUEUE_NODE DriverComm_PopNode(VOID)
{
    PCOMM_QUEUE_NODE node = NULL;
    KIRQL oldIrql;

    KeAcquireSpinLock(&gQueueLock, &oldIrql);
    if (!IsListEmpty(&gQueueHead))
    {
        PLIST_ENTRY entry = RemoveHeadList(&gQueueHead);
        node = CONTAINING_RECORD(entry, COMM_QUEUE_NODE, Link);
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

    while ((node = DriverComm_PopNode()) != NULL)
    {
        ExFreePoolWithTag(node, COMM_POOL_TAG);
    }
}

// Đẩy bản ghi IRP_RECORD vào hàng đợi có giới hạn (không block callback I/O)
NTSTATUS DriverComm_SendRecord(
    _In_ const IRP_RECORD *Record)
{
    PCOMM_QUEUE_NODE node;
    KIRQL oldIrql;

    if (Record == NULL)
    {
        return STATUS_INVALID_PARAMETER;
    }

    if (!gQueueInitialized ||
        InterlockedCompareExchange(&gWorkerStopFlag, 0, 0) != 0)
    {
        return STATUS_DEVICE_NOT_READY;
    }

    // Chưa có UserAgent kết nối -> bỏ qua nhanh, không tích lũy hàng đợi vô ích
    if (InterlockedCompareExchangePointer((PVOID volatile *)&gClientPort, NULL, NULL) == NULL)
    {
        return STATUS_PORT_DISCONNECTED;
    }

    node = (PCOMM_QUEUE_NODE)ExAllocatePool2(
        POOL_FLAG_NON_PAGED,
        sizeof(COMM_QUEUE_NODE),
        COMM_POOL_TAG);
    if (node == NULL)
    {
        return STATUS_INSUFFICIENT_RESOURCES;
    }

    RtlCopyMemory(&node->Record, Record, sizeof(IRP_RECORD));

    KeAcquireSpinLock(&gQueueLock, &oldIrql);

    if (InterlockedCompareExchange(&gWorkerStopFlag, 0, 0) != 0 ||
        gQueueCount >= COMM_QUEUE_MAX_ITEMS)
    {
        KeReleaseSpinLock(&gQueueLock, oldIrql);
        ExFreePoolWithTag(node, COMM_POOL_TAG);
        return STATUS_INSUFFICIENT_RESOURCES;
    }

    InsertTailList(&gQueueHead, &node->Link);
    gQueueCount++;
    KeReleaseSpinLock(&gQueueLock, oldIrql);

    // Đánh thức Worker Thread ở PASSIVE_LEVEL để đẩy tin qua FltSendMessage
    KeSetEvent(&gQueueEvent, IO_NO_INCREMENT, FALSE);
    return STATUS_SUCCESS;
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

        // Rút sạch các gói hiện có trong hàng đợi trước khi đi ngủ
        while ((node = DriverComm_PopNode()) != NULL)
        {
            if (InterlockedCompareExchange(&gWorkerStopFlag, 0, 0) == 0 &&
                gFilterHandle != NULL &&
                InterlockedCompareExchangePointer((PVOID volatile *)&gClientPort, NULL, NULL) != NULL)
            {
                (VOID)FltSendMessage(
                    gFilterHandle,
                    &gClientPort,
                    &node->Record,
                    sizeof(IRP_RECORD),
                    NULL,
                    NULL,
                    &sendTimeout);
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

    // Chỉ cho phép 1 kết nối ClientPort hoạt động tại một thời điểm
    if (InterlockedCompareExchangePointer((PVOID volatile *)&gClientPort, ClientPort, NULL) != NULL)
    {
        return STATUS_CONNECTION_REFUSED;
    }

    return STATUS_SUCCESS;
}

// Callback khi UserAgent đóng port hoặc bị kết thúc
static VOID FLTAPI PortDisconnectNotify(
    _In_opt_ PVOID ConnectionCookie)
{
    UNREFERENCED_PARAMETER(ConnectionCookie);

    if (gFilterHandle != NULL)
    {
        FltCloseClientPort(gFilterHandle, &gClientPort);
    }

    // Xả sạch các bản ghi cũ còn sót để phiên kết nối sau không nhận dữ liệu lỗi thời
    DriverComm_DrainQueue();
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

    UNREFERENCED_PARAMETER(PortCookie);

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
    ZwClose(threadHandle);
    threadHandle = NULL;

    if (!NT_SUCCESS(status))
    {
        gWorkerThreadObj = NULL;
        InterlockedExchange(&gWorkerStopFlag, 1);
        KeSetEvent(&gQueueEvent, IO_NO_INCREMENT, FALSE);
        DriverCleanupResources();
        return status;
    }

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