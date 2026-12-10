from pathlib import Path
from typing import Set, List


# Hằng số cấu hình và đường dẫn dùng chung cho toàn bộ pipeline Python.
class Config:
    # 1. Đường dẫn dự án
    PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]
    DATA_DIR: Path = PROJECT_ROOT / "Data"
    RAW_DATA_DIR: Path = DATA_DIR / "Raw"              # Log CSV xuất thẳng từ RansomAgent.exe
    INTERIM_DATA_DIR: Path = DATA_DIR / "Interim"      # Log CSV đã lọc sạch từ CleanRawData.ipynb
    PROCESSED_DATA_DIR: Path = DATA_DIR / "Processed"  # Tập đặc trưng đã trích xuất (dataset.csv)
    MODELS_DIR: Path = PROJECT_ROOT / "Models"
    REPORTS_DIR: Path = PROJECT_ROOT / "Reports"
    FIGURES_DIR: Path = REPORTS_DIR / "Figures"
    DATASET_FILENAME: str = "dataset.csv"

    # 2. Tham số cửa sổ trượt & Tick
    N_BASE: int = 10
    SHORT_WINDOW_SIZE: int = 10
    MEDIUM_WINDOW_SIZE: int = 50
    EPSILON: float = 1e-6
    MIN_DURATION_FLOOR_SEC: float = 0.005

    # 3. Ngưỡng Shannon Entropy (khớp MinifilterDriver/entropy.h)
    ENTROPY_SAMPLE_SIZE: int = 65536
    HIGH_ENTROPY_THRESHOLD: float = 7.0

    # 4. Đuôi file giám sát & tiến trình loại trừ
    MONITORED_EXTENSIONS: Set[str] = {
        ".docx", ".xlsx", ".pdf", ".txt", ".csv", ".json",
        ".py", ".sql", ".html", ".xml", ".cpp",
        ".db", ".sqlite", ".ini", ".yaml", ".log",
        ".jpg", ".png",
        ".rar", ".7z", ".zip", ".tar.gz",
    }

    EXCLUDED_PROCESSES: Set[str] = {
        "ransomagent.exe",
        "searchprotocolhost.exe",
        "searchindexer.exe",
        "msmpeng.exe",
    }

    # 5. Siêu tham số huấn luyện ML
    RANDOM_STATE: int = 42
    TEST_SIZE: float = 0.20
    VAL_SIZE: float = 0.20

    # 6. Danh sách đúng 33 đặc trưng (16 Short + 9 Medium + 8 Long)
    FEATURE_NAMES: List[str] = [
        # Short Window (16)
        "short_duration_sec",
        "short_write_ops_per_sec",
        "short_read_ops_per_sec",
        "short_write_bytes_per_sec",
        "short_write_ops_per_file",
        "short_write_bytes_per_file",
        "short_read_to_write_ratio",
        "short_mean_entropy",
        "short_max_entropy",
        "short_entropy_diff",
        "short_high_entropy_ratio",
        "short_rename_count",
        "short_delete_count",
        "short_ext_diversity",
        "short_new_ext_files_ratio",
        "short_inplace_rewrite_ratio",
        # Medium Window (9)
        "med_duration_sec",
        "med_write_ops_per_sec",
        "med_read_to_write_ratio",
        "med_mean_entropy",
        "med_high_entropy_ratio",
        "med_rename_count",
        "med_delete_count",
        "med_ext_diversity",
        "med_dir_traversal_count",
        # Long Window (8)
        "long_duration_sec",
        "long_mean_entropy",
        "long_entropy_diff",
        "long_high_entropy_ratio",
        "long_rename_ratio",
        "long_delete_ratio",
        "long_new_ext_files_ratio",
        "long_inplace_rewrite_ratio",
    ]
