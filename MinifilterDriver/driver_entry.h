#ifndef _DRIVER_ENTRY_H_
#define _DRIVER_ENTRY_H_

#include <fltKernel.h>
#include "RansomShared.h"

// Giới hạn số bản ghi IRP trong hàng đợi gửi lên User Mode
#define COMM_QUEUE_MAX_ITEMS 2048

// Nhãn 4 byte pool tag cho bộ nhớ hàng đợi giao tiếp
#define COMM_POOL_TAG 'MMOC'

// 0 nếu chưa kết nối hoặc phiên hiện tại không hỗ trợ loại sự kiện.
ULONGLONG DriverComm_GetSession(_In_ BOOLEAN LifecycleOnly);
NTSTATUS DriverComm_SendRecord(_In_ ULONGLONG Session, _In_ const IRP_RECORD *Record);

// Chỉ xếp hàng, không đợi UserAgent. Image phải ở vùng nhớ nonpaged.
VOID DriverComm_SendLifecycle(
    _In_ ULONGLONG Session, _In_ UCHAR Op, _In_ ULONG Pid, _In_ ULONG Gid,
    _In_ ULONG ParentPid, _In_reads_opt_(ImageChars) const WCHAR *Image,
    _In_ USHORT ImageChars);

#endif