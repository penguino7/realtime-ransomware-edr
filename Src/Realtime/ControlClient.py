import ctypes
import errno
import logging
import os
import struct
from dataclasses import dataclass
from threading import Lock
from typing import BinaryIO, Callable

CONTROL_PIPE_NAME = r"\\.\pipe\RansomAgentControl"
CONTROL_MAGIC = b"RCTL"
CONTROL_VERSION = 1

CMD_BLOCK_GID = 1
CMD_UNBLOCK_GID = 2
CMD_QUERY_STATUS = 3

REQUEST_STRUCT = struct.Struct("<4sHHII")
RESPONSE_STRUCT = struct.Struct("<4sHHiI")

log = logging.getLogger(__name__)


class ControlProtocolError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ControlResult:
    command: int
    gid: int
    status: int
    value: int

    @property
    def ok(self) -> bool:
        return self.status >= 0


if os.name == "nt":
    import msvcrt
    from ctypes import wintypes as wt

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateFileW.argtypes = (
        wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE
    )
    _kernel.CreateFileW.restype = wt.HANDLE
    _kernel.WaitNamedPipeW.argtypes = (wt.LPCWSTR, wt.DWORD)
    _kernel.WaitNamedPipeW.restype = wt.BOOL
    _kernel.CloseHandle.argtypes = (wt.HANDLE,)


def _open_control_pipe(pipe_name: str, timeout_ms: int = 2000) -> BinaryIO:
    if os.name != "nt":
        raise RuntimeError("Kênh điều khiển Named Pipe chỉ chạy trên Windows.")

    # GENERIC_READ | GENERIC_WRITE, OPEN_EXISTING, SECURITY_SQOS_PRESENT | SECURITY_ANONYMOUS.
    access = 0x80000000 | 0x40000000
    flags = 0x00100000
    invalid = wt.HANDLE(-1).value

    for attempt in range(2):
        handle = _kernel.CreateFileW(pipe_name, access, 0, None, 3, flags, None)
        if handle != invalid:
            try:
                fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
            except OSError:
                _kernel.CloseHandle(handle)
                raise
            return os.fdopen(fd, "r+b", buffering=0)

        err = ctypes.get_last_error()
        if err == 231 and attempt == 0 and _kernel.WaitNamedPipeW(pipe_name, timeout_ms):
            continue
        raise ctypes.WinError(err)

    raise ctypes.WinError(231)


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        try:
            chunk = stream.read(size - len(buf))
        except OSError as exc:
            if exc.errno == errno.EINVAL:
                raise BrokenPipeError("UserAgent đã ngắt kênh điều khiển.") from exc
            raise
        if not chunk:
            raise EOFError(f"Kênh điều khiển đã đóng sau {len(buf)}/{size} byte.")
        buf.extend(chunk)
    return bytes(buf)


def _write_exact(stream: BinaryIO, payload: bytes) -> None:
    view = memoryview(payload)
    written = 0
    while written < len(payload):
        n = stream.write(view[written:])
        if not n:
            raise BrokenPipeError("Không thể ghi toàn bộ lệnh lên kênh điều khiển.")
        written += n


class ControlClient:
    """Gửi lệnh điều khiển đồng bộ (BLOCK_GID / UNBLOCK_GID / QUERY_STATUS) sang UserAgent."""

    def __init__(
        self,
        pipe_name: str = CONTROL_PIPE_NAME,
        *,
        timeout_ms: int = 2000,
        opener: Callable[[], BinaryIO] | None = None,
    ) -> None:
        self.pipe_name = pipe_name
        self.timeout_ms = timeout_ms
        self._opener = opener
        self._pipe: BinaryIO | None = None
        self._lock = Lock()

    def _ensure_connected(self) -> BinaryIO:
        if self._pipe is None:
            if self._opener is not None:
                self._pipe = self._opener()
            else:
                self._pipe = _open_control_pipe(self.pipe_name, self.timeout_ms)
        return self._pipe

    def _reset_pipe(self) -> None:
        if self._pipe is not None:
            try:
                self._pipe.close()
            except OSError:
                pass
            self._pipe = None

    def close(self) -> None:
        with self._lock:
            self._reset_pipe()

    def __enter__(self) -> "ControlClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def send_command(self, command: int, gid: int = 0) -> ControlResult:
        if command in (CMD_BLOCK_GID, CMD_UNBLOCK_GID):
            if not isinstance(gid, int) or isinstance(gid, bool) or not 1 <= gid <= 0xFFFFFFFF:
                raise ValueError("GID mục tiêu phải là số nguyên dương 32-bit.")
        elif command == CMD_QUERY_STATUS:
            if gid != 0:
                raise ValueError("CMD_QUERY_STATUS yêu cầu gid = 0.")
        else:
            raise ValueError(f"Mã lệnh điều khiển không hợp lệ: {command}")

        payload = REQUEST_STRUCT.pack(CONTROL_MAGIC, CONTROL_VERSION, 0, command, gid)
        with self._lock:
            last_err: Exception | None = None
            for attempt in range(2):
                was_open = self._pipe is not None
                try:
                    pipe = self._ensure_connected()
                    _write_exact(pipe, payload)
                    raw = _read_exact(pipe, RESPONSE_STRUCT.size)
                    break
                except (OSError, EOFError) as exc:
                    self._reset_pipe()
                    last_err = exc
                    if not was_open or attempt == 1:
                        raise
            else:
                assert last_err is not None
                raise last_err

        magic, version, reserved, status, value = RESPONSE_STRUCT.unpack(raw)
        if magic != CONTROL_MAGIC or version != CONTROL_VERSION or reserved != 0:
            raise ControlProtocolError(
                f"Phản hồi kênh điều khiển không hợp lệ ({magic!r}, v{version}, reserved={reserved})."
            )
        return ControlResult(command=command, gid=gid, status=status, value=value)

    def block_gid(self, gid: int) -> ControlResult:
        return self.send_command(CMD_BLOCK_GID, gid)

    def unblock_gid(self, gid: int) -> ControlResult:
        return self.send_command(CMD_UNBLOCK_GID, gid)

    def query_status(self) -> ControlResult:
        return self.send_command(CMD_QUERY_STATUS, 0)
