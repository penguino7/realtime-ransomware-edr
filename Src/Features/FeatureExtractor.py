import ntpath
from collections import Counter, defaultdict
from math import fsum
from typing import Any, Dict, List, Optional

try:
    from ..Core.Config import Config
except (ImportError, ValueError):
    from Src.Core.Config import Config


def _ratio(numerator: float, denominator: float) -> float:
    return round(numerator / denominator, 4) if denominator > 0 else 0.0


class FeatureExtractor:
    MAX_READ_TO_WRITE_RATIO = 100.0

    def __init__(
        self,
        epsilon: float = Config.EPSILON,
        min_duration_floor: float = Config.MIN_DURATION_FLOOR_SEC,
        high_entropy_threshold: float = Config.HIGH_ENTROPY_THRESHOLD,
        pos_dh_threshold: float = Config.POS_DH_THRESHOLD,
        max_read_to_write_ratio: float = MAX_READ_TO_WRITE_RATIO,
    ) -> None:
        self.epsilon = epsilon
        self.min_duration_floor = min_duration_floor
        self.high_entropy_threshold = high_entropy_threshold
        self.pos_dh_threshold = pos_dh_threshold
        self.max_read_to_write_ratio = max_read_to_write_ratio

    def _read_to_write_ratio(self, reads: int, writes: int) -> float:
        if writes == 0:
            return self.max_read_to_write_ratio if reads else 0.0
        return round(min(reads / writes, self.max_read_to_write_ratio), 4)

    # Chia ΔH theo tổng file ghi để tránh 1 file baseline lệch kéo cả cửa sổ.
    def _entropy_stats(self, window: Dict[str, Any], prefix: str) -> Dict[str, float]:
        pairs = window["entropy_pairs"]
        diffs = [d for _, d in pairs if d is not None]
        pos_diffs = [d for d in diffs if d > self.pos_dh_threshold]
        count = len(pairs)
        total_files = len(window["distinct_files"])
        stats = {
            f"{prefix}_high_entropy_ratio": _ratio(
                sum(h >= self.high_entropy_threshold for h, _ in pairs), count
            ),
            f"{prefix}_effective_dh": _ratio(fsum(diffs), max(count, 1)),
        }
        if prefix == "short":
            stats["short_effective_max_dh"] = round(
                max(diffs, default=0.0) * min(len(diffs) / 3.0, 1.0), 4
            )
        if prefix != "med":
            stats[f"{prefix}_entropy_coverage"] = _ratio(count, total_files)
            stats[f"{prefix}_baseline_coverage"] = _ratio(len(diffs), count)
            stats[f"{prefix}_pos_dh_files_ratio"] = _ratio(len(pos_diffs), total_files)
            stats[f"{prefix}_high_ent_pos_dh_ratio"] = _ratio(
                sum(
                    h >= self.high_entropy_threshold
                    and d is not None
                    and d > self.pos_dh_threshold
                    for h, d in pairs
                ),
                total_files,
            )
            stats[f"{prefix}_unseen_high_ent_ratio"] = _ratio(
                sum(h >= self.high_entropy_threshold and d is None for h, d in pairs),
                count,
            )
        return stats

    # Short và Medium dùng bộ đếm theo đường dẫn.
    def _recent_stats(self, window: Dict[str, Any], prefix: str) -> Dict[str, float]:
        paths = window["distinct_files"]
        reads, writes = window["read_count"], window["write_count"]
        elapsed = window["end_time"] - window["start_time"]
        duration = max(0.0, round(elapsed, 6))
        seconds = max(duration, self.min_duration_floor)
        extensions = {ntpath.splitext(p)[1] for p in paths} - {""}
        stats = {
            f"{prefix}_duration_sec": duration,
            f"{prefix}_write_ops_per_sec": _ratio(writes, seconds),
            f"{prefix}_read_to_write_ratio": self._read_to_write_ratio(reads, writes),
            f"{prefix}_delete_count": window["delete_count"],
            f"{prefix}_ext_diversity": _ratio(len(extensions), len(paths) + self.epsilon),
            **self._entropy_stats(window, prefix),
        }
        if prefix == "med":
            stats["med_rename_count"] = window["rename_count"]
        if prefix == "short":
            size = window["write_bytes"]
            files = max(len(paths), 1)
            stats.update(
                short_read_ops_per_sec=_ratio(reads, seconds),
                short_write_bytes_per_sec=_ratio(size, seconds),
                short_write_ops_per_file=_ratio(writes, files),
                short_write_bytes_per_file=_ratio(size, files),
            )
        return stats

    # Short và Long dùng lịch sử theo đường dẫn.
    def _path_stats(self, window: Dict[str, Any], prefix: str) -> Dict[str, float]:
        files = len(window["distinct_files"])
        written = window["written_files_count"]
        changed = window["modified_parts"]
        dirs = set()
        names = set()
        for parent, name in changed:
            dirs.add(parent)
            names.add(name)

        stats = {
            f"{prefix}_inplace_rewrite_ratio": _ratio(written, files + self.epsilon),
            f"{prefix}_dir_spread": _ratio(len(dirs), len(changed)),
            f"{prefix}_repeat_write": _ratio(window["repeat_write_count"], written),
            f"{prefix}_read_share": _ratio(window["read_files_count"], files),
        }
        if prefix == "long":
            stats["long_repeated_basename"] = _ratio(len(changed) - len(names), len(changed))
        return stats

    @staticmethod
    def _rename_convergence(renames: list) -> float:
        counts = Counter()
        sources = defaultdict(set)
        for rename in renames:
            src, dst = rename.source_ext, rename.target_ext
            if dst and src != dst:
                counts[dst] += 1
                if src:
                    sources[dst].add(src)

        # Mỗi nhóm phải có ít nhất hai đuôi nguồn khác rỗng.
        largest = max((counts[ext] for ext, group in sources.items() if len(group) >= 2), default=0)
        return _ratio(largest, len(renames))

    def extract_short(self, short_w: Dict[str, Any]) -> Dict[str, Any]:
        renames = short_w["renames"]
        return {
            **self._recent_stats(short_w, "short"),
            **self._path_stats(short_w, "short"),
            "short_rename_ratio": _ratio(len(renames), len(short_w["distinct_files"])),
            "short_appended_suffix_ratio": _ratio(sum(r.appended for r in renames), len(renames)),
        }

    def extract_medium(self, med_w: Dict[str, Any]) -> Dict[str, Any]:
        return self._recent_stats(med_w, "med")

    def extract_long(self, long_w: Dict[str, Any]) -> Dict[str, Any]:
        files = len(long_w["distinct_files"])
        renames = long_w["renames"]
        return {
            "long_total_files": files,
            "long_duration_sec": max(0.0, round(long_w["end_time"] - long_w["start_time"], 6)),
            **self._entropy_stats(long_w, "long"),
            **self._path_stats(long_w, "long"),
            "long_unique_rename": _ratio(len(renames), files),
            "long_unique_delete": _ratio(long_w["deleted_files_count"], files),
            "long_appended_suffix_ratio": _ratio(sum(r.appended for r in renames), len(renames)),
            "long_rename_convergence_ratio": self._rename_convergence(renames),
            "long_rename_after_write": _ratio(sum(r.after_write for r in renames), len(renames)),
            "long_read_before_write": _ratio(
                long_w["read_before_write_count"], long_w["written_files_count"]
            ),
        }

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

        features = self.extract_short(short_w)
        features.update(self.extract_medium(med_w))
        features.update(self.extract_long(long_w))
        row["long_total_files"] = features["long_total_files"]
        row.update((name, features[name]) for name in Config.FEATURE_NAMES)

        if label is not None:
            row["label"] = int(label)
        return row

    @staticmethod
    def to_feature_list(features_dict: Dict[str, Any]) -> List[float]:
        return [float(features_dict[name]) for name in Config.FEATURE_NAMES]
