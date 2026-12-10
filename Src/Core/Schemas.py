from enum import Enum
from pathlib import Path
from dataclasses import dataclass, field
from typing import List, Set, Optional, Dict, Any


# 5 thao tác I/O chuẩn xuất ra từ Minifilter Driver (RansomShared.h -> irp_logger.c)
class IRPOperation(str, Enum):
    CREATE = "CREATE"
    WRITE = "WRITE"
    RENAME = "RENAME"
    DELETE = "DELETE"
    READ = "READ"

    @classmethod
    def from_str(cls, op_name: str) -> Optional["IRPOperation"]:
        op_upper = op_name.strip().upper()
        try:
            return cls(op_upper)
        except ValueError:
            return None


# Đại diện cho 1 dòng log IRP chuẩn hóa từ RansomAgent.exe (10 cột CSV).
# Quy ước từ Kernel: entropy == -1.0 nghĩa là thao tác không đo entropy
# (CREATE, RENAME, DELETE, READ với ByteOffset > 0, hoặc WRITE không map được buffer).
@dataclass(slots=True)
class IRPEvent:
    timestamp: float                  # Thời gian tương đối (giây) từ timestamp_sec hoặc timestamp_raw / 1e7
    pid: int                          # Process ID thực thi thao tác
    gid: int                          # Group ID cây tiến trình do Minifilter cấp phát
    process_name: str                 # Tên tiến trình thực thi
    operation: IRPOperation           # CREATE, WRITE, RENAME, DELETE, READ
    file_path: str                    # Đường dẫn NT gốc của tệp bị tác động
    new_path: Optional[str] = None    # Đường dẫn đích mới (chỉ có ở OP_RENAME)
    size_bytes: int = 0               # Số byte thực tế đọc/ghi (data_length)
    entropy: float = -1.0             # Shannon Entropy đo trên RAM (-1.0 nếu không đo)

    @property
    def extension(self) -> str:
        target = self.new_path if (self.operation == IRPOperation.RENAME and self.new_path) else self.file_path
        return Path(target).suffix.lower() if target else ""


# Lát cắt dữ liệu trong cửa sổ trượt (Short, Medium hoặc Long) tại một Tick.
@dataclass(slots=True)
class WindowSlice:
    window_type: str                  # "SHORT", "MEDIUM" hoặc "LONG"
    events: List[IRPEvent] = field(default_factory=list)
    distinct_files: Set[str] = field(default_factory=set)
    start_time: float = 0.0
    end_time: float = 0.0

    @property
    def duration_sec(self) -> float:
        return max(0.0, round(self.end_time - self.start_time, 6))

    @property
    def total_write_bytes(self) -> int:
        return sum(ev.size_bytes for ev in self.events if ev.operation == IRPOperation.WRITE)

    @property
    def write_ops_count(self) -> int:
        return sum(1 for ev in self.events if ev.operation == IRPOperation.WRITE)

    @property
    def read_ops_count(self) -> int:
        return sum(1 for ev in self.events if ev.operation == IRPOperation.READ)

    @property
    def rename_count(self) -> int:
        return sum(1 for ev in self.events if ev.operation == IRPOperation.RENAME)

    @property
    def delete_count(self) -> int:
        return sum(1 for ev in self.events if ev.operation == IRPOperation.DELETE)


# Vector đặc trưng hoàn chỉnh của một Tick (Metadata + 33 đặc trưng + Label)
@dataclass(slots=True)
class FeatureVector:
    # 1. Metadata định danh (4 cột)
    sample_id: str
    gid: int
    process_name: str
    tick_index: int

    # 2. Short Window Features (16 đặc trưng)
    short_duration_sec: float
    short_write_ops_per_sec: float
    short_read_ops_per_sec: float
    short_write_bytes_per_sec: float
    short_write_ops_per_file: float
    short_write_bytes_per_file: float
    short_read_to_write_ratio: float
    short_mean_entropy: float
    short_max_entropy: float
    short_entropy_diff: float
    short_high_entropy_ratio: float
    short_rename_count: int
    short_delete_count: int
    short_ext_diversity: float
    short_new_ext_files_ratio: float
    short_inplace_rewrite_ratio: float

    # 3. Medium Window Features (9 đặc trưng)
    med_duration_sec: float
    med_write_ops_per_sec: float
    med_read_to_write_ratio: float
    med_mean_entropy: float
    med_high_entropy_ratio: float
    med_rename_count: int
    med_delete_count: int
    med_ext_diversity: float
    med_dir_traversal_count: int

    # 4. Long Window Features (1 metadata quy mô + 8 đặc trưng)
    long_total_files: int
    long_duration_sec: float
    long_mean_entropy: float
    long_entropy_diff: float
    long_high_entropy_ratio: float
    long_rename_ratio: float
    long_delete_ratio: float
    long_new_ext_files_ratio: float
    long_inplace_rewrite_ratio: float

    # 5. Target Label (1 cột)
    label: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sample_id": self.sample_id,
            "gid": self.gid,
            "process_name": self.process_name,
            "tick_index": self.tick_index,
            "short_duration_sec": self.short_duration_sec,
            "short_write_ops_per_sec": self.short_write_ops_per_sec,
            "short_read_ops_per_sec": self.short_read_ops_per_sec,
            "short_write_bytes_per_sec": self.short_write_bytes_per_sec,
            "short_write_ops_per_file": self.short_write_ops_per_file,
            "short_write_bytes_per_file": self.short_write_bytes_per_file,
            "short_read_to_write_ratio": self.short_read_to_write_ratio,
            "short_mean_entropy": self.short_mean_entropy,
            "short_max_entropy": self.short_max_entropy,
            "short_entropy_diff": self.short_entropy_diff,
            "short_high_entropy_ratio": self.short_high_entropy_ratio,
            "short_rename_count": self.short_rename_count,
            "short_delete_count": self.short_delete_count,
            "short_ext_diversity": self.short_ext_diversity,
            "short_new_ext_files_ratio": self.short_new_ext_files_ratio,
            "short_inplace_rewrite_ratio": self.short_inplace_rewrite_ratio,
            "med_duration_sec": self.med_duration_sec,
            "med_write_ops_per_sec": self.med_write_ops_per_sec,
            "med_read_to_write_ratio": self.med_read_to_write_ratio,
            "med_mean_entropy": self.med_mean_entropy,
            "med_high_entropy_ratio": self.med_high_entropy_ratio,
            "med_rename_count": self.med_rename_count,
            "med_delete_count": self.med_delete_count,
            "med_ext_diversity": self.med_ext_diversity,
            "med_dir_traversal_count": self.med_dir_traversal_count,
            "long_total_files": self.long_total_files,
            "long_duration_sec": self.long_duration_sec,
            "long_mean_entropy": self.long_mean_entropy,
            "long_entropy_diff": self.long_entropy_diff,
            "long_high_entropy_ratio": self.long_high_entropy_ratio,
            "long_rename_ratio": self.long_rename_ratio,
            "long_delete_ratio": self.long_delete_ratio,
            "long_new_ext_files_ratio": self.long_new_ext_files_ratio,
            "long_inplace_rewrite_ratio": self.long_inplace_rewrite_ratio,
            "label": self.label,
        }

    def to_feature_list(self) -> List[float]:
        return [
            self.short_duration_sec,
            self.short_write_ops_per_sec,
            self.short_read_ops_per_sec,
            self.short_write_bytes_per_sec,
            self.short_write_ops_per_file,
            self.short_write_bytes_per_file,
            self.short_read_to_write_ratio,
            self.short_mean_entropy,
            self.short_max_entropy,
            self.short_entropy_diff,
            self.short_high_entropy_ratio,
            float(self.short_rename_count),
            float(self.short_delete_count),
            self.short_ext_diversity,
            self.short_new_ext_files_ratio,
            self.short_inplace_rewrite_ratio,
            self.med_duration_sec,
            self.med_write_ops_per_sec,
            self.med_read_to_write_ratio,
            self.med_mean_entropy,
            self.med_high_entropy_ratio,
            float(self.med_rename_count),
            float(self.med_delete_count),
            self.med_ext_diversity,
            float(self.med_dir_traversal_count),
            self.long_duration_sec,
            self.long_mean_entropy,
            self.long_entropy_diff,
            self.long_high_entropy_ratio,
            self.long_rename_ratio,
            self.long_delete_ratio,
            self.long_new_ext_files_ratio,
            self.long_inplace_rewrite_ratio,
        ]
