#ifndef _IRP_LOGGER_H_
#define _IRP_LOGGER_H_

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif

#include <windows.h>
#include "RansomShared.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Dung lượng Ring Buffer trong User-Mode (~34 MB cho 32768 gói IRP_RECORD) */
#define IRP_LOGGER_RING_CAPACITY 32768

/* Bộ đếm thống kê để main.c đọc hiển thị realtime mỗi giây */
typedef struct _IRP_LOGGER_STATS {
    LONG64 TotalPushed;
    LONG64 RowsWritten;
    LONG64 DroppedFull;
    LONG64 WriteErrors;
    LONG64 CountCreate;
    LONG64 CountWrite;
    LONG64 CountRename;
    LONG64 CountDelete;
    LONG64 CountRead;
    LONG64 CountOther;
    LONG CurrentQueued;
} IRP_LOGGER_STATS, *PIRP_LOGGER_STATS;

/*
 * Khởi tạo file CSV (UTF-8), cấp phát Ring Buffer và chạy Writer Thread nền.
 * Nếu Verbose == TRUE, Writer Thread sẽ in tóm tắt từng sự kiện ra Console.
 */
HRESULT IrpLogger_Start(_In_z_ const WCHAR *CsvFilePath, _In_ BOOLEAN Verbose);

/*
 * Đẩy 1 IRP_RECORD vào Ring Buffer (< 1 us, không chạm I/O đĩa).
 * Có thể gọi trực tiếp từ callback của driver_listener.
 */
void IrpLogger_Push(_In_ const IRP_RECORD *Record);

/*
 * Dừng Writer Thread, xả (drain) sạch toàn bộ các gói còn trong Ring Buffer
 * xuống đĩa, fflush và đóng file CSV an toàn.
 */
void IrpLogger_Shutdown(void);

/* Lấy bản sao thống kê hiện tại (thread-safe). */
void IrpLogger_GetStats(_Out_ PIRP_LOGGER_STATS OutStats);

#ifdef __cplusplus
}
#endif

#endif /* _IRP_LOGGER_H_ */
