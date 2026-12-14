#ifndef _PROCESS_MANAGER_H_
#define _PROCESS_MANAGER_H_

#include <fltKernel.h>

// giá trị GID cho tiến trình hệ thống được bỏ qua
// hoặc tiến trình ko bao giờ nằm trong blacklist
#define GID_INVALID 0

// Nhãn 4 byte Pool Tag đánh dấu bộ nhớ được cấp phát động của 1 module Process Manager
#define PROC_POOL_TAG 'MCRP'

// Khởi tạo khóa Spinlock, các danh sách liên kết PID -> GID và Blacklist.
// Gọi 1 lần duy nhất bên trong DriverEntry.
NTSTATUS ProcessManager_Init(VOID);

// Thu hồi bộ nhớ đã cấp phát động cho bảng tiến trình và Blacklist
VOID ProcessManager_Cleanup(VOID);

// Hàm Callback đăng kí với ntoskrnl.exe
// CreateInfo != NULL: Tiến trình mới tạo -> cấp hoặc kế thừa GID.
// CreateInfo == NULL: Tiến trình vừa thoát -> xóa khỏi bảng theo dõi.
VOID ProcessNotifyCallback(
    _Inout_ PEPROCESS Process,
    _In_ HANDLE ProcessId,
    _Inout_opt_ PPS_CREATE_NOTIFY_INFO CreateInfo);

typedef struct _PROCESS_GROUP *PPROCESS_GROUP;

// Mỗi lần trả về một nhóm phải có đúng một lần EndIo.
PPROCESS_GROUP ProcessManager_BeginIo(
    _In_ ULONG ProcessId, _Out_ PULONG GroupId, _Out_ PBOOLEAN Blocked);
VOID ProcessManager_EndIo(_In_ PPROCESS_GROUP Group);

// Thêm hoặc gỡ một GroupId khỏi danh sách đen (gọi từ PortMessageNotify).
// - Block == TRUE:  Khóa toàn bộ I/O của GID này (CMD_BLOCK_GID).
// - Block == FALSE: Mở khóa GID (CMD_UNBLOCK_GID).
NTSTATUS ProcessManager_SetBlacklistGID(
    _In_ ULONG GroupId,
    _In_ BOOLEAN Block);
#endif