import argparse
import logging
import sys

from .ControlClient import ControlClient, ControlProtocolError
from .PipeClient import BUFFER_BATCHES, PipeClient
from .RealtimeEngine import RealtimeEngine
from .Responder import RESPONSE_MODES, ProcessResponder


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
        help="Chế độ phản ứng: alert (chỉ cảnh báo), block (khóa I/O GID ở nhân), terminate (khóa I/O + diệt PID).",
    )
    parser.add_argument(
        "--unblock",
        type=int,
        metavar="GID",
        help="Gửi lệnh gỡ chặn một GID qua kênh điều khiển rồi thoát.",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if args.unblock is not None:
        sys.exit(_run_unblock(args.unblock))

    engine = RealtimeEngine()
    responder = ProcessResponder(mode=args.mode)
    mode_desc = {
        "alert": "chỉ cảnh báo",
        "block": "khóa I/O theo GID tại Minifilter",
        "terminate": "khóa I/O theo GID + chấm dứt cây tiến trình",
    }[args.mode]
    logging.info("Đã nạp model | ngưỡng %.2f | chế độ=%s (%s)", engine.predictor.threshold, args.mode, mode_desc)

    client = PipeClient()
    predictions = engine.stream(client)
    last_sample_id: str | None = None
    try:
        for result in predictions:
            if result.sample_id != last_sample_id:
                responder.reset()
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
                    "Xác nhận nghi vấn ransomware | GID=%d | tick=%d | score=%.4f | %s",
                    result.gid, result.tick_index, result.score,
                    ", ".join(f"PID {p.pid} {p.process_name} ({p.status})" for p in processes),
                )
                action = responder.respond(result, processes)
                if action.mode != "alert":
                    if action.skipped_reason:
                        logging.warning(
                            "Bỏ qua chặn GID=%d | lý do=%s | %.2f ms",
                            action.gid, action.skipped_reason, action.latency_ms,
                        )
                    else:
                        logging.warning(
                            "Phản ứng [%s] | GID=%d | kernel_blocked=%s | killed=%s | failed=%s | %.2f ms",
                            action.mode, action.gid, action.blocked,
                            list(action.terminated_pids), list(action.failed_pids), action.latency_ms,
                        )
    except KeyboardInterrupt:
        logging.info("Đã dừng theo dõi.")
    finally:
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
