from pathlib import Path
from typing import List, NamedTuple, Set


class DataPaths(NamedTuple):
    raw_dir: Path
    interim_dir: Path
    dataset_path: Path


# Cấu hình dùng chung
class Config:
    # 1. Đường dẫn dự án
    PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]
    DATA_DIR: Path = PROJECT_ROOT / "Data"
    RAW_DATA_DIR: Path = DATA_DIR / "Raw"
    RAW_TEST_DIR: Path = DATA_DIR / "RawTest"
    INTERIM_DATA_DIR: Path = DATA_DIR / "Interim"
    INTERIM_TEST_DIR: Path = DATA_DIR / "InterimTest"
    PROCESSED_DATA_DIR: Path = DATA_DIR / "Processed"
    MODELS_DIR: Path = PROJECT_ROOT / "Models"
    REPORTS_DIR: Path = PROJECT_ROOT / "Reports"
    FIGURES_DIR: Path = REPORTS_DIR / "Figures"
    DATASET_FILENAME: str = "dataset.csv"
    TEST_DATASET_FILENAME: str = "test_dataset.csv"

    @classmethod
    def data_paths(cls, split: str = "train") -> DataPaths:
        if split == "train":
            return DataPaths(cls.RAW_DATA_DIR, cls.INTERIM_DATA_DIR,
                             cls.PROCESSED_DATA_DIR / cls.DATASET_FILENAME)
        if split == "test":
            return DataPaths(cls.RAW_TEST_DIR, cls.INTERIM_TEST_DIR,
                             cls.PROCESSED_DATA_DIR / cls.TEST_DATASET_FILENAME)
        raise ValueError("split phải là 'train' hoặc 'test'")

    # GID mặc định theo phiên
    SESSION_TARGET_GIDS = {
        "train": {
            "benign_office_media_01": [7],
            "ransom_akira_01": [9],
            "ransom_blackbasta_01": [8],
            "ransom_cerber_01": [13],
            "ransom_conti_01": [12],
            "ransom_jigsaw_01": [48],
            "ransom_lockbit_01": [36],
            "ransom_locky_01": [17],
            "ransom_ryuk_01": [12],
        },
        "test": {
            "benign_browser_test": [14, 34, 38],
            "benign_dev_test": [8],
            "benign_installer_other_test": [15],
            "ransom_babuk_test": [3],
            "ransom_maze_test": [16],
            "ransom_phobos_test": [49],
            "ransom_thanos_test": [18],
            "ransom_wannacry_test": [18],
        },
    }

    # 2. Cửa sổ và tick
    N_BASE: int = 10
    MAX_TICKS_PER_GID: int = 250
    SHORT_WINDOW_SIZE: int = 10
    MEDIUM_WINDOW_SIZE: int = 50
    EPSILON: float = 1e-6
    MIN_DURATION_FLOOR_SEC: float = 0.005

    # 3. Entropy theo entropy.h
    ENTROPY_SAMPLE_SIZE: int = 65536
    HIGH_ENTROPY_THRESHOLD: float = 7.0

    # 4. Bộ lọc file và tiến trình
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

    # 5. Huấn luyện
    RANDOM_STATE: int = 42
    N_SPLITS: int = 5
    N_ITER: int = 20
    THRESHOLD_MIN: float = 0.10
    THRESHOLD_MAX: float = 0.90
    THRESHOLD_STEP: float = 0.01

    # 6. Xác nhận và đánh giá
    CONFIRM_WINDOW: int = 3
    CONFIRM_REQUIRED: int = 2
    MAX_TARGET_FPR: float = 0.005
    MAX_FALSE_CONFIRMATIONS: int = 0  # Số phiên benign bị xác nhận nhầm trên OOF
    EDR_TICKS: tuple[int, ...] = (1, 3, 5, 10)
    EDS_ALPHA: float = 0.8

    # 7. Đặc trưng ML (33)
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
        "short_max_entropy_diff",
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
        "med_entropy_diff",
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
