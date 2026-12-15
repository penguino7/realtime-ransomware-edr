import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from DataCollections.FileGenerator.Managers.FileManager import FileEnvironmentManager
from DataCollections.FileGenerator.Managers.ManifestManager import DEFAULT_METADATA, ManifestManager
from DataCollections.FileGenerator.Profiles import CONTENT_PROFILES, LAYOUTS, SIZE_PROFILES


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Chuẩn bị DecoyDocs theo phiên thu log.")
    parser.add_argument("--count", type=int, default=300, help="Số file, mặc định 300.")
    parser.add_argument("--dir", type=Path, help="Thư mục trống dành riêng cho phiên.")
    parser.add_argument("--cleanup", action="store_true", help="Xóa cây file mồi, giữ lại metadata.")
    parser.add_argument("--profile", choices=CONTENT_PROFILES, default="general")
    parser.add_argument("--size", choices=SIZE_PROFILES, default="balanced")
    parser.add_argument("--layout", choices=LAYOUTS, default="normal")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--session", help="Mã phiên duy nhất, mặc định dùng profile và thời gian.")
    parser.add_argument("--metadata-dir", type=Path, default=DEFAULT_METADATA)
    return parser.parse_args()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_arguments()
    roots = [args.dir] if args.dir else None
    if args.cleanup and args.session and not roots:
        roots = ManifestManager(args.metadata_dir).active_roots(args.session)
        if not roots:
            raise ValueError(f"Không tìm thấy phiên đang hoạt động {args.session}")
    manager = FileEnvironmentManager(roots, metadata_dir=args.metadata_dir)
    if args.cleanup:
        count = manager.cleanup(args.session)
        print(f"Đã xóa {count} file trong các thư mục thuộc phiên phù hợp.")
        return
    manager.populate(args.count, profile=args.profile, size=args.size, layout=args.layout,
                     seed=args.seed, session=args.session)
    report = manager.get_summary_report()
    print(f"Phiên {report['session_id']} | seed {report['seed']} | {report['total_files']} file "
          f"| {report['total_size_mb']} MiB | entropy trung bình {report['mean_entropy']:.3f} bit/byte")
    print("Nhóm file", report["group"])
    print("Định dạng", report["breakdown_by_extension"])
    print("Kích thước dự kiến", report["target_size_class"])
    print("Kích thước thực tế", report["size_class"])
    print("Số file lệch nhóm kích thước", report["size_mismatches"])
    print("Manifest", manager.metadata.manifest(report["session_id"]))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
