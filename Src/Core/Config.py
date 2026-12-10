from pathlib import Path
from typing import Set, Dict, Any, List


# Lớp quản lý toàn bộ cấu hình và hằng số vận hành của hệ thống EDR.
class Config:
    # =========================================================================
    # 1. ĐƯỜNG DẪN DỰ ÁN (PROJECT DIRECTORY LAYOUT)
    # =========================================================================
    PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

    DATA_DIR: Path = PROJECT_ROOT / "Data"
    RAW_DATA_DIR: Path = DATA_DIR / "Raw"              # Log CSV xuất thẳng từ UserAgent (RansomAgent.exe)
    PROCESSED_DATA_DIR: Path = DATA_DIR / "Processed"  # Tập đặc trưng đã trích xuất (dataset.csv)

    MODELS_DIR: Path = PROJECT_ROOT / "Models"
    REPORTS_DIR: Path = PROJECT_ROOT / "Reports"
    FIGURES_DIR: Path = REPORTS_DIR / "Figures"

    DATASET_FILENAME: str = "dataset.csv"

    # =========================================================================
    # 2. CƠ CHẾ TICK & 3 TẦNG CỬA SỔ TRƯỢT (SLIDING WINDOWS & TICKS)
    # =========================================================================
    N_BASE: int = 10                       # Bắn Tick mỗi N_BASE file riêng biệt để giới hạn thiệt hại
    SHORT_WINDOW_SIZE: int = 10            # Cửa sổ ngắn: 10 file gần nhất
    MEDIUM_WINDOW_SIZE: int = 50           # Cửa sổ vừa: 50 file gần nhất
    EPSILON: float = 1e-6                  # Chống chia 0
    MIN_DURATION_FLOOR_SEC: float = 0.005  # Ngưỡng sàn 5ms tránh tốc độ ảo khi I/O hoàn thành tức thì

    # =========================================================================
    # 3. ĐỊNH CHUẨN ĐO LƯỜNG SHANNON ENTROPY (MINIFILTER KERNEL)
    # =========================================================================
    ENTROPY_SAMPLE_SIZE: int = 65536       # 64KB đầu buffer (khớp ENTROPY_SIZE trong MinifilterDriver/entropy.h)
    HIGH_ENTROPY_THRESHOLD: float = 7.0    # Ngưỡng xác định khối dữ liệu mã hóa / entropy cao

    # =========================================================================
    # 4. THAM SỐ LỌC LOG MINIFILTER & ĐUÔI FILE GIÁM SÁT
    # =========================================================================
    # 22 phần mở rộng tệp tin mồi (Decoy Files)
    MONITORED_EXTENSIONS: Set[str] = {
        ".docx", ".xlsx", ".pdf", ".txt", ".csv", ".json",
        ".py", ".sql", ".html", ".xml", ".cpp",
        ".db", ".sqlite", ".ini", ".yaml", ".log",
        ".jpg", ".png",
        ".rar", ".7z", ".zip", ".tar.gz",
    }

    # Loại trừ chính UserAgent thu log và tiến trình nền Windows không thuộc mẫu
    EXCLUDED_PROCESSES: Set[str] = {
        "ransomagent.exe",
        "searchprotocolhost.exe",
        "searchindexer.exe",
        "msmpeng.exe",
    }

    # =========================================================================
    # 5. SIÊU THAM SỐ HUẤN LUYỆN HỌC MÁY (MACHINE LEARNING)
    # =========================================================================
    RANDOM_STATE: int = 42
    TEST_SIZE: float = 0.20
    VAL_SIZE: float = 0.20

    # Danh sách 33 đặc trưng chuẩn hóa (16 Short + 9 Medium + 8 Long)
    FEATURE_NAMES: List[str] = [
        # --- Short Window (16 features) ---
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
        # --- Medium Window (9 features) ---
        "med_duration_sec",
        "med_write_ops_per_sec",
        "med_read_to_write_ratio",
        "med_mean_entropy",
        "med_high_entropy_ratio",
        "med_rename_count",
        "med_delete_count",
        "med_ext_diversity",
        "med_dir_traversal_count",
        # --- Long Window (8 features) ---
        "long_duration_sec",
        "long_mean_entropy",
        "long_entropy_diff",
        "long_high_entropy_ratio",
        "long_rename_ratio",
        "long_delete_ratio",
        "long_new_ext_files_ratio",
        "long_inplace_rewrite_ratio",
    ]

    # =========================================================================
    # 6. PHƯƠNG THỨC TIỆN ÍCH (Dùng chung cho FileGenerator & WorkloadSimulator)
    # =========================================================================
    @classmethod
    def get_monitored_directories(cls) -> List[Path]:
        home = Path.home()
        standard_user_folders = [
            "Desktop",
            "Documents",
            "Downloads",
            "Pictures",
            "Contacts",
            "Favorites",
            "Music",
            "Videos",
        ]

        directories: List[Path] = [
            home / folder_name / "DecoyDocs"
            for folder_name in standard_user_folders
        ]

        for drive in ["C:\\", "D:\\"]:
            drive_path = Path(drive)
            if drive_path.exists():
                decoy_drive_folder = drive_path / "DecoyDocs"
                try:
                    test_dir = decoy_drive_folder / ".test_write"
                    test_dir.mkdir(parents=True, exist_ok=True)
                    test_dir.rmdir()
                    directories.append(decoy_drive_folder)
                except (PermissionError, OSError):
                    pass

        if not directories:
            directories.append(Path.cwd() / "DecoyDocs")

        return directories

    @classmethod
    def ensure_directories(cls) -> None:
        for directory in (
            cls.RAW_DATA_DIR,
            cls.PROCESSED_DATA_DIR,
            cls.MODELS_DIR,
            cls.REPORTS_DIR,
            cls.FIGURES_DIR,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    @classmethod
    def to_dict(cls) -> Dict[str, Any]:
        return {
            "PROJECT_ROOT": str(cls.PROJECT_ROOT),
            "N_BASE": cls.N_BASE,
            "SHORT_WINDOW_SIZE": cls.SHORT_WINDOW_SIZE,
            "MEDIUM_WINDOW_SIZE": cls.MEDIUM_WINDOW_SIZE,
            "EPSILON": cls.EPSILON,
            "ENTROPY_SAMPLE_SIZE": cls.ENTROPY_SAMPLE_SIZE,
            "HIGH_ENTROPY_THRESHOLD": cls.HIGH_ENTROPY_THRESHOLD,
            "RANDOM_STATE": cls.RANDOM_STATE,
            "TEST_SIZE": cls.TEST_SIZE,
            "VAL_SIZE": cls.VAL_SIZE,
            "TOTAL_FEATURES": len(cls.FEATURE_NAMES),
        }
