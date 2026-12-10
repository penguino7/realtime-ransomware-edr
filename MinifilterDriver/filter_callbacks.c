#include "filter_callbacks.h"
#include "driver_entry.h"
#include "process_manager.h"
#include "entropy.h"
#include "RansomShared.h"

// cấu trúc của pre operation gửi tới post operation
typedef struct _FILTER_IO_CONTEXT
{
    IRP_RECORD Record;
    PFLT_FILE_NAME_INFORMATION NameInfo;
    BOOLEAN DeleteOnClose;
} FILTER_IO_CONTEXT, *PFILTER_IO_CONTEXT;

// Hàm dọn dẹp chung cho tất cả Pre-op , được gọi sau ghi gửi xog bản ghi hoặc driver unload
//-> phải dọn dẹp nếu ko non page sẽ ngày càng đầy -> tốn bộ nhớ

static VOID FilterFreeContext(_In_opt_ PFILTER_IO_CONTEXT Ctx)
{
    if (Ctx == NULL)
    {
        return;
    }

    if (Ctx->NameInfo != NULL)
    {
        FltReleaseFileNameInformation(Ctx->NameInfo);
        Ctx->NameInfo = NULL;
    }

    ExFreePoolWithTag(Ctx, FILTER_POOL_TAG);
}

// hàm sao chép chuỗi UNICODE_STRING ( chuỗi ko có ký tự '\0' ở cuối )
//  sang mảng WCHAR cố định , luôn có ký tự kết thúc '\0', chống tràn mảng

static VOID FilterCopyUnicodeString(
    _In_opt_ const UNICODE_STRING *Src,
    _Out_writes_(MaxChars) PWCHAR Dest,
    _In_ ULONG MaxChars)
{
    ULONG srcChars;
    ULONG copyChars;

    if (Dest == NULL || MaxChars == 0)
    {
        return;
    }

    if (Src == NULL || Src->Buffer == NULL || Src->Length == 0)
    {
        Dest[0] = L'\0';
        return;
    }
    srcChars = Src->Length / sizeof(WCHAR);
    copyChars = (srcChars < (MaxChars - 1)) ? srcChars : (MaxChars - 1);

    if (copyChars > 0)
    {
        RtlCopyMemory(Dest, Src->Buffer, copyChars * sizeof(WCHAR));
    }
    Dest[copyChars] = L'\0';
}

// Hàm kiếm tra trước khi chuyển gói IRP xuống tầng dưới
static BOOLEAN FilterCommonPreCheck(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _Out_ PULONG OutPid,
    _Out_ PULONG OutGid,
    _Out_ PFLT_PREOP_CALLBACK_STATUS OutStatus)
{
    ULONG pid;
    ULONG gid;

    *OutPid = 0;
    *OutGid = GID_INVALID;
    *OutStatus = FLT_PREOP_SUCCESS_NO_CALLBACK;

    // 1.Bỏ qua I/O xuất phát từ kernel mode
    if (Data->RequestorMode == KernelMode)
    {
        return FALSE;
    }

    // 2.Tra gid & chặn blacklist trước -> ở mọi mức irql , chặn cả fast i/o và nested i/o
    pid = FltGetRequestorProcessId(Data);
    gid = ProcessManager_GetGidByPid(pid);

    if (gid == GID_INVALID)
    {
        return FALSE;
    }

    if (ProcessManager_IsGidBlacklisted(gid))
    {
        Data->IoStatus.Status = STATUS_ACCESS_DENIED;
        Data->IoStatus.Information = 0;
        *OutStatus = FLT_PREOP_COMPLETE;
        return FALSE;
    }

    // 3. Lọc an toàn để thu thập log
    // Nếu là Fast I/O thì ép sang IRP
    if (FLT_IS_FASTIO_OPERATION(Data))
    {
        *OutStatus = FLT_PREOP_DISALLOW_FASTIO;
        return FALSE;
    }
    // Các thao tác khác ko phải irp -> bỏ qua
    if (!FLT_IS_IRP_OPERATION(Data))
    {
        return FALSE;
    }
    if (FlagOn(Data->Iopb->IrpFlags, IRP_PAGING_IO))
    {
        return FALSE;
    }

    if (IoGetTopLevelIrp() != NULL || KeGetCurrentIrql() > APC_LEVEL)
    {
        return FALSE;
    }

    *OutPid = pid;
    *OutGid = gid;
    return TRUE;
}

// Hàm lấy con trỏ vùng nhớ kernel hợp lệ để đọc dữ liệu của IRP Read/Write cho việc tính entropy
static PUCHAR FilterMapDataBuffer(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _In_ BOOLEAN LockIfNeed,
    _Out_ PULONG Outlength)
{
    NTSTATUS status;
    PMDL *mdlAddressPtr = NULL;
    PVOID *bufferPtr = NULL;
    PULONG lengthPtr = NULL;
    PUCHAR mappedAddress = NULL;

    *Outlength = 0;
    // Không có user buffer -> ko khóa trang ram lại được
    if (FlagOn(Data->Iopb->MinorFunction, IRP_MN_MDL))
    {
        return NULL;
    }

    status = FltDecodeParameters(Data, &mdlAddressPtr, &bufferPtr, &lengthPtr, NULL);
    if (!NT_SUCCESS(status) ||
        mdlAddressPtr == NULL ||
        bufferPtr == NULL ||
        lengthPtr == NULL ||
        *lengthPtr == 0)
    {
        return NULL;
    }

    // Nếu MDL đã có sẵn -> ánh xạ sang địa chỉ kernel
    if (*mdlAddressPtr != NULL)
    {
        mappedAddress = (PUCHAR)MmGetSystemAddressForMdlSafe(*mdlAddressPtr, NormalPagePriority);
        if (mappedAddress == NULL)
        {
            return NULL;
        }

        *Outlength = *lengthPtr;
        return mappedAddress;
    }

    // có sẵn system buffer -> dùng trực tiếp
    if (FLT_IS_SYSTEM_BUFFER(Data))
    {
        if (*bufferPtr == NULL)
        {
            return NULL;
        }

        *Outlength = *lengthPtr;
        return (PUCHAR)(*bufferPtr);
    }

    // Nếu là user buffer thông thường -> khóa trang ram tạo mdl và ánh xạ sang địa chỉ kernel
    if (!LockIfNeed || KeGetCurrentIrql() > APC_LEVEL)
    {
        return NULL;
    }

    // khóa trang ram ở user mode -> chuyển thành mdl
    status = FltLockUserBuffer(Data);

    if (!NT_SUCCESS(status) || *mdlAddressPtr == NULL)
    {
        return NULL;
    }
    mappedAddress = (PUCHAR)MmGetSystemAddressForMdlSafe(*mdlAddressPtr, NormalPagePriority);

    if (mappedAddress == NULL)
    {
        return NULL;
    }

    *Outlength = *lengthPtr;
    return mappedAddress;
}

// hàm dùng chung cho các hàm callbacks pre operation
// dùng để cấp phát non page , lấy tên file và điền các thông tin chung

static PFILTER_IO_CONTEXT FilterCreateIoContext(
    _In_ PFLT_CALLBACK_DATA Data,
    _In_ ULONG Pid,
    _In_ ULONG Gid,
    _In_ UCHAR OperationType,
    _In_ BOOLEAN KeepNameInfo)
{
    NTSTATUS status;
    PFLT_FILE_NAME_INFORMATION nameInfo = NULL;
    PFILTER_IO_CONTEXT ctx = NULL;

    status = FltGetFileNameInformation(
        Data,
        FLT_FILE_NAME_NORMALIZED | FLT_FILE_NAME_QUERY_DEFAULT,
        &nameInfo);

    if (!NT_SUCCESS(status) || nameInfo == NULL)
    {
        return NULL;
    }

    ctx = (PFILTER_IO_CONTEXT)ExAllocatePool2(
        POOL_FLAG_NON_PAGED,
        sizeof(FILTER_IO_CONTEXT),
        FILTER_POOL_TAG);

    if (ctx == NULL)
    {
        FltReleaseFileNameInformation(nameInfo);
        return NULL;
    }
    ctx->Record.ProcessId = Pid;
    ctx->Record.GroupId = Gid;
    ctx->Record.OperationType = OperationType;
    ctx->Record.ShannonEntropy = -1.0f;
    KeQuerySystemTimePrecise(&ctx->Record.Timestamp);
    FilterCopyUnicodeString(&nameInfo->Name, ctx->Record.FilePath, MAX_PATH_CHARS);

    if (KeepNameInfo)
    {
        ctx->NameInfo = nameInfo;
    }
    else
    {
        FltReleaseFileNameInformation(nameInfo);
        ctx->NameInfo = NULL;
    }
    return ctx;
}

// Pre Create Operation Callback
static FLT_PREOP_CALLBACK_STATUS FLTAPI MiniPreCreate(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _Outptr_result_maybenull_ PVOID *CompletionContext)
{
    ULONG pid;
    ULONG gid;
    FLT_PREOP_CALLBACK_STATUS earlyStatus;
    ULONG options;
    ULONG createDisposition;
    ULONG createOptions;
    ACCESS_MASK desiredAccess;
    BOOLEAN hasDataAccess;
    BOOLEAN isDeleteClose;
    PFILTER_IO_CONTEXT ctx;

    UNREFERENCED_PARAMETER(FltObjects);
    *CompletionContext = NULL;

    if (!FilterCommonPreCheck(Data, &pid, &gid, &earlyStatus))
    {
        return earlyStatus;
    }

    options = Data->Iopb->Parameters.Create.Options;
    createDisposition = (options >> 24) & 0xFF;
    createOptions = options & 0x00FFFFFF;

    if (FlagOn(createOptions, FILE_DIRECTORY_FILE))
    {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }

    if (Data->Iopb->Parameters.Create.SecurityContext == NULL)
    {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }

    desiredAccess = Data->Iopb->Parameters.Create.SecurityContext->DesiredAccess;
    hasDataAccess = (FlagOn(desiredAccess, FILE_READ_DATA | FILE_WRITE_DATA | FILE_APPEND_DATA) != 0);
    isDeleteClose = (FlagOn(createOptions, FILE_DELETE_ON_CLOSE) != 0);

    if (!hasDataAccess && !isDeleteClose)
    {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }

    switch (createDisposition)
    {
    case FILE_SUPERSEDE:
    case FILE_OPEN:
    case FILE_CREATE:
    case FILE_OPEN_IF:
    case FILE_OVERWRITE:
    case FILE_OVERWRITE_IF:
        break;
    default:
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }

    ctx = FilterCreateIoContext(Data, pid, gid, OP_CREATE, TRUE);
    if (ctx == NULL)
    {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }

    ctx->DeleteOnClose = isDeleteClose;
    *CompletionContext = ctx;
    return FLT_PREOP_SUCCESS_WITH_CALLBACK;
}
// Safe Post Create-> chạy ở IRQL <= APC_LEVEL
static FLT_POSTOP_CALLBACK_STATUS FLTAPI SafePostCreate(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _In_opt_ PVOID CompletionContext,
    _In_ FLT_POST_OPERATION_FLAGS Flags)
{
    PFILTER_IO_CONTEXT ctx = (PFILTER_IO_CONTEXT)CompletionContext;
    BOOLEAN isDir = FALSE;
    NTSTATUS status;
    PFLT_FILE_NAME_INFORMATION tunneledNameInfo = NULL;
    UNREFERENCED_PARAMETER(Flags);

    // kiếm tra xem con trỏ ctx có bị rỗng ko
    if (ctx == NULL)
    {
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    status = FltIsDirectory(FltObjects->FileObject, FltObjects->Instance, &isDir);

    if (!NT_SUCCESS(status) || isDir)
    {
        FilterFreeContext(ctx);
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    // chuẩn hóa lại tên dài nếu xảy ra file name tunneling
    if (ctx->NameInfo != NULL)
    {
        status = FltGetTunneledName(Data, ctx->NameInfo, &tunneledNameInfo);
        if (NT_SUCCESS(status) && tunneledNameInfo != NULL)
        {
            FilterCopyUnicodeString(&tunneledNameInfo->Name, ctx->Record.FilePath, MAX_PATH_CHARS);
            FltReleaseFileNameInformation(tunneledNameInfo);
        }
    }

    // Nếu mà create có file delete on close -> gói irp đó là operation delete
    ctx->Record.OperationType = ctx->DeleteOnClose ? OP_DELETE : OP_CREATE;

    // Đẩy Record lên cho user agent và giải phòng vùng nhớ
    (VOID) DriverComm_SendRecord(&ctx->Record);
    FilterFreeContext(ctx);
    return FLT_POSTOP_FINISHED_PROCESSING;
}

// post create operation callback
static FLT_POSTOP_CALLBACK_STATUS FLTAPI MiniPostCreate(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _In_opt_ PVOID CompletionContext,
    _In_ FLT_POST_OPERATION_FLAGS Flags)
{
    PFILTER_IO_CONTEXT ctx = (PFILTER_IO_CONTEXT)CompletionContext;
    FLT_POSTOP_CALLBACK_STATUS reStatus = FLT_POSTOP_FINISHED_PROCESSING;
    if (ctx == NULL)
    {
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    if (FlagOn(Flags, FLTFL_POST_OPERATION_DRAINING))
    {
        FilterFreeContext(ctx);
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    if (!NT_SUCCESS(Data->IoStatus.Status) || Data->IoStatus.Status == STATUS_REPARSE)
    {
        FilterFreeContext(ctx);
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    if (!FltDoCompletionProcessingWhenSafe(
            Data,
            FltObjects,
            CompletionContext,
            Flags,
            SafePostCreate,
            &reStatus))
    {
        FilterFreeContext(ctx);
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    return reStatus;
}

// pre write operation callback

static FLT_PREOP_CALLBACK_STATUS FLTAPI MiniPreWrite(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _Outptr_result_maybenull_ PVOID *CompletionContext)
{
    ULONG pid;
    ULONG gid;
    FLT_PREOP_CALLBACK_STATUS earlyStatus;
    PFILTER_IO_CONTEXT ctx;
    PUCHAR mappedBuf;
    ULONG bufLen = 0;
    ULONG sampleLen;

    UNREFERENCED_PARAMETER(FltObjects);
    *CompletionContext = NULL;

    if (!FilterCommonPreCheck(Data, &pid, &gid, &earlyStatus))
    {
        return earlyStatus;
    }

    if (Data->Iopb->Parameters.Write.Length == 0)
    {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }

    ctx = FilterCreateIoContext(Data, pid, gid, OP_WRITE, FALSE);
    if (ctx == NULL)
    {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }

    // lấy địa chỉ con trỏ của buffer ở kernle để tính shannon entropy

    mappedBuf = FilterMapDataBuffer(Data, TRUE, &bufLen);

    if (mappedBuf != NULL && bufLen > 0)
    {
        sampleLen = (bufLen < ENTROPY_SIZE) ? bufLen : ENTROPY_SIZE;
        ctx->Record.ShannonEntropy = CalculateShannonEntropy(mappedBuf, sampleLen);
    }

    *CompletionContext = ctx;
    return FLT_PREOP_SUCCESS_WITH_CALLBACK;
}

// Post Write Operation Callback

static FLT_POSTOP_CALLBACK_STATUS FLTAPI MiniPostWrite(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _In_opt_ PVOID CompletionContext,
    _In_ FLT_POST_OPERATION_FLAGS Flags)
{
    PFILTER_IO_CONTEXT ctx = (PFILTER_IO_CONTEXT)CompletionContext;
    UNREFERENCED_PARAMETER(FltObjects);

    if (ctx == NULL)
    {
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    if (FlagOn(Flags, FLTFL_POST_OPERATION_DRAINING) ||
        !NT_SUCCESS(Data->IoStatus.Status) ||
        Data->IoStatus.Information == 0)
    {
        FilterFreeContext(ctx);
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    ctx->Record.DataLength.QuadPart = (LONGLONG)Data->IoStatus.Information;

    // gửi irp lên user agent
    (VOID) DriverComm_SendRecord(&ctx->Record);
    FilterFreeContext(ctx);
    return FLT_POSTOP_FINISHED_PROCESSING;
}

// 2 hàm callback pre và post read operation
// pre callback
static FLT_PREOP_CALLBACK_STATUS FLTAPI MiniPreRead(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _Outptr_result_maybenull_ PVOID *CompletionContext)
{
    ULONG pid;
    ULONG gid;
    FLT_PREOP_CALLBACK_STATUS earlyStatus;
    PFILTER_IO_CONTEXT ctx;
    UNREFERENCED_PARAMETER(FltObjects);
    *CompletionContext = NULL;

    // Chặn chung
    if (!FilterCommonPreCheck(Data, &pid, &gid, &earlyStatus))
    {
        return earlyStatus;
    }
    if (Data->Iopb->Parameters.Read.Length == 0)
    {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }

    // tạo context
    ctx = FilterCreateIoContext(Data, pid, gid, OP_READ, FALSE);

    if (ctx == NULL)
    {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }
    // khóa buffer khi đọc từ byteoffset = 0
    if (Data->Iopb->Parameters.Read.ByteOffset.QuadPart == 0 &&
        !FlagOn(Data->Iopb->MinorFunction, IRP_MN_MDL) &&
        !FLT_IS_SYSTEM_BUFFER(Data) &&
        Data->Iopb->Parameters.Read.MdlAddress == NULL)
    {
        (VOID) FltLockUserBuffer(Data);
    }

    *CompletionContext = ctx;
    return FLT_PREOP_SUCCESS_WITH_CALLBACK;
}
// post callback
static FLT_POSTOP_CALLBACK_STATUS FLTAPI SafePostRead(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _In_opt_ PVOID CompletionContext,
    _In_ FLT_POST_OPERATION_FLAGS Flags)
{
    PFILTER_IO_CONTEXT ctx = (PFILTER_IO_CONTEXT)CompletionContext;
    PUCHAR mappedBuf;
    ULONG bufLen = 0;
    ULONG_PTR byteRead;
    ULONG actualBytes;
    ULONG sampleLen;

    UNREFERENCED_PARAMETER(FltObjects);
    UNREFERENCED_PARAMETER(Flags);

    if (ctx == NULL)
    {
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    byteRead = Data->IoStatus.Information;

    mappedBuf = FilterMapDataBuffer(Data, FALSE, &bufLen);
    if (mappedBuf != NULL && bufLen > 0 && byteRead > 0)
    {
        actualBytes = (byteRead < (ULONG_PTR)bufLen) ? (ULONG)byteRead : bufLen;
        sampleLen = (actualBytes < ENTROPY_SIZE) ? actualBytes : ENTROPY_SIZE;
        ctx->Record.ShannonEntropy = CalculateShannonEntropy(mappedBuf, sampleLen);
    }

    ctx->Record.DataLength.QuadPart = (LONGLONG)byteRead;

    (VOID) DriverComm_SendRecord(&ctx->Record);
    FilterFreeContext(ctx);
    return FLT_POSTOP_FINISHED_PROCESSING;
}

static FLT_POSTOP_CALLBACK_STATUS FLTAPI MiniPostRead(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _In_opt_ PVOID CompletionContext,
    _In_ FLT_POST_OPERATION_FLAGS Flags)
{
    PFILTER_IO_CONTEXT ctx = (PFILTER_IO_CONTEXT)CompletionContext;
    FLT_POSTOP_CALLBACK_STATUS retStatus = FLT_POSTOP_FINISHED_PROCESSING;

    if (ctx == NULL)
    {
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    if (FlagOn(Flags, FLTFL_POST_OPERATION_DRAINING) || !NT_SUCCESS(Data->IoStatus.Status) ||
        Data->IoStatus.Information == 0)
    {
        FilterFreeContext(ctx);
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    // nếu đọc ngoài offset 0 -> ko cần tính entropy
    if (Data->Iopb->Parameters.Read.ByteOffset.QuadPart != 0)
    {
        ctx->Record.DataLength.QuadPart = (LONGLONG)Data->IoStatus.Information;
        (VOID) DriverComm_SendRecord(&ctx->Record);
        FilterFreeContext(ctx);
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    if (!FltDoCompletionProcessingWhenSafe(
            Data,
            FltObjects,
            CompletionContext,
            Flags,
            SafePostRead,
            &retStatus))
    {
        FilterFreeContext(ctx);
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    return retStatus;
}

// pre set information call back

static FLT_PREOP_CALLBACK_STATUS FLTAPI MiniPreSetInformation(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _Outptr_result_maybenull_ PVOID *CompletionContext)
{
    ULONG pid;
    ULONG gid;
    FLT_PREOP_CALLBACK_STATUS earlyStatus;
    FILE_INFORMATION_CLASS infoClass;
    ULONG bufLen;
    PVOID infoBuf;
    PFILTER_IO_CONTEXT ctx = NULL;

    *CompletionContext = NULL;

    if (!FilterCommonPreCheck(Data, &pid, &gid, &earlyStatus))
    {
        return earlyStatus;
    }

    infoClass = Data->Iopb->Parameters.SetFileInformation.FileInformationClass;
    bufLen = Data->Iopb->Parameters.SetFileInformation.Length;
    infoBuf = Data->Iopb->Parameters.SetFileInformation.InfoBuffer;

    if (infoBuf == NULL)
    {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }

    switch (infoClass)
    {
    case FileRenameInformation:
    case FileRenameInformationEx:
    {
        PFILE_RENAME_INFORMATION renameInfo = (PFILE_RENAME_INFORMATION)infoBuf;
        PFLT_FILE_NAME_INFORMATION destNameInfo = NULL;
        NTSTATUS status;

        const ULONG renameHeaderSize = (ULONG)FIELD_OFFSET(FILE_RENAME_INFORMATION, FileName);
        if (bufLen < renameHeaderSize ||
            renameInfo->FileNameLength == 0 ||
            renameInfo->FileNameLength > bufLen - renameHeaderSize)
        {
            return FLT_PREOP_SUCCESS_NO_CALLBACK;
        }

        status = FltGetDestinationFileNameInformation(
            FltObjects->Instance,
            FltObjects->FileObject,
            renameInfo->RootDirectory,
            renameInfo->FileName,
            renameInfo->FileNameLength,
            FLT_FILE_NAME_NORMALIZED | FLT_FILE_NAME_QUERY_DEFAULT,
            &destNameInfo);
        if (!NT_SUCCESS(status) || destNameInfo == NULL)
        {
            return FLT_PREOP_SUCCESS_NO_CALLBACK;
        }

        ctx = FilterCreateIoContext(Data, pid, gid, OP_RENAME, FALSE);
        if (ctx == NULL)
        {
            FltReleaseFileNameInformation(destNameInfo);
            return FLT_PREOP_SUCCESS_NO_CALLBACK;
        }

        FilterCopyUnicodeString(&destNameInfo->Name, ctx->Record.NewFilePath, MAX_PATH_CHARS);
        FltReleaseFileNameInformation(destNameInfo);
        break;
    }

    case FileDispositionInformation:
    {
        PFILE_DISPOSITION_INFORMATION dispInfo = (PFILE_DISPOSITION_INFORMATION)infoBuf;
        if (bufLen < sizeof(FILE_DISPOSITION_INFORMATION) || !dispInfo->DeleteFile)
        {
            return FLT_PREOP_SUCCESS_NO_CALLBACK;
        }

        ctx = FilterCreateIoContext(Data, pid, gid, OP_DELETE, FALSE);
        break;
    }

    case FileDispositionInformationEx:
    {
        PFILE_DISPOSITION_INFORMATION_EX dispExInfo = (PFILE_DISPOSITION_INFORMATION_EX)infoBuf;
        if (bufLen < sizeof(FILE_DISPOSITION_INFORMATION_EX) ||
            !FlagOn(dispExInfo->Flags, FILE_DISPOSITION_DELETE))
        {
            return FLT_PREOP_SUCCESS_NO_CALLBACK;
        }

        ctx = FilterCreateIoContext(Data, pid, gid, OP_DELETE, FALSE);
        break;
    }

    default:
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }

    if (ctx == NULL)
    {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }

    *CompletionContext = ctx;
    return FLT_PREOP_SUCCESS_WITH_CALLBACK;
}

// Post SetInformation Operation Callback (Xác nhận Rename / Delete thành công mới gửi)
static FLT_POSTOP_CALLBACK_STATUS FLTAPI MiniPostSetInformation(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _In_opt_ PVOID CompletionContext,
    _In_ FLT_POST_OPERATION_FLAGS Flags)
{
    PFILTER_IO_CONTEXT ctx = (PFILTER_IO_CONTEXT)CompletionContext;

    UNREFERENCED_PARAMETER(FltObjects);

    if (ctx == NULL)
    {
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    if (FlagOn(Flags, FLTFL_POST_OPERATION_DRAINING) ||
        !NT_SUCCESS(Data->IoStatus.Status))
    {
        FilterFreeContext(ctx);
        return FLT_POSTOP_FINISHED_PROCESSING;
    }

    (VOID) DriverComm_SendRecord(&ctx->Record);
    FilterFreeContext(ctx);
    return FLT_POSTOP_FINISHED_PROCESSING;
}

// Bảng đăng ký 4 cặp Pre/Post Callback truyền cho FltRegisterFilter trong driver_entry.c
CONST FLT_OPERATION_REGISTRATION Callbacks[] = {
    {IRP_MJ_CREATE, 0, MiniPreCreate, MiniPostCreate},
    {IRP_MJ_READ, 0, MiniPreRead, MiniPostRead},
    {IRP_MJ_WRITE, 0, MiniPreWrite, MiniPostWrite},
    {IRP_MJ_SET_INFORMATION, 0, MiniPreSetInformation, MiniPostSetInformation},
    {IRP_MJ_OPERATION_END}};
