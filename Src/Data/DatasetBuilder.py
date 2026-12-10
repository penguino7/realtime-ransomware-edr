import csv
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

try:
    from ..Core.Config import Config
    from ..Features.FeatureExtractor import FeatureExtractor
    from ..Features.WindowManager import WindowManager
except (ImportError, ValueError):
    from Src.Core.Config import Config
    from Src.Features.FeatureExtractor import FeatureExtractor
    from Src.Features.WindowManager import WindowManager


# Đọc log CSV đã làm sạch trong Data/Interim/ và xuất Data/Processed/dataset.csv
class DatasetBuilder:
    DATASET_HEADER: List[str] = [
        "sample_id",
        "gid",
        "process_name",
        "tick_index",
        "long_total_files",
        *Config.FEATURE_NAMES,
        "label",
    ]

    def __init__(
        self,
        interim_dir: Optional[Union[str, Path]] = None,
        output_csv_path: Optional[Union[str, Path]] = None,
        window_manager: Optional[WindowManager] = None,
        feature_extractor: Optional[FeatureExtractor] = None,
    ) -> None:
        self.interim_dir: Path = (
            Path(interim_dir) if interim_dir is not None else Config.INTERIM_DATA_DIR
        )
        self.output_csv_path: Path = (
            Path(output_csv_path)
            if output_csv_path is not None
            else (Config.PROCESSED_DATA_DIR / Config.DATASET_FILENAME)
        )
        self.window_manager: WindowManager = window_manager or WindowManager()
        self.feature_extractor: FeatureExtractor = feature_extractor or FeatureExtractor()

    # Quét mọi file .csv trong Data/Interim/ (cả trực tiếp lẫn thư mục con Benign/Ransomware)
    def discover_interim_files(self) -> List[Tuple[Path, str, int]]:
        if not self.interim_dir.exists():
            return []

        sessions: List[Tuple[Path, str, int]] = []
        for fpath in sorted(self.interim_dir.rglob("*.csv")):
            rel_path = fpath.relative_to(self.interim_dir)
            if any(part.startswith(".") for part in rel_path.parts):
                continue
            rel_lower = str(rel_path).lower()
            label = 1 if ("ransom" in rel_lower or "malware" in rel_lower) else 0
            sample_id = rel_path.with_suffix("").as_posix()
            sessions.append((fpath, sample_id, label))
        return sessions

    # Chạy 1 file log sạch qua WindowManager + FeatureExtractor để trích xuất các vector Tick
    def process_interim_file(
        self,
        csv_path: Union[str, Path],
        sample_id: Optional[str] = None,
        label: int = 0,
    ) -> List[Dict[str, Any]]:
        file_path = Path(csv_path)
        if not file_path.exists():
            raise FileNotFoundError(f"Không tìm thấy log CSV sạch: {file_path}")

        sid = sample_id or file_path.stem
        self.window_manager.reset()
        vectors: List[Dict[str, Any]] = []

        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            reader = csv.DictReader(f)
            for row in reader:
                tick_data = self.window_manager.add_event(row)
                if tick_data is None:
                    continue

                short_w, med_w, long_w, tick_idx, proc_name = tick_data
                vec = self.feature_extractor.extract_features(
                    short_w=short_w,
                    med_w=med_w,
                    long_w=long_w,
                    sample_id=sid,
                    gid=int(row["gid"]),
                    process_name=proc_name,
                    tick_index=tick_idx,
                    label=label,
                )
                vectors.append(vec)

        vectors.sort(key=lambda v: (v["gid"], v["tick_index"]))
        return vectors

    # Quét toàn bộ Data/Interim/, trích xuất đặc trưng và ghi ra Data/Processed/dataset.csv
    def build(self) -> Path:
        sessions = self.discover_interim_files()
        if not sessions:
            raise RuntimeError(f"Không tìm thấy file .csv sạch nào trong {self.interim_dir}")

        self.output_csv_path.parent.mkdir(parents=True, exist_ok=True)

        with open(self.output_csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=self.DATASET_HEADER)
            writer.writeheader()

            for csv_path, sample_id, label in sessions:
                vectors = self.process_interim_file(
                    csv_path=csv_path,
                    sample_id=sample_id,
                    label=label,
                )
                for vec in vectors:
                    writer.writerow(vec)

        return self.output_csv_path
