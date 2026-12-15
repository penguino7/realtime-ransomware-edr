import ctypes
import errno
import logging
import math
import ntpath
import os
import struct
import time
from dataclasses import dataclass, replace
from functools import lru_cache
from queue import Empty, Full, Queue
from threading import Event, Thread
from typing import BinaryIO, Callable, Iterator


PIPE_NAME = r"\\.\pipe\RansomAgentEvents"
HEADER = struct.Struct("<4sHHIQ")
RECORD = struct.Struct("<IIBfqq520s520s")
MAX_BATCH = 64
BUFFER_BATCHES = 256  # Tối đa 16.384 sự kiện đã giải mã.
RETRY_ERRORS = {2, 109, 231, 232, 233}  # Pipe chưa mở, bận hoặc vừa ngắt.
IO_OPERATIONS = {1: "CREATE", 2: "WRITE", 3: "RENAME", 4: "DELETE", 5: "READ"}
LIFECYCLE_OPERATIONS = {6: "PROCESS_CREATE", 7: "PROCESS_EXIT", 8: "GROUP_EXIT"}
OPERATIONS = {**IO_OPERATIONS, **LIFECYCLE_OPERATIONS}
log = logging.getLogger(__name__)


class PipeProtocolError(ValueError):
    pass


@dataclass
class PipeStats:
    connections: int = 0
    disconnects: int = 0
    batches: int = 0
    heartbeats: int = 0
    received: int = 0
    invalid: int = 0
    agent_dropped: int = 0  # Giá trị tích lũy gần nhất từ agent.
    peak_batches: int = 0
    queue_waits: int = 0


if os.name == "nt":
    import msvcrt
    from ctypes import wintypes as wt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = (
        wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE
    )
    kernel.CreateFileW.restype = wt.HANDLE
    kernel.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = (
        wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)
    )
    kernel.CloseHandle.argtypes = (wt.HANDLE,)
    kernel.OpenThread.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
    kernel.OpenThread.restype = wt.HANDLE
    kernel.CancelSynchronousIo.argtypes = (wt.HANDLE,)


def _open_pipe() -> BinaryIO:
    if os.name != "nt":
        raise RuntimeError("Named Pipe của RansomAgent chỉ chạy trên Windows.")
    # GENERIC_READ, OPEN_EXISTING, SECURITY_SQOS_PRESENT | SECURITY_ANONYMOUS.
    handle = kernel.CreateFileW(PIPE_NAME, 0x80000000, 0, None, 3, 0x100000, None)
    if handle == wt.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        kernel.CloseHandle(handle)
        raise
    return os.fdopen(fd, "rb", buffering=0)


# Làm mới mỗi giây để hạn chế nhầm tên khi Windows tái sử dụng PID.
@lru_cache(maxsize=1024)
def _process_name(pid: int, _second: int) -> str:
    if pid in (0, 4):
        return "Idle" if pid == 0 else "System"
    if os.name != "nt":
        return "unknown"
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return "unknown"
    try:
        path = ctypes.create_unicode_buffer(520)
        size = wt.DWORD(len(path))
        if kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return ntpath.basename(path.value)
        return "unknown"
    finally:
        kernel.CloseHandle(handle)


def _decode_path(raw: bytes) -> str:
    return raw.decode("utf-16-le", errors="replace").partition("\0")[0]


def _retryable(exc: OSError | EOFError) -> bool:
    return isinstance(exc, (EOFError, FileNotFoundError, BrokenPipeError)) or (
        getattr(exc, "winerror", None) in RETRY_ERRORS
    )


class PipeClient:
    def __init__(self, retry_interval: float = 1.0) -> None:
        if not math.isfinite(retry_interval) or retry_interval <= 0:
            raise ValueError("retry_interval phải lớn hơn 0.")
        self.retry_interval = retry_interval
        self._pipe: BinaryIO | None = None
        self._version: int | None = None
        self._base_time: int | None = None
        self._stats = PipeStats()
        self._stop = Event()
        self._reader: Thread | None = None

    def get_stats(self) -> PipeStats:
        return replace(self._stats)

    @property
    def version(self) -> int | None:
        return self._version

    @property
    def connection_id(self) -> int:
        return self._stats.connections

    def _disconnect(self) -> None:
        if self._pipe is not None:
            self._pipe.close()
            self._pipe = None
        self._base_time = None
        self._version = None

    def close(self) -> None:
        self._stop.set()
        if self._reader is None:
            self._disconnect()

    def connect(self) -> None:
        if self._pipe is not None:
            return
        self._pipe = _open_pipe()
        self._base_time = None
        try:
            count, dropped = self._read_header()
            if count:
                raise PipeProtocolError("Gói mở kết nối phải có Count = 0.")
        except BaseException:
            self._disconnect()
            raise
        self._stats.connections += 1
        self._stats.agent_dropped = dropped
        _process_name.cache_clear()
        log.info("Đã kết nối %s V%d, lần %d, agent_dropped=%d",
                 PIPE_NAME, self._version, self.connection_id, dropped)
        if self._version == 1:
            log.warning("V1 không gửi GROUP_EXIT. Trạng thái nhóm sẽ được giữ đến hết phiên.")

    def read_exact(self, size: int) -> bytes:
        pipe = self._pipe
        if pipe is None:
            raise RuntimeError("Chưa kết nối tới UserAgent.")
        if size < 0:
            raise ValueError("Kích thước đọc không hợp lệ.")
        data = bytearray()
        while len(data) < size:
            try:
                chunk = pipe.read(size - len(data))
            except OSError as exc:
                # CRT trả EINVAL khi server ngắt pipe còn dữ liệu chưa đọc.
                if exc.errno == errno.EINVAL:
                    raise BrokenPipeError("Agent đã ngắt pipe khi đang đọc.") from exc
                raise
            if not chunk:
                raise EOFError(f"Pipe đã đóng sau {len(data)}/{size} byte.")
            data.extend(chunk)
        return bytes(data)

    def _read_header(self) -> tuple[int, int]:
        magic, version, size, count, dropped = HEADER.unpack(self.read_exact(HEADER.size))
        if magic != b"RAGT" or version not in (1, 2) or size != RECORD.size or count > MAX_BATCH:
            raise PipeProtocolError(
                f"Header không hợp lệ ({magic!r}, v{version}, size={size}, count={count})."
            )
        if self._version is not None and version != self._version:
            raise PipeProtocolError(f"Pipe đổi từ V{self._version} sang V{version} giữa phiên.")
        self._version = version
        return count, dropped

    def decode_record(self, data: bytes, offset: int = 0) -> dict | None:
        pid, gid, op, entropy, length, ts, old, new = RECORD.unpack_from(data, offset)
        operation = OPERATIONS.get(op)
        if not gid or ts < 0 or operation is None:
            return None
        if (pid == 0) != (operation == "GROUP_EXIT"):
            return None
        if op in IO_OPERATIONS:
            path = _decode_path(old)
            if not path.strip() or length < 0 or not math.isfinite(entropy):
                return None
            fields = {
                "process_name": _process_name(pid, int(time.monotonic())),
                "entropy": round(entropy, 6),
                "data_length": length,
                "file_path": path,
                "new_file_path": _decode_path(new),
            }
        else:
            if self._version == 1 or new[:2] != b"\0\0":
                return None
            if operation == "PROCESS_CREATE":
                if not 0 <= length <= 0xFFFFFFFF or old[-2:] != b"\0\0":
                    return None
                image = _decode_path(old)
                fields = {
                    "parent_pid": length,
                    "image_path": image,
                    "process_name": ntpath.basename(image) or "unknown",
                }
            else:
                if length != 0 or old[:2] != b"\0\0":
                    return None
                fields = {}

        # Dùng cùng mốc thời gian cho I/O và vòng đời trong một kết nối.
        if self._base_time is None:
            self._base_time = ts
        return {
            "timestamp_raw": ts,
            "timestamp_sec": round((ts - self._base_time) / 10_000_000, 6),
            "pid": pid,
            "gid": gid,
            "operation": operation,
            **fields,
        }

    def read_batch(self) -> list[dict]:
        try:
            count, dropped = self._read_header()
            payload = self.read_exact(count * RECORD.size)
        except (OSError, EOFError, PipeProtocolError):
            if not self._stop.is_set():
                self._stats.disconnects += 1
            self._disconnect()
            raise

        if dropped > self._stats.agent_dropped:
            log.warning("Agent đã bỏ thêm %d sự kiện.", dropped - self._stats.agent_dropped)
        self._stats.agent_dropped = dropped
        if not count:
            self._stats.heartbeats += 1
            return []

        events = []
        for offset in range(0, len(payload), RECORD.size):
            event = self.decode_record(payload, offset)
            if event is not None:
                events.append(event)
        self._stats.batches += 1
        self._stats.received += count
        self._stats.invalid += count - len(events)
        if len(events) != count:
            log.warning("Đã bỏ %d bản ghi không hợp lệ.", count - len(events))
        return events

    def _batches(self) -> Iterator[list[dict] | None]:
        waiting = False
        try:
            while not self._stop.is_set():
                try:
                    self.connect()
                    waiting = False
                    events = self.read_batch()
                except (OSError, EOFError) as exc:
                    if self._stop.is_set():
                        return
                    if not _retryable(exc):
                        raise
                    if not waiting:
                        if self.connection_id:
                            yield None
                        log.warning("Đang chờ UserAgent (%s).", exc)
                        waiting = True
                    self._stop.wait(self.retry_interval)
                    continue
                if events:
                    yield events
        finally:
            self._disconnect()

    def _receive(self, pending: Queue[list[dict] | Exception | None]) -> None:
        def enqueue(item: list[dict] | Exception | None) -> bool:
            while not self._stop.is_set():
                try:
                    pending.put(item, timeout=0.1)
                    self._stats.peak_batches = max(self._stats.peak_batches, pending.qsize())
                    return True
                except Full:
                    self._stats.queue_waits += 1
            return False

        try:
            for batch in self._batches():
                if not enqueue(batch):
                    break
        except Exception as exc:
            enqueue(exc)

    def _stop_reader(self) -> None:
        self._stop.set()
        reader = self._reader
        if reader is None:
            return
        reader.join(timeout=0.2)
        # Hủy ReadFile đang chờ, kể cả khi agent không gửi heartbeat.
        if os.name == "nt" and reader.is_alive():
            handle = kernel.OpenThread(0x0001, False, reader.native_id)  # THREAD_TERMINATE
            if handle:
                try:
                    kernel.CancelSynchronousIo(handle)
                finally:
                    kernel.CloseHandle(handle)
        reader.join()
        self._reader = None

    def stream(self, *, on_disconnect: Callable[[], None] | None = None) -> Iterator[dict]:
        if self._reader is not None:
            raise RuntimeError("PipeClient đã có luồng đọc.")
        self._stop.clear()
        pending: Queue[list[dict] | Exception | None] = Queue(maxsize=BUFFER_BATCHES)
        self._reader = Thread(target=self._receive, args=(pending,), name="PipeReader", daemon=True)
        self._reader.start()
        try:
            while not self._stop.is_set():
                try:
                    batch = pending.get(timeout=0.1)
                except Empty:
                    continue
                if isinstance(batch, Exception):
                    raise batch
                # Reset đúng thứ tự, sau mọi sự kiện của kết nối cũ.
                if batch is None:
                    if on_disconnect is not None:
                        on_disconnect()
                    continue
                for event in batch:
                    if self._stop.is_set():
                        return
                    yield event
        finally:
            self._stop_reader()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    client = PipeClient()
    next_report = 0.0
    try:
        for event in client.stream():
            now = time.monotonic()
            if now >= next_report:
                stats = client.get_stats()
                log.info("GID=%d | PID=%d | %s | %s | received=%d | invalid=%d | agent_dropped=%d",
                         event["gid"], event["pid"], event.get("process_name", "-"), event["operation"],
                         stats.received, stats.invalid, stats.agent_dropped)
                next_report = now + 1
    except KeyboardInterrupt:
        pass
    finally:
        client.close()
        print(client.get_stats())
