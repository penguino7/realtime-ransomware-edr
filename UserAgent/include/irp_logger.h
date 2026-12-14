#ifndef IRP_LOGGER_H
#define IRP_LOGGER_H

#include "event_queue.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct _IRP_LOGGER IRP_LOGGER;

typedef struct _IRP_LOGGER_STATS {
    LONG64 RowsWritten;
    LONG64 WriteErrors;
} IRP_LOGGER_STATS;

// Hàng đợi do main quản lý, logger chỉ đọc và ghi CSV.
HRESULT IrpLogger_Start(_In_ EVENT_QUEUE *Queue, _In_z_ const WCHAR *CsvFilePath,
                        _Out_ IRP_LOGGER **OutLogger);
BOOL IrpLogger_IsRunning(_In_ const IRP_LOGGER *Logger);

// Gọi sau EventQueue_Close để chờ ghi hết các bản ghi đã nhận.
void IrpLogger_Finish(_In_ IRP_LOGGER *Logger, _Out_ IRP_LOGGER_STATS *Stats);

#ifdef __cplusplus
}
#endif
#endif
