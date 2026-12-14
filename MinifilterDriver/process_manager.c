#include "process_manager.h"

#include "driver_entry.h"

struct _PROCESS_GROUP
{
    LIST_ENTRY ListEntry;
    ULONG GroupId;
    ULONG ActiveProcessCount;
    ULONG PendingIoCount;
    ULONGLONG ClosingSession; // Phiên V2 khi PID cuối thoát, giữ tới khi hết I/O.
};

typedef struct _PROCESS_NODE
{
    LIST_ENTRY ListEntry;
    ULONG ProcessId;
    PEPROCESS Identity; // Chỉ so sánh khi PID được dùng lại.
    PPROCESS_GROUP Group;
    BOOLEAN BreakInheritance;
} PROCESS_NODE, *PPROCESS_NODE;

// node lưu các Gid đang ở bị đưa vào black list
typedef struct _BLACKLIST_NODE
{
    LIST_ENTRY ListEntry;
    ULONG GroupId;
} BLACKLIST_NODE, *PBLACKLIST_NODE;

static LIST_ENTRY gProcessListHead;
static LIST_ENTRY gGroupListHead;
static LIST_ENTRY gBlacklistHead;
static KSPIN_LOCK gProcessLock;
static ULONG gNextGroupId = 0; // dùng AllocateUniqueGidLocked để tăng biến đếm này

// Vùng dùng KSPIN_LOCK
// tìm node theo PID
static PPROCESS_NODE FindProcessNodeLocked(_In_ ULONG ProcessId)
{
    PLIST_ENTRY currentNode = gProcessListHead.Flink;
    while (currentNode != &gProcessListHead)
    {
        PPROCESS_NODE node = CONTAINING_RECORD(currentNode, PROCESS_NODE, ListEntry);
        if (node->ProcessId == ProcessId)
        {
            return node;
        }
        currentNode = currentNode->Flink;
    }
    return NULL;
}

// tìm node trong BLACKLIST Gid
static PBLACKLIST_NODE FindBlackListNodeLocked(_In_ ULONG GroupId)
{
    PLIST_ENTRY currentNode = gBlacklistHead.Flink;
    while (currentNode != &gBlacklistHead)
    {
        PBLACKLIST_NODE node = CONTAINING_RECORD(currentNode, BLACKLIST_NODE, ListEntry);
        if (node->GroupId == GroupId)
        {
            return node;
        }
        currentNode = currentNode->Flink;
    }
    return NULL;
}

// hàm kiếm tra xem Gid đã thuộc về tiến trình nào chưa hoặc có nằm trong danh sách đen hay không
static BOOLEAN IsGroupIdInUseLocked(_In_ ULONG GroupId)
{
    // Nếu gid đang nằm trong blacklist -> ko được cấp gid đó
    if (FindBlackListNodeLocked(GroupId) != NULL)
    {
        return TRUE;
    }

    // Giữ cả GID đang chờ I/O sau khi PID cuối đã thoát.
    for (PLIST_ENTRY link = gGroupListHead.Flink; link != &gGroupListHead; link = link->Flink)
    {
        PPROCESS_GROUP group = CONTAINING_RECORD(link, struct _PROCESS_GROUP, ListEntry);
        if (group->GroupId == GroupId) return TRUE;
    }
    return FALSE;
}

// cấp gid mới nhất trừ GID_INVALID (0) và ko trùng các gid đang tồn tại

static ULONG AllocateUniqueGidLocked(VOID)
{
    ULONG candidate;
    do
    {
        gNextGroupId++;
        candidate = gNextGroupId;
    } while (candidate == GID_INVALID || IsGroupIdInUseLocked(candidate));

    return candidate;
}

// Hàm sánh không phân biệt chữ hoa/thường theo đúng số ký tự
static BOOLEAN EqualsInsensitiveN(
    _In_reads_(Count) const WCHAR *A,
    _In_reads_(Count) const WCHAR *B,
    _In_ USHORT Count)

{
    for (USHORT i = 0; i < Count; i++)
    {
        WCHAR ca = A[i];
        WCHAR cb = B[i];

        if (ca >= L'A' && ca <= L'Z')
        {
            ca += (L'a' - L'A');
        }
        if (cb >= L'A' && cb <= L'Z')
        {
            cb += (L'a' - L'A');
        }
        if (ca != cb)
        {
            return FALSE;
        }
    }
    return TRUE;
}

// Hàm kiểm tra xem đường dẫn của tiến trình có trùng với các đường dẫn tiến trình hệ thống chung ko
static BOOLEAN MatchesSystemImagePath(
    _In_opt_ PCUNICODE_STRING ImageFileName,
    _In_ PCUNICODE_STRING SystemRootPath,
    _In_ PCUNICODE_STRING VolumeWindowsPath)
{
    if (ImageFileName == NULL || ImageFileName->Buffer == NULL || ImageFileName->Length == 0)
    {
        return FALSE;
    }

    USHORT totalChars = ImageFileName->Length / sizeof(WCHAR);
    const WCHAR *buf = ImageFileName->Buffer;

    // Dạng 1: So khớp với "\SystemRoot\..."
    USHORT sysRootChars = SystemRootPath->Length / sizeof(WCHAR);
    if (totalChars == sysRootChars && EqualsInsensitiveN(buf, SystemRootPath->Buffer, sysRootChars))
    {
        return TRUE;
    }

    // Dạng 2: "\Device\HarddiskVolume" + toàn chữ số [0-9]+ + "\Windows\..."

    static const WCHAR volumePathPrefix[] = L"\\Device\\HarddiskVolume";

    USHORT volumePathPrefixChars = (USHORT)((sizeof(volumePathPrefix) / sizeof(WCHAR)) - 1);

    USHORT volumeRelChars = VolumeWindowsPath->Length / sizeof(WCHAR);

    // Cần ít nhất 1 chữ số cho số thứ tự của volume

    if (totalChars < volumePathPrefixChars + 1 + volumeRelChars)
    {
        return FALSE;
    }

    if (!EqualsInsensitiveN(buf, volumePathPrefix, volumePathPrefixChars))
    {
        return FALSE;
    }

    // phần giữa từ VolumePrefixChars tới trươcs VolumeRelativeChars bắt buộc chỉ được chứa chữ số
    USHORT suffixStart = totalChars - volumeRelChars;
    for (USHORT i = volumePathPrefixChars; i < suffixStart; i++)
    {
        if (buf[i] < L'0' || buf[i] > L'9')
        {
            return FALSE;
        }
    }
    return EqualsInsensitiveN(buf + suffixStart, VolumeWindowsPath->Buffer, volumeRelChars);
}

// Kiếm tra tiến trình core của hệ thống ( gọi ở PASSIVE_LEVEL trước khi vào SPINLOCK)
static BOOLEAN IsCoreSystemProcess(
    _In_ ULONG Pid,
    _In_opt_ PCUNICODE_STRING ImageFileName)
{
    if (Pid == 0 || Pid == 4)
    {
        return TRUE; // Idle (0) và System(4)
    }
    if (ImageFileName == NULL || ImageFileName->Length == 0)
    {
        return FALSE;
    }

    static UNICODE_STRING sysRootSmss = RTL_CONSTANT_STRING(L"\\SystemRoot\\System32\\smss.exe");
    static UNICODE_STRING volSmss = RTL_CONSTANT_STRING(L"\\Windows\\System32\\smss.exe");
    static UNICODE_STRING sysRootCsrss = RTL_CONSTANT_STRING(L"\\SystemRoot\\System32\\csrss.exe");
    static UNICODE_STRING volCsrss = RTL_CONSTANT_STRING(L"\\Windows\\System32\\csrss.exe");

    if (MatchesSystemImagePath(ImageFileName, &sysRootSmss, &volSmss) || MatchesSystemImagePath(ImageFileName, &sysRootCsrss, &volCsrss))
    {
        return TRUE;
    }
    return FALSE;
}

// Kiểm tra tiến trình bị ngắt kế thừa
static BOOLEAN IsInheritanceBreaker(_In_opt_ PCUNICODE_STRING ImageFileName)
{
    if (ImageFileName == NULL || ImageFileName->Length == 0)
    {
        return FALSE;
    }
    static UNICODE_STRING sysRootExplorer = RTL_CONSTANT_STRING(L"\\SystemRoot\\explorer.exe");
    static UNICODE_STRING volExplorer = RTL_CONSTANT_STRING(L"\\Windows\\explorer.exe");
    static UNICODE_STRING sysRootServices = RTL_CONSTANT_STRING(L"\\SystemRoot\\System32\\services.exe");
    static UNICODE_STRING volServices = RTL_CONSTANT_STRING(L"\\Windows\\System32\\services.exe");

    if (MatchesSystemImagePath(ImageFileName, &sysRootExplorer, &volExplorer) ||
        MatchesSystemImagePath(ImageFileName, &sysRootServices, &volServices))
    {
        return TRUE;
    }
    return FALSE;
}

NTSTATUS ProcessManager_Init(VOID)
{
    InitializeListHead(&gProcessListHead);
    InitializeListHead(&gGroupListHead);
    InitializeListHead(&gBlacklistHead);
    KeInitializeSpinLock(&gProcessLock);
    gNextGroupId = 0;

    return STATUS_SUCCESS;
}

VOID ProcessManager_Cleanup(VOID)
{
    KIRQL oldIrql;
    KeAcquireSpinLock(&gProcessLock, &oldIrql);

    // Dọn bảng ánh xạ giữa PID -> GID
    while (!IsListEmpty(&gProcessListHead))
    {
        PLIST_ENTRY currentNode = RemoveHeadList(&gProcessListHead);
        PPROCESS_NODE node = CONTAINING_RECORD(currentNode, PROCESS_NODE, ListEntry);
        ExFreePoolWithTag(node, PROC_POOL_TAG);
    }
    while (!IsListEmpty(&gGroupListHead))
    {
        PLIST_ENTRY link = RemoveHeadList(&gGroupListHead);
        PPROCESS_GROUP group = CONTAINING_RECORD(link, struct _PROCESS_GROUP, ListEntry);
        NT_ASSERT(group->PendingIoCount == 0);
        ExFreePoolWithTag(group, PROC_POOL_TAG);
    }
    // Don sạch danh sách Blacklist
    while (!IsListEmpty(&gBlacklistHead))
    {
        PLIST_ENTRY currentNode = RemoveHeadList(&gBlacklistHead);
        PBLACKLIST_NODE blNode = CONTAINING_RECORD(currentNode, BLACKLIST_NODE, ListEntry);
        ExFreePoolWithTag(blNode, PROC_POOL_TAG);
    }

    KeReleaseSpinLock(&gProcessLock, oldIrql);
}

// Chỉ gọi dưới gProcessLock. Nhóm rời danh sách khi cả hai bộ đếm về 0.
static PPROCESS_GROUP DetachFinishedGroupLocked(_In_ PPROCESS_GROUP Group)
{
    if (Group->ActiveProcessCount || Group->PendingIoCount) return NULL;

    DriverComm_SendLifecycle(Group->ClosingSession, OP_GROUP_EXIT, 0, Group->GroupId, 0, NULL, 0);
    RemoveEntryList(&Group->ListEntry);
    return Group;
}

static PPROCESS_GROUP RemoveProcessLocked(_In_ PPROCESS_NODE Node, _In_ ULONGLONG Session)
{
    PPROCESS_GROUP group = Node->Group;
    RemoveEntryList(&Node->ListEntry);
    DriverComm_SendLifecycle(Session, OP_PROCESS_EXIT, Node->ProcessId, group->GroupId, 0, NULL, 0);
    NT_ASSERT(group->ActiveProcessCount > 0);
    if (--group->ActiveProcessCount != 0) return NULL;

    group->ClosingSession = Session;
    return DetachFinishedGroupLocked(group);
}

VOID ProcessNotifyCallback(
    _Inout_ PEPROCESS Process,
    _In_ HANDLE ProcessId,
    _Inout_opt_ PPS_CREATE_NOTIFY_INFO CreateInfo)
{
    ULONG pid = HandleToULong(ProcessId);
    KIRQL oldIrql;
    PPROCESS_GROUP finished = NULL;
    ULONGLONG session = DriverComm_GetSession(TRUE);

    if (CreateInfo == NULL)
    {
        KeAcquireSpinLock(&gProcessLock, &oldIrql);
        PPROCESS_NODE node = FindProcessNodeLocked(pid);
        if (node && node->Identity == Process)
            finished = RemoveProcessLocked(node, session);
        else
            node = NULL;
        KeReleaseSpinLock(&gProcessLock, oldIrql);

        if (node) ExFreePoolWithTag(node, PROC_POOL_TAG);
        if (finished) ExFreePoolWithTag(finished, PROC_POOL_TAG);
        return;
    }

    if (!NT_SUCCESS(CreateInfo->CreationStatus) || IsCoreSystemProcess(pid, CreateInfo->ImageFileName))
        return;

    ULONG parentPid = HandleToULong(CreateInfo->ParentProcessId);
    PPROCESS_NODE node = ExAllocatePool2(POOL_FLAG_NON_PAGED, sizeof(*node), PROC_POOL_TAG);
    if (!node) return;
    node->ProcessId = pid;
    node->Identity = Process;
    node->BreakInheritance = IsInheritanceBreaker(CreateInfo->ImageFileName);

    // Sao chép tên trước khi nâng IRQL.
    WCHAR image[MAX_PATH_CHARS];
    USHORT chars = 0;
    if (session && CreateInfo->ImageFileName && CreateInfo->ImageFileName->Buffer)
    {
        chars = (USHORT)min(CreateInfo->ImageFileName->Length / sizeof(WCHAR), MAX_PATH_CHARS - 1);
        RtlCopyMemory(image, CreateInfo->ImageFileName->Buffer, chars * sizeof(WCHAR));
    }

    PPROCESS_GROUP candidate = ExAllocatePool2(POOL_FLAG_NON_PAGED, sizeof(*candidate), PROC_POOL_TAG);
    KeAcquireSpinLock(&gProcessLock, &oldIrql);
    PPROCESS_NODE existing = FindProcessNodeLocked(pid);
    if (existing && existing->Identity == Process)
    {
        KeReleaseSpinLock(&gProcessLock, oldIrql);
        if (candidate) ExFreePoolWithTag(candidate, PROC_POOL_TAG);
        ExFreePoolWithTag(node, PROC_POOL_TAG);
        return;
    }
    if (existing) finished = RemoveProcessLocked(existing, session);

    PPROCESS_NODE parent = FindProcessNodeLocked(parentPid);
    if (parent && !parent->BreakInheritance)
    {
        node->Group = parent->Group;
    }
    else if (candidate)
    {
        candidate->GroupId = AllocateUniqueGidLocked();
        InsertTailList(&gGroupListHead, &candidate->ListEntry);
        node->Group = candidate;
        candidate = NULL;
    }

    if (node->Group)
    {
        node->Group->ActiveProcessCount++;
        InsertTailList(&gProcessListHead, &node->ListEntry);
        DriverComm_SendLifecycle(session, OP_PROCESS_CREATE, pid, node->Group->GroupId,
                                 parentPid, chars ? image : NULL, chars);
        node = NULL; // Danh sách đã nhận quyền sở hữu.
    }
    KeReleaseSpinLock(&gProcessLock, oldIrql);

    if (existing) ExFreePoolWithTag(existing, PROC_POOL_TAG);
    if (finished) ExFreePoolWithTag(finished, PROC_POOL_TAG);
    if (candidate) ExFreePoolWithTag(candidate, PROC_POOL_TAG);
    if (node) ExFreePoolWithTag(node, PROC_POOL_TAG);
}

PPROCESS_GROUP ProcessManager_BeginIo(
    _In_ ULONG ProcessId, _Out_ PULONG GroupId, _Out_ PBOOLEAN Blocked)
{
    KIRQL oldIrql;
    PPROCESS_GROUP group = NULL;
    *GroupId = GID_INVALID;
    *Blocked = FALSE;

    // Tra PID và giữ nhóm trong cùng một lần khóa.
    KeAcquireSpinLock(&gProcessLock, &oldIrql);
    PPROCESS_NODE node = FindProcessNodeLocked(ProcessId);
    if (node)
    {
        *GroupId = node->Group->GroupId;
        *Blocked = FindBlackListNodeLocked(*GroupId) != NULL;
        if (!*Blocked)
        {
            group = node->Group;
            group->PendingIoCount++;
        }
    }
    KeReleaseSpinLock(&gProcessLock, oldIrql);
    return group;
}

VOID ProcessManager_EndIo(_In_ PPROCESS_GROUP Group)
{
    KIRQL oldIrql;
    KeAcquireSpinLock(&gProcessLock, &oldIrql);
    NT_ASSERT(Group->PendingIoCount > 0);
    Group->PendingIoCount--;
    PPROCESS_GROUP finished = DetachFinishedGroupLocked(Group);
    KeReleaseSpinLock(&gProcessLock, oldIrql);
    if (finished) ExFreePoolWithTag(finished, PROC_POOL_TAG);
}

// hàm thêm / gỡ blacklist node
NTSTATUS ProcessManager_SetBlacklistGID(
    _In_ ULONG GroupId,
    _In_ BOOLEAN Block)

{
    if (GroupId == GID_INVALID)
    {
        return STATUS_INVALID_PARAMETER;
    }

    KIRQL oldIrql;
    // thêm blacklist node
    if (Block)
    {
        PBLACKLIST_NODE newBlacklistNode = (PBLACKLIST_NODE)ExAllocatePool2(
            POOL_FLAG_NON_PAGED,
            sizeof(BLACKLIST_NODE),
            PROC_POOL_TAG);

        if (newBlacklistNode == NULL)
        {
            return STATUS_INSUFFICIENT_RESOURCES;
        }

        newBlacklistNode->GroupId = GroupId;
        // Nếu BlacklistNode đó chưa tồn tại
        KeAcquireSpinLock(&gProcessLock, &oldIrql);
        if (FindBlackListNodeLocked(GroupId) == NULL)
        {
            InsertTailList(&gBlacklistHead, &newBlacklistNode->ListEntry);
            newBlacklistNode = NULL;
        }
        KeReleaseSpinLock(&gProcessLock, oldIrql);

        // Nếu GID đã có sẵn trong BlackListNode từ trước -> giải phóng node thừa

        if (newBlacklistNode != NULL)
        {
            ExFreePoolWithTag(newBlacklistNode, PROC_POOL_TAG);
        }
    }
    else
    {
        PBLACKLIST_NODE target = NULL;

        KeAcquireSpinLock(&gProcessLock, &oldIrql);
        target = FindBlackListNodeLocked(GroupId);
        if (target != NULL)
        {
            RemoveEntryList(&target->ListEntry);
        }
        KeReleaseSpinLock(&gProcessLock, oldIrql);

        if (target != NULL)
        {
            ExFreePoolWithTag(target, PROC_POOL_TAG);
        }
    }
    return STATUS_SUCCESS;
}
