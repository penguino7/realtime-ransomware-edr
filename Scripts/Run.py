# CLI điều phối thu thập môi trường & tạo dataset:
# 1. filegen  : Sinh và dọn dẹp file mồi DecoyDocs
# 2. workload : Giả lập hành vi người dùng sạch
# 3. dataset  : Trích xuất đặc trưng từ Data/Interim/ ra Data/Processed/dataset.csv

import sys
import argparse
from pathlib import Path

if sys.platform.startswith("win"):
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
for p in (str(SCRIPT_DIR), str(PROJECT_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)


def run_filegen(args: list) -> None:
    from DataCollections.FileGenerator.Main import main as filegen_main
    sys.argv = [sys.argv[0]] + args
    filegen_main()


def run_workload(args: list) -> None:
    from DataCollections.WorkloadSimulator.Main import main as workload_main
    sys.argv = [sys.argv[0]] + args
    workload_main()


def run_dataset(args: list) -> None:
    from Src.Data import DatasetBuilder
    parser = argparse.ArgumentParser(description="Xây dựng dataset.csv từ log sạch trong Data/Interim/.")
    parser.parse_args(args)
    output_path = DatasetBuilder().build()
    print(f"[+] Dataset hoàn thành tại: {output_path}")


SUBCOMMANDS = {
    "filegen": run_filegen,
    "workload": run_workload,
    "dataset": run_dataset,
}


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print("Cách dùng: python Scripts/Run.py <lệnh> [tham số...]")
        print("\nCác lệnh khả dụng:")
        print("  filegen   Sinh hoặc dọn dẹp file mồi DecoyDocs (--count, --cleanup, --dir)")
        print("  workload  Giả lập hành vi người dùng (--mode, --count, --delay-min, --delay-max)")
        print("  dataset   Trích xuất đặc trưng từ Data/Interim/ ra Data/Processed/dataset.csv")
        sys.exit(0)

    cmd = sys.argv[1].lower()
    if cmd not in SUBCOMMANDS:
        print(f"[!] Lệnh không hợp lệ: '{cmd}'. Chọn 1 trong: {list(SUBCOMMANDS.keys())}")
        sys.exit(1)

    SUBCOMMANDS[cmd](sys.argv[2:])


if __name__ == "__main__":
    main()
