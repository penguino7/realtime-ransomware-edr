#ifndef _DRIVER_LISTENER_H_
#define _DRIVER_LISTENER_H_

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif

#include <windows.h>
#include <fltUser.h>
#include "RansomShared.h"

#ifdef __cplusplus
extern "C"
{
#endif

    // Callback nhận từng gói IRP_RECORD từ Kernel Minifilter.

    typedef void (*PFN_IRP_RECORD_CALLBACK)(
        _In_ const IRP_RECORD *Record,
        _In_opt_ void *Context);

    /* Thống kê trạng thái hoạt động của cổng giao tiếp */
    typedef struct _DRIVER_LISTENER_STATS
    {
        LONG64 MessagesReceived;
        LONG64 MessageErrors;
        LONG64 CommandsSent;
        HRESULT LastError;
        BOOLEAN Connected;
        BOOLEAN Running;
    } DRIVER_LISTENER_STATS, *PDRIVER_LISTENER_STATS;

    /* Kết nối tới Communication Port (\RansomAgentPort) ở chế độ Overlapped. */
    HRESULT DriverListener_Connect(void);

    /* Khởi chạy luồng nền liên tục nhận IRP_RECORD qua FilterGetMessage(). */
    HRESULT DriverListener_Start(
        _In_ PFN_IRP_RECORD_CALLBACK Callback,
        _In_opt_ void *Context);

    /* Ra hiệu dừng luồng lắng nghe (CancelIoEx) và chờ thoát hoàn toàn. */
    void DriverListener_Stop(void);

    /* Dừng luồng lắng nghe (nếu đang chạy) và đóng handle port. */
    void DriverListener_Disconnect(void);

    /* Gửi một COMMAND_RECORD đồng bộ xuống PortMessageNotify trong Driver. */
    HRESULT DriverListener_SendCommand(
        _In_ const COMMAND_RECORD *Command,
        _Out_writes_bytes_opt_(OutBufferSize) void *OutBuffer,
        _In_ DWORD OutBufferSize,
        _Out_opt_ DWORD *BytesReturned);

    // Chỉ gọi trước khi khởi chạy listener ở chế độ monitor.
    HRESULT DriverListener_EnableLifecycle(_Out_ USHORT *Version);
    HRESULT DriverListener_QueryStatus(_Out_ DWORD *OutDriverStatus);
    HRESULT DriverListener_BlockGid(_In_ ULONG GroupId);
    HRESULT DriverListener_UnblockGid(_In_ ULONG GroupId);

    /* Truy vấn trạng thái & bộ đếm hiện tại */
    void DriverListener_GetStats(_Out_ PDRIVER_LISTENER_STATS OutStats);
    BOOLEAN DriverListener_IsRunning(void);

#ifdef __cplusplus
}
#endif

#endif /* _DRIVER_LISTENER_H_ */
