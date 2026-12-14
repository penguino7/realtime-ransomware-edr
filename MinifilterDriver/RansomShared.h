#ifndef _RANSOM_SHARED_H_
#define _RANSOM_SHARED_H_

#ifdef _KERNEL_MODE
#include <fltKernel.h>
#else
#include <windows.h>
#endif

// Ép cho cpu không chèn byte rác vào struct
#pragma pack(push, 1)

// 1. Cấu hình Cổng Giao Tiếp (Communication Port) & Độ dài đường dẫn
#define RANSOM_PORT_NAME L"\\RansomAgentPort"
#define MAX_PATH_CHARS 260
#define RANSOM_PROTOCOL_IO 1
#define RANSOM_PROTOCOL_LIFECYCLE 2

// 2. Định nghĩa các loại thao tác I/O (Mã chuẩn hóa 1 byte)
#define OP_CREATE 1 // Thao tác tạo mới hoặc mở file
#define OP_WRITE 2  // Thao tác ghi dữ liệu vào file
#define OP_RENAME 3 // Thao tác đổi tên hoặc đổi đuôi file
#define OP_DELETE 4 // Thao tác xóa file
#define OP_READ 5   // Thao tác đọc dữ liệu từ file

// V2 dùng chung IRP_RECORD, chỉ bật khi UserAgent yêu cầu.
#define OP_PROCESS_CREATE 6
#define OP_PROCESS_EXIT   7
#define OP_GROUP_EXIT     8

// 3. Định nghĩa các lệnh từ User Agent gửi xuống Driver
#define CMD_BLOCK_GID 1    // Khóa toàn bộ I/O của cây tiến trình (GID)
#define CMD_UNBLOCK_GID 2  // Mở khóa GID khỏi danh sách đen
#define CMD_QUERY_STATUS 3 // Truy vấn trạng thái hoạt động của Driver
#define CMD_ENABLE_LIFECYCLE 4 // TargetGroupId = 0, trả về phiên bản ULONG.

// 4. Struct IRP_RECORD: Gói tin từ Kernel đẩy lên User Agent
// Xem Protocol.md để biết ý nghĩa các trường theo OperationType.
typedef struct _IRP_RECORD
{
    ULONG ProcessId;                   // PID, bằng 0 với GROUP_EXIT.
    ULONG GroupId;                     // GID của nhóm tiến trình.
    UCHAR OperationType;               // OP_*.
    float ShannonEntropy;              // Chỉ dùng cho I/O.
    LARGE_INTEGER DataLength;          // Số byte I/O hoặc PID cha với PROCESS_CREATE.
    LARGE_INTEGER Timestamp;           // Thời gian Windows, đơn vị 100 ns.
    WCHAR FilePath[MAX_PATH_CHARS];    // Đường dẫn file hoặc chương trình khi tạo tiến trình.
    WCHAR NewFilePath[MAX_PATH_CHARS]; // Chỉ dùng cho OP_RENAME.
} IRP_RECORD, *PIRP_RECORD;

// 5. Struct COMMAND_RECORD: Gói lệnh từ User Agent gửi xuống Kernel
// Dùng để ra lệnh cho Minifilter Driver chặn đứng hành vi độc hại
typedef struct _COMMAND_RECORD
{
    ULONG CommandType;   // CMD_*.
    ULONG TargetGroupId; // Bằng 0 với lệnh không nhắm tới GID.
} COMMAND_RECORD, *PCOMMAND_RECORD;

#pragma pack(pop)

// Khớp với định dạng little-endian <IIBfqq520s520s của PipeClient.
C_ASSERT(sizeof(IRP_RECORD) == 1069);
C_ASSERT(FIELD_OFFSET(IRP_RECORD, ProcessId) == 0);
C_ASSERT(FIELD_OFFSET(IRP_RECORD, GroupId) == 4);
C_ASSERT(FIELD_OFFSET(IRP_RECORD, OperationType) == 8);
C_ASSERT(FIELD_OFFSET(IRP_RECORD, ShannonEntropy) == 9);
C_ASSERT(FIELD_OFFSET(IRP_RECORD, DataLength) == 13);
C_ASSERT(FIELD_OFFSET(IRP_RECORD, Timestamp) == 21);
C_ASSERT(FIELD_OFFSET(IRP_RECORD, FilePath) == 29);
C_ASSERT(FIELD_OFFSET(IRP_RECORD, NewFilePath) == 549);
C_ASSERT(sizeof(COMMAND_RECORD) == 8);

static __inline BOOLEAN RansomIsFileOperation(UCHAR Op)
{
    return Op >= OP_CREATE && Op <= OP_READ;
}

static __inline BOOLEAN RansomIsLifecycleOperation(UCHAR Op)
{
    return Op == OP_PROCESS_CREATE || Op == OP_PROCESS_EXIT || Op == OP_GROUP_EXIT;
}

// Từ chối phiên bản lạ thay vì mặc định xử lý như V2.
static __inline BOOLEAN RansomIsOperationSupported(ULONG Version, UCHAR Op)
{
    if (Version == RANSOM_PROTOCOL_IO) return RansomIsFileOperation(Op);
    if (Version == RANSOM_PROTOCOL_LIFECYCLE) {
        return RansomIsFileOperation(Op) || RansomIsLifecycleOperation(Op);
    }
    return FALSE;
}

// GROUP_EXIT thuộc cả nhóm, không gắn với PID cuối cùng.
static __inline BOOLEAN RansomIsValidLifecycleRecord(_In_ const IRP_RECORD *Record)
{
    if (!Record->GroupId || Record->NewFilePath[0] != 0) return FALSE;
    if (Record->OperationType == OP_PROCESS_CREATE) {
        return Record->ProcessId != 0 && Record->DataLength.HighPart == 0 &&
               Record->FilePath[MAX_PATH_CHARS - 1] == 0;
    }
    if (Record->DataLength.QuadPart != 0 || Record->FilePath[0] != 0) return FALSE;
    if (Record->OperationType == OP_PROCESS_EXIT) return Record->ProcessId != 0;
    return Record->OperationType == OP_GROUP_EXIT && Record->ProcessId == 0;
}

// Chỉ PROCESS_CREATE được bổ sung FilePath sau khi khởi tạo.
static __inline BOOLEAN RansomInitLifecycleRecord(
    _Out_ PIRP_RECORD Record,
    _In_ UCHAR Op,
    _In_ ULONG Pid,
    _In_ ULONG Gid,
    _In_ ULONG ParentPid,
    _In_ LARGE_INTEGER Timestamp)
{
    RtlZeroMemory(Record, sizeof(*Record));
    Record->OperationType = Op;
    Record->ProcessId = Pid;
    Record->GroupId = Gid;
    Record->DataLength.QuadPart = ParentPid;
    Record->Timestamp = Timestamp;
    return RansomIsValidLifecycleRecord(Record);
}

#endif
