import csv
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple, Union

try:
    from ..Core.Config import Config
    from ..Features.FeatureExtractor import FeatureExtractor
    from ..Features.WindowManager import WindowManager
except (ImportError, ValueError):
    from Src.Core.Config import Config
    from Src.Features.FeatureExtractor import FeatureExtractor
    from Src.Features.WindowManager import WindowManager


# Đọc trực tiếp log CSV từ RansomAgent.exe trong Data/Raw/ và xuất Data/Processed/dataset.csv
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
        raw_dir: Optional[Union[str, Path]] = None,
        output_csv_path: Optional[Union[str, Path]] = None,
        window_manager: Optional[WindowManager] = None,
        feature_extractor: Optional[FeatureExtractor] = None,
    ) -> None:
        self.raw_dir: Path = Path(raw_dir) if raw_dir is not None else Config.RAW_DATA_DIR
        self.output_csv_path: Path = (
            Path(output_csv_path)
            if output_csv_path is not None
            else (Config.PROCESSED_DATA_DIR / Config.DATASET_FILENAME)
        )
        self.window_manager: WindowManager = window_manager or WindowManager()
        self.feature_extractor: FeatureExtractor = feature_extractor or FeatureExtractor()

    # Quét mọi file .csv trong Data/Raw/ (cả trực tiếp lẫn trong thư mục con Benign/Ransomware)
    def discover_raw_files(self) -> List[Tuple[Path, str, int]]:
        if not self.raw_dir.exists():
            return []

        sessions: List[Tuple[Path, str, int]] = []
        for fpath in sorted(self.raw_dir.rglob("*.csv")):
            rel_path = fpath.relative_to(self.raw_dir)
            if any(part.startswith(".") for part in rel_path.parts):
                continue
            rel_lower = str(rel_path).lower()
            label = 1 if ("ransom" in rel_lower or "malware" in rel_lower) else 0
            sample_id = rel_path.with_suffix("").as_posix()
            sessions.append((fpath, sample_id, label))
        return sessions

    # Chạy một file log Minifilter CSV qua WindowManager + FeatureExtractor để lấy các vector Tick
    def process_raw_file(
        self,
        csv_path: Union[str, Path],
        sample_id: Optional[str] = None,
        label: int = 0,
        target_gids: Optional[Iterable[int]] = None,
        target_processes: Optional[Iterable[str]] = None,
    ) -> List[Dict[str, Any]]:
        file_path = Path(csv_path)
        if not file_path.exists():
            raise FileNotFoundError(f"Không tìm thấy log CSV: {file_path}")

        sid = sample_id or file_path.stem
        gid_filter: Optional[Set[int]] = {int(g) for g in target_gids} if target_gids is not None else None
        proc_filter: Optional[Set[str]] = (
            {str(p).strip().lower() for p in target_processes} if target_processes is not None else None
        )

        self.window_manager.reset()
        vectors: List[Dict[str, Any]] = []

        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if gid_filter is not None:
                    try:
                        if int(row.get("gid", 0)) not in gid_filter:
                            continue
                    except (TypeError, ValueError):
                        continue

                if proc_filter is not None:
                    if str(row.get("process_name", "")).strip().lower() not in proc_filter:
                        continue

                tick_data = self.window_manager.add_event(row)
                if tick_data is None:
                    continue

                short_w, med_w, long_w, tick_idx, proc_name = tick_data
                gid_val = int(row["gid"])
                vec = self.feature_extractor.extract_features(
                    short_w=short_w,
                    med_w=med_w,
                    long_w=long_w,
                    sample_id=sid,
                    gid=gid_val,
                    process_name=proc_name,
                    tick_index=tick_idx,
                    label=label,
                )
                vectors.append(vec)

        vectors.sort(key=lambda v: (v["gid"], v["tick_index"]))
        return vectors

    # Quét toàn bộ Data/Raw/, trích xuất đặc trưng và ghi ra Data/Processed/dataset.csv
    def build(
        self,
        session_filters: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Path:
        sessions = self.discover_raw_files()
        if not sessions:
            raise RuntimeError(f"Không tìm thấy file .csv nào trong {self.raw_dir}")

        filters = session_filters or {}
        self.output_csv_path.parent.mkdir(parents=True, exist_ok=True)

        with open(self.output_csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=self.DATASET_HEADER)
            writer.writeheader()

            for csv_path, sample_id, label in sessions:
                sess_cfg = filters.get(sample_id, {})
                vectors = self.process_raw_file(
                    csv_path=csv_path,
                    sample_id=sample_id,
                    label=label,
                    target_gids=sess_cfg.get("target_gids"),
                    target_processes=sess_cfg.get("target_processes"),
                )
                for vec in vectors:
                    writer.writerow(vec)

        return self.output_csv_path
