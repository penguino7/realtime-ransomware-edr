import csv
import re
import warnings
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ..Core.Config import Config
from ..Features.FeatureExtractor import FeatureExtractor
from ..Features.WindowManager import WindowManager, _norm_path
from .LogCleaner import RAW_COLUMNS, discover_sessions


# Tạo dataset theo phiên và GID
class DatasetBuilder:
    DATASET_HEADER = [
        "sample_id",
        "gid",
        "process_name",
        "tick_index",
        "long_total_files",
        *Config.FEATURE_NAMES,
        "label",
    ]
    EXTRA_METADATA = ["timestamp_sec", "modified_file_count", "family"]

    def __init__(
        self,
        interim_dir: str | Path | None = None,
        output_csv_path: str | Path | None = None,
        window_manager: WindowManager | None = None,
        feature_extractor: FeatureExtractor | None = None,
        *,
        split: str = "train",
        max_ticks_per_gid: int | None = Config.MAX_TICKS_PER_GID,
        include_metadata: bool = False,
    ) -> None:
        paths = Config.data_paths(split)
        if max_ticks_per_gid is not None and (
            type(max_ticks_per_gid) is not int or max_ticks_per_gid < 1
        ):
            raise ValueError("max_ticks_per_gid phải là số nguyên dương hoặc None")
        self.raw_dir = paths.raw_dir if interim_dir is None else None
        self.interim_dir = Path(interim_dir) if interim_dir is not None else paths.interim_dir
        self.output_csv_path = Path(output_csv_path) if output_csv_path is not None else paths.dataset_path
        self.window_manager = window_manager or WindowManager()
        self.feature_extractor = feature_extractor or FeatureExtractor()
        self.max_ticks_per_gid = max_ticks_per_gid
        self.include_metadata = include_metadata

    def discover_interim_files(self) -> list[tuple[Path, str, int]]:
        sessions = discover_sessions(self.interim_dir)
        # Bỏ qua phiên đã gỡ khỏi Raw
        if self.raw_dir is not None:
            raw_ids = {sid for _, sid, _ in discover_sessions(self.raw_dir)}
            stale = {sid for _, sid, _ in sessions} - raw_ids
            if raw_ids and stale:
                warnings.warn(f"Bỏ qua phiên Interim không còn trong Raw: {sorted(stale)}")
                sessions = [item for item in sessions if item[1] in raw_ids]
        return sessions

    @staticmethod
    def _family(sid: str, label: int) -> str:
        if not label:
            return "benign"
        name = re.sub(r"^(ransomware|ransom|malware)_", "", Path(sid).name.lower())
        return re.sub(r"(_test|_\d+)+$", "", name) or "unknown"

    # Trích xuất tick của một phiên
    def process_interim_file(
        self,
        csv_path: str | Path,
        sample_id: str | None = None,
        label: int = 0,
    ) -> list[dict[str, Any]]:
        file_path = Path(csv_path)
        if not file_path.exists():
            raise FileNotFoundError(f"Không tìm thấy log CSV sạch: {file_path}")

        sid = sample_id or file_path.stem
        self.window_manager.reset()
        vectors = []
        completed = set()
        changed_paths = defaultdict(set)
        modified_count = Counter()
        family = self._family(sid, label)

        with file_path.open("r", newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            missing = set(RAW_COLUMNS) - set(reader.fieldnames or [])
            if missing:
                raise ValueError(f"{file_path.name} thiếu cột {sorted(missing)}")
            for row in reader:
                gid = int(row["gid"])
                # Bỏ qua GID đã đủ tick
                if gid in completed:
                    continue
                if self.include_metadata and row["operation"] in {"WRITE", "RENAME", "DELETE"}:
                    # Ước lượng theo đường dẫn, gộp lần đổi tên
                    old = _norm_path(row["file_path"])
                    paths = changed_paths[gid]
                    if old not in paths:
                        modified_count[gid] += 1
                        paths.add(old)
                    if row["operation"] == "RENAME" and row["new_file_path"]:
                        paths.discard(old)
                        paths.add(_norm_path(row["new_file_path"]))
                tick_data = self.window_manager.add_event(row)
                if tick_data is None:
                    continue

                short_w, med_w, long_w, tick_idx, proc_name = tick_data
                vec = self.feature_extractor.extract_features(
                    short_w=short_w,
                    med_w=med_w,
                    long_w=long_w,
                    sample_id=sid,
                    gid=gid,
                    process_name=proc_name,
                    tick_index=tick_idx,
                    label=label,
                )
                if self.include_metadata:
                    vec.update(
                        timestamp_sec=float(row["timestamp_sec"]),
                        modified_file_count=modified_count[gid],
                        family=family,
                    )
                vectors.append(vec)
                if tick_idx == self.max_ticks_per_gid:
                    completed.add(gid)

        vectors.sort(key=lambda v: (v["gid"], v["tick_index"]))
        return vectors

    def build(self) -> Path:
        sessions = self.discover_interim_files()
        if not sessions:
            raise RuntimeError(f"Không tìm thấy file .csv sạch nào trong {self.interim_dir}")
        if self.output_csv_path.resolve().is_relative_to(self.interim_dir.resolve()):
            raise ValueError("Dataset đầu ra phải nằm ngoài thư mục Interim")

        self.output_csv_path.parent.mkdir(parents=True, exist_ok=True)

        header = self.DATASET_HEADER + (self.EXTRA_METADATA if self.include_metadata else [])
        with TemporaryDirectory(dir=self.output_csv_path.parent) as staging:
            temp_path = Path(staging) / self.output_csv_path.name
            with temp_path.open("w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=header)
                writer.writeheader()
                total = 0
                for csv_path, sample_id, label in sessions:
                    vectors = self.process_interim_file(csv_path, sample_id, label)
                    if not vectors:
                        warnings.warn(f"{sample_id} không đủ dữ liệu để tạo tick.")
                    writer.writerows(vectors)
                    total += len(vectors)
                if not total:
                    raise ValueError("Không có tick hợp lệ, giữ nguyên dataset cũ.")
            temp_path.replace(self.output_csv_path)

        return self.output_csv_path
