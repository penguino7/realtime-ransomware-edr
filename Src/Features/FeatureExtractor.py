import os
from math import fsum
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

try:
    from ..Core.Config import Config
except (ImportError, ValueError):
    from Src.Core.Config import Config


# Trích xuất 33 đặc trưng hành vi từ 3 lát cắt cửa sổ (Short / Medium / Long).
class FeatureExtractor:
    MAX_READ_TO_WRITE_RATIO: float = 100.0

    def __init__(
        self,
        epsilon: Optional[float] = None,
        min_duration_floor: Optional[float] = None,
        high_entropy_threshold: Optional[float] = None,
        monitored_extensions: Optional[Set[str]] = None,
        max_read_to_write_ratio: Optional[float] = None,
    ) -> None:
        self.epsilon: float = epsilon if epsilon is not None else Config.EPSILON
        self.min_duration_floor: float = (
            min_duration_floor if min_duration_floor is not None else Config.MIN_DURATION_FLOOR_SEC
        )
        self.high_entropy_threshold: float = (
            high_entropy_threshold if high_entropy_threshold is not None else Config.HIGH_ENTROPY_THRESHOLD
        )
        self.monitored_extensions: Set[str] = (
            monitored_extensions if monitored_extensions is not None else Config.MONITORED_EXTENSIONS
        )
        self.compound_extensions = tuple(ext for ext in self.monitored_extensions if ext.count(".") > 1)
        self.max_read_to_write_ratio: float = (
            max_read_to_write_ratio if max_read_to_write_ratio is not None else self.MAX_READ_TO_WRITE_RATIO
        )

    # Tỷ lệ Đọc/Ghi có chặn trần khi write_ops == 0
    def _read_to_write_ratio(self, read_ops: int, write_ops: int) -> float:
        if write_ops == 0:
            return self.max_read_to_write_ratio if read_ops > 0 else 0.0
        return round(min(read_ops / write_ops, self.max_read_to_write_ratio), 4)

    # Gom số liệu cơ bản dùng chung (hỗ trợ cả 'events' thô lẫn bộ đếm tích lũy của Long Window)
    def _summarize_window(self, w: Dict[str, Any]) -> Dict[str, Any]:
        distinct_files: Set[str] = set(w.get("distinct_files", ()))
        entropy_pairs: Iterable[Tuple[float, float]] = w.get("entropy_pairs", ())

        if "events" in w:
            events: List[Dict[str, Any]] = w["events"]
            start_time = float(w["start_time"]) if "start_time" in w else (
                float(events[0]["timestamp"]) if events else 0.0
            )
            end_time = float(w["end_time"]) if "end_time" in w else (
                float(events[-1]["timestamp"]) if events else 0.0
            )

            write_ops = 0
            read_ops = 0
            write_bytes = 0
            rename_count = 0
            delete_count = 0
            written_files: Set[str] = set()

            for ev in events:
                op = ev.get("operation", "")
                if op == "WRITE":
                    write_ops += 1
                    write_bytes += int(ev.get("size_bytes", 0) or 0)
                    tpath = ev.get("target_path") or ev.get("file_path") or ""
                    if tpath:
                        written_files.add(tpath.strip().lower())
                elif op == "READ":
                    read_ops += 1
                elif op == "RENAME":
                    rename_count += 1
                elif op == "DELETE":
                    delete_count += 1

            written_count = len(written_files)
        else:
            start_time = float(w.get("start_time", 0.0))
            end_time = float(w.get("end_time", 0.0))
            write_ops = int(w.get("write_ops", 0))
            read_ops = int(w.get("read_ops", 0))
            write_bytes = int(w.get("write_bytes", 0))
            rename_count = int(w.get("rename_count", 0))
            delete_count = int(w.get("delete_count", 0))
            written_count = int(w.get("written_files_count", 0))

        duration = max(0.0, round(end_time - start_time, 6))
        eff_duration = max(duration, self.min_duration_floor)
        total_files = len(distinct_files)
        eff_files = max(total_files, 1)

        # Thống kê Write-Entropy hợp lệ (>= 0.0, bỏ qua -1.0 và các thao tác không ghi)
        valid_pairs = [(float(h), float(d)) for (h, d) in entropy_pairs if float(h) >= 0.0]
        k = len(valid_pairs)
        if k > 0:
            mean_entropy = round(fsum(h for h, _ in valid_pairs) / k, 4)
            max_entropy_diff = round(max(d for _, d in valid_pairs), 4)
            entropy_diff = round(fsum(d for _, d in valid_pairs) / k, 4)
            high_entropy_ratio = round(
                sum(1 for h, _ in valid_pairs if h >= self.high_entropy_threshold) / k,
                4,
            )
        else:
            mean_entropy = 0.0
            max_entropy_diff = 0.0
            entropy_diff = 0.0
            high_entropy_ratio = 0.0

        # File tạm đã xác nhận chỉ bị loại khỏi tử số new_ext_ratio.
        confirmed_temp = w.get("confirmed_temp_paths", ())
        unique_exts: Set[str] = set()
        new_ext_count = 0
        for fpath in distinct_files:
            _, ext = os.path.splitext(fpath)
            ext = ext.lower()
            if ext:
                unique_exts.add(ext)
                if (
                    ext not in self.monitored_extensions
                    and fpath not in confirmed_temp
                    and not fpath.lower().endswith(self.compound_extensions)
                ):
                    new_ext_count += 1

        denom_f = total_files + self.epsilon
        ext_diversity = round(len(unique_exts) / denom_f, 4) if total_files > 0 else 0.0
        new_ext_ratio = round(new_ext_count / denom_f, 4) if total_files > 0 else 0.0
        inplace_ratio = round(written_count / denom_f, 4) if total_files > 0 else 0.0

        return {
            "total_files": total_files,
            "eff_files": eff_files,
            "denom_f": denom_f,
            "duration": duration,
            "eff_duration": eff_duration,
            "write_ops": write_ops,
            "read_ops": read_ops,
            "write_bytes": write_bytes,
            "rename_count": rename_count,
            "delete_count": delete_count,
            "mean_entropy": mean_entropy,
            "max_entropy_diff": max_entropy_diff,
            "entropy_diff": entropy_diff,
            "high_entropy_ratio": high_entropy_ratio,
            "ext_diversity": ext_diversity,
            "new_ext_ratio": new_ext_ratio,
            "inplace_ratio": inplace_ratio,
            "distinct_files": distinct_files,
        }

    # 1. Short Window (16 đặc trưng)
    def extract_short(self, short_w: Dict[str, Any]) -> Dict[str, Any]:
        s = self._summarize_window(short_w)
        eff_dur = s["eff_duration"]
        eff_files = s["eff_files"]

        return {
            "short_duration_sec": s["duration"],
            "short_write_ops_per_sec": round(s["write_ops"] / eff_dur, 4),
            "short_read_ops_per_sec": round(s["read_ops"] / eff_dur, 4),
            "short_write_bytes_per_sec": round(s["write_bytes"] / eff_dur, 4),
            "short_write_ops_per_file": round(s["write_ops"] / eff_files, 4),
            "short_write_bytes_per_file": round(s["write_bytes"] / eff_files, 4),
            "short_read_to_write_ratio": self._read_to_write_ratio(s["read_ops"], s["write_ops"]),
            "short_mean_entropy": s["mean_entropy"],
            "short_max_entropy_diff": s["max_entropy_diff"],
            "short_entropy_diff": s["entropy_diff"],
            "short_high_entropy_ratio": s["high_entropy_ratio"],
            "short_rename_count": s["rename_count"],
            "short_delete_count": s["delete_count"],
            "short_ext_diversity": s["ext_diversity"],
            "short_new_ext_files_ratio": s["new_ext_ratio"],
            "short_inplace_rewrite_ratio": s["inplace_ratio"],
        }

    # 2. Medium Window (9 đặc trưng)
    def extract_medium(self, med_w: Dict[str, Any]) -> Dict[str, Any]:
        s = self._summarize_window(med_w)

        return {
            "med_duration_sec": s["duration"],
            "med_write_ops_per_sec": round(s["write_ops"] / s["eff_duration"], 4),
            "med_read_to_write_ratio": self._read_to_write_ratio(s["read_ops"], s["write_ops"]),
            "med_mean_entropy": s["mean_entropy"],
            "med_high_entropy_ratio": s["high_entropy_ratio"],
            "med_rename_count": s["rename_count"],
            "med_delete_count": s["delete_count"],
            "med_ext_diversity": s["ext_diversity"],
            "med_entropy_diff": s["entropy_diff"],
        }

    # 3. Long Window (1 metadata + 8 đặc trưng)
    def extract_long(self, long_w: Dict[str, Any]) -> Dict[str, Any]:
        s = self._summarize_window(long_w)
        total_files = s["total_files"]
        denom_f = s["denom_f"]

        return {
            "long_total_files": total_files,
            "long_duration_sec": s["duration"],
            "long_mean_entropy": s["mean_entropy"],
            "long_entropy_diff": s["entropy_diff"],
            "long_high_entropy_ratio": s["high_entropy_ratio"],
            "long_rename_ratio": round(s["rename_count"] / denom_f, 4) if total_files > 0 else 0.0,
            "long_delete_ratio": round(s["delete_count"] / denom_f, 4) if total_files > 0 else 0.0,
            "long_new_ext_files_ratio": s["new_ext_ratio"],
            "long_inplace_rewrite_ratio": s["inplace_ratio"],
        }

    # Tổng hợp đầy đủ metadata (nếu truyền) + 33 đặc trưng + label (nếu truyền) thành 1 dict
    def extract_features(
        self,
        short_w: Dict[str, Any],
        med_w: Dict[str, Any],
        long_w: Dict[str, Any],
        sample_id: Optional[str] = None,
        gid: Optional[int] = None,
        process_name: Optional[str] = None,
        tick_index: Optional[int] = None,
        label: Optional[int] = None,
    ) -> Dict[str, Any]:
        row: Dict[str, Any] = {}
        if sample_id is not None:
            row["sample_id"] = sample_id
        if gid is not None:
            row["gid"] = int(gid)
        if process_name is not None:
            row["process_name"] = process_name
        if tick_index is not None:
            row["tick_index"] = int(tick_index)

        row.update(self.extract_short(short_w))
        row.update(self.extract_medium(med_w))
        row.update(self.extract_long(long_w))

        if label is not None:
            row["label"] = int(label)
        return row

    # Trả về list đúng 33 giá trị float theo thứ tự Config.FEATURE_NAMES để đưa vào model
    @staticmethod
    def to_feature_list(features_dict: Dict[str, Any]) -> List[float]:
        return [float(features_dict[name]) for name in Config.FEATURE_NAMES]
