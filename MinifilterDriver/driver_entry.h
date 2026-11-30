#ifndef _DRIVER_ENTRY_H_
#define _DRIVER_ENTRY_H_

#include <fltKernel.h>
#include "RansomShared.h"

// Giới hạn số bản ghi IRP trong hàng đợi gửi lên User Mode
#define COMM_QUEUE_MAX_ITEMS 2048

// Nhãn 4 byte pool tag cho bộ nhớ hàng đợi giao tiếp
#define COMM_POOL_TAG 'MMOC'

// Sao chép IRP_RECORD vào hàng đợi và đánh thức Worker Thread gửi qua Communication Port lên User mode
// Worker Thread là luồng chạy ngầm riêng biệt do driver tạo ra , luôn chạy ở mức an toàn nhất ( IRQL = 0)
// chuyên đi lấy dữ liệu từ hàng đợi và gửi lên user mode

NTSTATUS DriverComm_SendRecord(_In_ const IRP_RECORD *Record);
#endif