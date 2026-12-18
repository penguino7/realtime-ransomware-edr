import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from queue import Empty, Queue
from threading import Event, Lock, Thread

from .ControlClient import ControlClient, ControlProtocolError
from .PipeClient import BUFFER_BATCHES, PipeClient
from .Predictor import Prediction
from .ProcessTracker import ProcessInfo
from .RealtimeEngine import RealtimeEngine
from .Responder import RESPONSE_MODES, ProcessResponder


def _format_processes(processes: Sequence[ProcessInfo]) -> str:
    return ", ".join(f"PID {p.pid} {p.process_name} ({p.status})" for p in processes) or "không rõ PID"


class _InteractivePromptWorker:
    """Hỏi người dùng [T/U/K] trên luồng riêng để input() không bao giờ làm đứng vòng lặp giám sát."""

    def __init__(
        self,
        responder: ProcessResponder,
        get_processes: Callable[[int], list[ProcessInfo]],
        *,
        input_fn: Callable[[str], str] = input,
    ) -> None:
        self._responder = responder
        self._get_processes = get_processes
        self._input = input_fn
        self._queue: Queue[tuple[str, Prediction, tuple[ProcessInfo, ...]] | None] = Queue()
        self._stop = Event()
        self._session_lock = Lock()
        self._active_sample_id: str | None = None
        self._thread: Thread | None = None

    def set_active_session(self, sample_id: str) -> None:
        with self._session_lock:
            self._active_sample_id = sample_id

    def _is_active_session(self, sample_id: str) -> bool:
        with self._session_lock:
            return self._active_sample_id == sample_id

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = Thread(target=self._run, name="InteractivePrompt", daemon=True)
        self._thread.start()

    def enqueue(self, prediction: Prediction, processes: Sequence[ProcessInfo]) -> None:
        self._queue.put((prediction.sample_id, prediction, tuple(processes)))

    def stop(self, timeout: float = 0.2) -> None:
        self._stop.set()
        self._queue.put(None)
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _handle_item(
        self, sample_id: str, pred: Prediction, snapshot: tuple[ProcessInfo, ...]
    ) -> None:
        if not self._is_active_session(sample_id):
            logging.info("Bỏ qua lời nhắc cũ cho GID=%d vì phiên Agent đã kết nối lại.", pred.gid)
            return

        current_procs = self._get_processes(pred.gid) or list(snapshot)
        prompt = (
            f"\n[INTERACTIVE] GID={pred.gid} ĐÃ BỊ KHÓA I/O TẠI KERNEL "
            f"(tick={pred.tick_index}, score={pred.score:.4f})\n"
            f"  Tiến trình: {_format_processes(current_procs)}\n"
            "  Chọn hành động: [T] Chấm dứt (Terminate) | [U] Gỡ chặn (Unblock) | [K] Giữ khóa I/O: "
        )
        while not self._stop.is_set():
            try:
                raw = self._input(prompt)
            except (EOFError, KeyboardInterrupt):
                return
            if self._stop.is_set() or not self._is_active_session(sample_id):
                return

            choice = raw.strip().lower()
            if choice in ("t", "terminate"):
                latest = self._get_processes(pred.gid) or list(snapshot)
                killed, failed = self._responder.terminate_group(pred.gid, latest)
                logging.warning(
                    "[INTERACTIVE] Đã chấm dứt GID=%d | killed=%s | failed=%s",
                    pred.gid, list(killed), list(failed),
                )
                return
            if choice in ("u", "unblock"):
                ok = self._responder.unblock_group(pred.gid)
                if ok:
                    logging.warning("[INTERACTIVE] Đã gỡ chặn I/O cho GID=%d.", pred.gid)
                else:
                    logging.error("[INTERACTIVE] Gỡ chặn I/O cho GID=%d thất bại.", pred.gid)
                return
            if choice in ("k", "keep", ""):
                logging.info("[INTERACTIVE] Giữ nguyên trạng thái khóa I/O cho GID=%d.", pred.gid)
                return
            print("  Lựa chọn không hợp lệ. Nhập T (Terminate), U (Unblock) hoặc K (Giữ khóa).")

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._queue.get(timeout=0.1)
            except Empty:
                continue
            if item is None:
                return
            sample_id, pred, snapshot = item
            self._handle_item(sample_id, pred, snapshot)


def _run_unblock(gid: int) -> int:
    try:
        with ControlClient() as ctrl:
            res = ctrl.unblock_gid(gid)
    except (OSError, ControlProtocolError, ValueError) as exc:
        logging.error("Gỡ chặn GID=%d thất bại: %s", gid, exc)
        return 1
    if not res.ok:
        logging.error("Driver từ chối gỡ chặn GID=%d (hr=0x%08X).", gid, res.status & 0xFFFFFFFF)
        return 1
    logging.info("Đã gỡ chặn GID=%d tại Minifilter Driver.", gid)
    return 0


def main() -> None:
    # Giữ tiếng Việt khi chuyển đầu ra từ PowerShell sang file.
    for output in (sys.stdout, sys.stderr):
        if hasattr(output, "reconfigure") and not output.isatty():
            output.reconfigure(encoding="utf-8", errors="backslashreplace")

    parser = argparse.ArgumentParser(
        prog="python -m Src.Realtime", description="Theo dõi và ngăn chặn ransomware từ RansomAgent --monitor."
    )
    parser.add_argument("--show-ticks", action="store_true", help="Hiện dự đoán của từng tick.")
    parser.add_argument(
        "--mode",
        choices=RESPONSE_MODES,
        default="alert",
        help=(
            "Chế độ phản ứng: alert (chỉ cảnh báo), block (khóa I/O ở nhân), "
            "interactive (khóa I/O ở nhân rồi hỏi Terminate/Unblock trên luồng riêng), "
            "terminate (khóa I/O + tự động diệt PID)."
        ),
    )
    parser.add_argument(
        "--unblock",
        type=int,
        metavar="GID",
        help="Gửi lệnh gỡ chặn một GID qua kênh điều khiển rồi thoát.",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s.%(msecs)03d %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.unblock is not None:
        sys.exit(_run_unblock(args.unblock))

    engine = RealtimeEngine()
    responder = ProcessResponder(mode=args.mode)
    prompt_worker = (
        _InteractivePromptWorker(responder, engine.tracker.get_processes)
        if args.mode == "interactive"
        else None
    )
    if prompt_worker is not None:
        prompt_worker.start()

    mode_desc = {
        "alert": "chỉ cảnh báo",
        "block": "khóa I/O theo GID tại Minifilter",
        "interactive": "khóa I/O theo GID rồi hỏi người dùng Terminate/Unblock",
        "terminate": "khóa I/O theo GID + tự động chấm dứt cây tiến trình",
    }[args.mode]
    logging.info("Đã nạp model | ngưỡng %.2f | chế độ=%s (%s)", engine.predictor.threshold, args.mode, mode_desc)

    client = PipeClient()
    predictions = engine.stream(client)
    last_sample_id: str | None = None
    try:
        for result in predictions:
            if result.sample_id != last_sample_id:
                responder.reset()
                if prompt_worker is not None:
                    prompt_worker.set_active_session(result.sample_id)
                last_sample_id = result.sample_id

            if args.show_ticks:
                logging.info(
                    "GID=%d | tick=%d | score=%.4f | alert=%s | confirmed=%s | %.2f ms",
                    result.gid, result.tick_index, result.score,
                    result.alert, result.confirmed, result.inference_ms,
                )
            if result.notify:
                processes = engine.tracker.get_processes(result.gid)
                logging.warning(
                    "Xác nhận nghi vấn ransomware | GID=%d | tick=%d | score=%.4f | elapsed=%.2fs | modified_files=%d | %s",
                    result.gid, result.tick_index, result.score,
                    result.elapsed_sec, result.modified_files, _format_processes(processes),
                )
                action = responder.respond(result, processes)
                if action.mode != "alert":
                    total_reaction = result.elapsed_sec + action.latency_ms / 1000.0
                    if action.skipped_reason:
                        logging.warning(
                            "Bỏ qua chặn GID=%d | lý do=%s | %.2f ms",
                            action.gid, action.skipped_reason, action.latency_ms,
                        )
                    elif action.mode == "interactive":
                        logging.warning(
                            "Phản ứng [interactive] | GID=%d | kernel_blocked=%s | latency=%.2f ms | total_reaction=%.2fs",
                            action.gid, action.blocked, action.latency_ms, total_reaction,
                        )
                        if action.blocked and prompt_worker is not None:
                            prompt_worker.enqueue(result, processes)
                    else:
                        logging.warning(
                            "Phản ứng [%s] | GID=%d | kernel_blocked=%s | killed=%s | failed=%s | latency=%.2f ms | total_reaction=%.2fs",
                            action.mode, action.gid, action.blocked,
                            list(action.terminated_pids), list(action.failed_pids),
                            action.latency_ms, total_reaction,
                        )
    except KeyboardInterrupt:
        logging.info("Đã dừng theo dõi.")
    finally:
        if prompt_worker is not None:
            prompt_worker.stop()
        predictions.close()
        responder.close()
        stats = client.get_stats()
        logging.info(
            "Pipe | connections=%d | disconnects=%d | received=%d | invalid=%d | "
            "agent_dropped=%d | peak_batches=%d/%d | queue_waits=%d",
            stats.connections, stats.disconnects, stats.received, stats.invalid,
            stats.agent_dropped, stats.peak_batches, BUFFER_BATCHES, stats.queue_waits,
        )


if __name__ == "__main__":
    main()
