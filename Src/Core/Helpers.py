from pathlib import Path
from typing import List

from .Config import Config


# Trả về danh sách thư mục mồi DecoyDocs dùng chung cho FileGenerator & WorkloadSimulator
def get_monitored_directories() -> List[Path]:
    home = Path.home()
    standard_user_folders = (
        "Desktop",
        "Documents",
        "Downloads",
        "Pictures",
        "Contacts",
        "Favorites",
        "Music",
        "Videos",
    )

    directories: List[Path] = [
        home / folder_name / "DecoyDocs"
        for folder_name in standard_user_folders
    ]

    for drive in ("C:\\", "D:\\"):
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


# Tạo sẵn các thư mục dữ liệu, mô hình và báo cáo nếu chưa tồn tại
def ensure_directories() -> None:
    for directory in (
        Config.RAW_DATA_DIR,
        Config.INTERIM_DATA_DIR,
        Config.PROCESSED_DATA_DIR,
        Config.MODELS_DIR,
        Config.REPORTS_DIR,
        Config.FIGURES_DIR,
    ):
        directory.mkdir(parents=True, exist_ok=True)
