import ctypes
import logging
import ntpath
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from threading import Lock
from time import perf_counter_ns

from .ControlClient import ControlClient, ControlProtocolError
from .Predictor import Prediction
from .ProcessTracker import ProcessInfo

log = logging.getLogger(__name__)

RESPONSE_MODES = ("alert", "block", "interactive", "terminate")

# Danh sách tiến trình quan trọng không bao giờ được phép chặn hoặc chấm dứt.
PROTECTED_PROCESSES: frozenset[str] = frozenset({
    "idle",
    "system",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "winlogon.exe",
    "lsass.exe",
    "services.exe",
    "explorer.exe",
    "ransomagent.exe",
})


@dataclass(frozen=True, slots=True)
class ResponseAction:
    mode: str
    gid: int
    blocked: bool
    block_status: int | None = None
    terminated_pids: tuple[int, ...] = ()
    failed_pids: tuple[int, ...] = ()
    skipped_reason: str | None = None
    latency_ms: float = 0.0


if os.name == "nt":
    from ctypes import wintypes as wt

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
    _kernel.OpenProcess.restype = wt.HANDLE
    _kernel.QueryFullProcessImageNameW.argtypes = (
        wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)
    )
    _kernel.TerminateProcess.argtypes = (wt.HANDLE, wt.UINT)
    _kernel.TerminateProcess.restype = wt.BOOL
    _kernel.CloseHandle.argtypes = (wt.HANDLE,)


def _terminate_pid_windows(
    pid: int,
    expected_name: str,
    protected: frozenset[str],
    self_pid: int,
) -> bool:
    if os.name != "nt" or pid <= 4 or pid == self_pid:
        return False

    # PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
    handle = _kernel.OpenProcess(0x0001 | 0x1000, False, pid)
    if not handle:
        return False
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wt.DWORD(len(buf))
        if _kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            actual = ntpath.basename(buf.value).lower()
            if actual in protected:
                log.warning("Từ chối chấm dứt tiến trình được bảo vệ PID=%d (%s).", pid, actual)
                return False
            expected = expected_name.strip().lower()
            if expected and expected != "unknown" and actual != expected:
                log.warning(
                    "Bỏ qua PID=%d do tên thực tế (%s) khác kỳ vọng (%s) — nghi ngờ PID tái sử dụng.",
                    pid, actual, expected,
                )
                return False
        return bool(_kernel.TerminateProcess(handle, 1))
    finally:
        _kernel.CloseHandle(handle)


class ProcessResponder:
    """Phản ứng phòng thủ hai lớp khi phát hiện ransomware (Lớp 1: chặn GID ở Kernel; Lớp 2: diệt PID ở User Mode)."""

    def __init__(
        self,
        mode: str = "alert",
        control_client: ControlClient | None = None,
        *,
        protected_processes: Iterable[str] = PROTECTED_PROCESSES,
        self_pid: int | None = None,
        terminate_fn: Callable[[int, str], bool] | None = None,
    ) -> None:
        if mode not in RESPONSE_MODES:
            raise ValueError(f"Chế độ phản ứng phải thuộc {RESPONSE_MODES}, nhận {mode!r}.")
        self.mode = mode
        self._protected = frozenset(name.strip().lower() for name in protected_processes if name.strip())
        self._self_pid = os.getpid() if self_pid is None else int(self_pid)
        self._owns_client = control_client is None and mode != "alert"
        self._control = control_client if control_client is not None else (
            ControlClient() if mode != "alert" else None
        )
        self._terminate_fn = terminate_fn
        self._lock = Lock()
        self._blocked_gids: set[int] = set()

    @property
    def blocked_gids(self) -> frozenset[int]:
        with self._lock:
            return frozenset(self._blocked_gids)

    def reset(self) -> None:
        with self._lock:
            self._blocked_gids.clear()

    def close(self) -> None:
        if self._owns_client and self._control is not None:
            self._control.close()

    def _check_protected(
        self, prediction: Prediction | None, processes: Sequence[ProcessInfo]
    ) -> str | None:
        if prediction is not None:
            pred_name = (prediction.process_name or "").strip().lower()
            if pred_name in self._protected:
                return f"protected_process:{pred_name}"
        for proc in processes:
            if proc.pid == self._self_pid:
                return f"self_pid:{proc.pid}"
            name = (proc.process_name or "").strip().lower()
            if name in self._protected:
                return f"protected_process:{name}"
        return None

    def _terminate_pid(self, pid: int, expected_name: str) -> bool:
        if self._terminate_fn is not None:
            return bool(self._terminate_fn(pid, expected_name))
        return _terminate_pid_windows(pid, expected_name, self._protected, self._self_pid)

    def terminate_group(
        self, gid: int, processes: Sequence[ProcessInfo]
    ) -> tuple[tuple[int, ...], tuple[int, ...]]:
        """Lớp 2: Chấm dứt các PID còn sống thuộc cây GID sau khi đã kiểm tra an toàn."""
        protected_reason = self._check_protected(None, processes)
        if protected_reason is not None:
            log.warning("Từ chối chấm dứt cây GID=%d vì lý do an toàn (%s).", gid, protected_reason)
            return (), ()

        live_candidates: dict[int, str] = {}
        for proc in processes:
            if proc.status != "EXITED" and proc.pid > 4 and proc.pid != self._self_pid:
                live_candidates[proc.pid] = proc.process_name

        terminated: list[int] = []
        failed: list[int] = []
        for pid, name in live_candidates.items():
            if self._terminate_pid(pid, name):
                terminated.append(pid)
            else:
                failed.append(pid)
        return tuple(terminated), tuple(failed)

    def unblock_group(self, gid: int) -> bool:
        """Gửi CMD_UNBLOCK_GID để mở lại I/O cho GID đang bị khóa tại Minifilter."""
        if self._control is None:
            return False
        try:
            res = self._control.unblock_gid(gid)
        except (OSError, ControlProtocolError, ValueError) as exc:
            log.error("Không thể gửi CMD_UNBLOCK_GID cho GID=%d: %s", gid, exc)
            return False
        if not res.ok:
            log.error("CMD_UNBLOCK_GID cho GID=%d thất bại (hr=0x%08X).", gid, res.status & 0xFFFFFFFF)
            return False
        with self._lock:
            self._blocked_gids.discard(gid)
        return True

    def respond(
        self,
        prediction: Prediction,
        processes: Sequence[ProcessInfo],
    ) -> ResponseAction:
        start_ns = perf_counter_ns()
        gid = prediction.gid

        if self.mode == "alert":
            return ResponseAction(
                mode=self.mode,
                gid=gid,
                blocked=False,
                skipped_reason="alert_only",
                latency_ms=(perf_counter_ns() - start_ns) / 1_000_000,
            )

        protected_reason = self._check_protected(prediction, processes)
        if protected_reason is not None:
            log.warning("Bỏ qua ngăn chặn GID=%d vì lý do an toàn (%s).", gid, protected_reason)
            return ResponseAction(
                mode=self.mode,
                gid=gid,
                blocked=False,
                skipped_reason=protected_reason,
                latency_ms=(perf_counter_ns() - start_ns) / 1_000_000,
            )

        # Lớp 1: Luôn khóa I/O toàn bộ cây tiến trình tại Minifilter Driver trước tiên.
        with self._lock:
            blocked = gid in self._blocked_gids
        block_status: int | None = 0 if blocked else None
        if not blocked and self._control is not None:
            try:
                res = self._control.block_gid(gid)
                block_status = res.status
                blocked = res.ok
                if blocked:
                    with self._lock:
                        self._blocked_gids.add(gid)
                else:
                    log.error(
                        "CMD_BLOCK_GID cho GID=%d thất bại (hr=0x%08X).",
                        gid, res.status & 0xFFFFFFFF,
                    )
            except (OSError, ControlProtocolError) as exc:
                log.error("Không thể gửi CMD_BLOCK_GID cho GID=%d: %s", gid, exc)

        # Lớp 2: Ở chế độ terminate, tự động chấm dứt mọi PID đang sống thuộc cây GID.
        terminated: tuple[int, ...] = ()
        failed: tuple[int, ...] = ()
        if self.mode == "terminate":
            terminated, failed = self.terminate_group(gid, processes)

        return ResponseAction(
            mode=self.mode,
            gid=gid,
            blocked=blocked,
            block_status=block_status,
            terminated_pids=terminated,
            failed_pids=failed,
            skipped_reason=None,
            latency_ms=(perf_counter_ns() - start_ns) / 1_000_000,
        )
