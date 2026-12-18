"""Đo thiệt hại kho tệp mồi trước và sau thử nghiệm ngăn chặn ransomware (Kịch bản 2).

Cách dùng:
    1) Chụp trạng thái gốc trước khi chạy ransomware:
       python Scripts/MeasureDamage.py snapshot
    2) Đối chiếu sau khi hệ thống đã chặn/dừng mã độc:
       python Scripts/MeasureDamage.py verify
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from Src.Core.Helpers import get_monitored_directories

DEFAULT_BASELINE = Path(r"C:\Windows\Temp\decoy_baseline.json")
SKIP_FILENAMES = {"manifest.json", "desktop.ini", "thumbs.db"}


def _sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_directories(custom_dirs: list[str] | None) -> list[Path]:
    raw_dirs = [Path(d) for d in custom_dirs] if custom_dirs else get_monitored_directories()
    seen: set[str] = set()
    result: list[Path] = []
    for d in raw_dirs:
        if not d.exists() or not d.is_dir():
            continue
        key = str(d.resolve()).lower()
        if key not in seen:
            seen.add(key)
            result.append(d.resolve())
    return result


def _collect_files(directories: list[Path]) -> list[Path]:
    files: list[Path] = []
    for root in directories:
        for item in root.rglob("*"):
            if item.is_file() and item.name.lower() not in SKIP_FILENAMES:
                files.append(item)
    files.sort(key=lambda p: str(p).lower())
    return files


def cmd_snapshot(args: argparse.Namespace) -> int:
    start = time.perf_counter()
    directories = _resolve_directories(args.dirs)
    if not directories:
        print("[LỖI] Không tìm thấy thư mục DecoyDocs nào tồn tại. Hãy chạy FileGenerator trước.")
        return 1

    files = _collect_files(directories)
    if not files:
        print("[LỖI] Các thư mục DecoyDocs hiện đang rỗng.")
        return 1

    records: dict[str, dict[str, int | str]] = {}
    errors = 0
    for path in files:
        try:
            stat = path.stat()
            records[str(path)] = {
                "size": int(stat.st_size),
                "sha256": _sha256_file(path),
            }
        except OSError as exc:
            errors += 1
            print(f"[CẢNH BÁO] Không đọc được {path}: {exc}")

    payload = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "directories": [str(d) for d in directories],
        "total_files": len(records),
        "files": records,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    elapsed = time.perf_counter() - start
    print(f"[OK] Đã chụp baseline: {len(records)} tệp trong {len(directories)} thư mục ({elapsed:.2f}s).")
    if errors:
        print(f"[CẢNH BÁO] Bỏ qua {errors} tệp không đọc được.")
    print(f"     File lưu tại: {out_path}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    baseline_path = Path(args.baseline)
    if not baseline_path.exists():
        print(f"[LỖI] Không tìm thấy file baseline: {baseline_path}")
        return 1

    payload = json.loads(baseline_path.read_text(encoding="utf-8"))
    baseline_files: dict[str, dict[str, int | str]] = payload["files"]
    directories = [Path(d) for d in payload["directories"] if Path(d).exists()]

    intact = 0
    modified_paths: list[str] = []
    missing_or_renamed: list[str] = []

    for raw_path, meta in baseline_files.items():
        path = Path(raw_path)
        if not path.exists() or not path.is_file():
            missing_or_renamed.append(raw_path)
            continue
        try:
            stat = path.stat()
            if int(stat.st_size) != int(meta["size"]) or _sha256_file(path) != meta["sha256"]:
                modified_paths.append(raw_path)
            else:
                intact += 1
        except OSError:
            modified_paths.append(raw_path)

    baseline_lower = {p.lower() for p in baseline_files}
    baseline_lower.add(str(baseline_path.resolve()).lower())
    current_files = _collect_files(directories)
    new_files = [str(p) for p in current_files if str(p).lower() not in baseline_lower]

    total = len(baseline_files)
    affected = len(modified_paths) + len(missing_or_renamed)
    protection_rate = (intact / total * 100.0) if total > 0 else 0.0

    print("=" * 68)
    print("KẾT QUẢ ĐỐI CHIẾU THIỆT HẠI KHO TỆP MỒI (DECOYDOCS)")
    print("=" * 68)
    print(f"Baseline chụp lúc          : {payload.get('created_at', 'N/A')}")
    print(f"Tổng số tệp mồi ban đầu    : {total}")
    print(f"Tệp còn nguyên vẹn (SHA256): {intact}")
    print(f"Tệp bị ảnh hưởng           : {affected}")
    print(f"  - Bị sửa nội dung        : {len(modified_paths)}")
    print(f"  - Bị đổi tên / bị xóa    : {len(missing_or_renamed)}")
    print(f"Tệp mới phát sinh trong kho: {len(new_files)}")
    print(f"Tỷ lệ bảo vệ nguyên vẹn    : {protection_rate:.2f}%")
    print("-" * 68)
    print(f"Tóm tắt Bảng 3.2           : {affected} / {total} | Bảo vệ: {protection_rate:.2f}%")
    print("=" * 68)

    if args.show_affected and (modified_paths or missing_or_renamed):
        limit = args.show_affected
        print(f"\nMột số tệp bị ảnh hưởng (tối đa {limit}):")
        for p in (modified_paths + missing_or_renamed)[:limit]:
            print(f"  - {p}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="MeasureDamage.py",
        description="Chụp baseline và đo tỷ lệ bảo vệ kho tệp mồi cho thực nghiệm ngăn chặn.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_snap = sub.add_parser("snapshot", help="Chụp SHA-256 của kho tệp mồi trước khi chạy mã độc.")
    p_snap.add_argument("--out", default=str(DEFAULT_BASELINE), help="Đường dẫn lưu file baseline JSON.")
    p_snap.add_argument("--dirs", nargs="+", help="Danh sách thư mục cần đo (mặc định: toàn bộ DecoyDocs).")
    p_snap.set_defaults(func=cmd_snapshot)

    p_ver = sub.add_parser("verify", help="Đối chiếu kho tệp mồi sau khi chặn mã độc.")
    p_ver.add_argument("--baseline", default=str(DEFAULT_BASELINE), help="Đường dẫn file baseline JSON.")
    p_ver.add_argument("--show-affected", type=int, default=10, help="Số đường dẫn bị ảnh hưởng muốn in ra (0 để ẩn).")
    p_ver.set_defaults(func=cmd_verify)
    return parser


def main() -> None:
    for output in (sys.stdout, sys.stderr):
        if hasattr(output, "reconfigure") and not output.isatty():
            output.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = build_parser()
    args = parser.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
