import argparse
import logging
import sys

from .PipeClient import BUFFER_BATCHES, PipeClient
from .RealtimeEngine import RealtimeEngine


def main() -> None:
    # Giữ tiếng Việt khi chuyển đầu ra từ PowerShell sang file.
    for output in (sys.stdout, sys.stderr):
        if hasattr(output, "reconfigure") and not output.isatty():
            output.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(
        prog="python -m Src.Realtime", description="Theo dõi sự kiện từ RansomAgent --monitor."
    )
    parser.add_argument("--show-ticks", action="store_true", help="Hiện dự đoán của từng tick.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    engine = RealtimeEngine()
    logging.info("Đã nạp model | ngưỡng %.2f | chỉ cảnh báo", engine.predictor.threshold)
    client = PipeClient()
    predictions = engine.stream(client)
    try:
        for result in predictions:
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
    except KeyboardInterrupt:
        logging.info("Đã dừng theo dõi.")
    finally:
        predictions.close()
        stats = client.get_stats()
        logging.info(
            "Pipe | connections=%d | disconnects=%d | received=%d | invalid=%d | "
            "agent_dropped=%d | peak_batches=%d/%d | queue_waits=%d",
            stats.connections, stats.disconnects, stats.received, stats.invalid,
            stats.agent_dropped, stats.peak_batches, BUFFER_BATCHES, stats.queue_waits,
        )


if __name__ == "__main__":
    main()
