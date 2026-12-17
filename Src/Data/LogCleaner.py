import json
import warnings
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from ..Core.Config import Config
from ..Features.WindowManager import VALID_OPS, _is_readonly_os_path, _norm_path


RAW_COLUMNS = [
    "timestamp_raw", "timestamp_sec", "pid", "gid", "process_name",
    "operation", "entropy", "data_length", "file_path", "new_file_path",
]
INT_COLUMNS = ["timestamp_raw", "pid", "gid", "data_length"]


# Gán mã phiên và nhãn cho Raw và Interim
def discover_sessions(directory: Path) -> list[tuple[Path, str, int]]:
    sessions = []
    for path in sorted(directory.rglob("*.csv")):
        rel = path.relative_to(directory)
        if not path.is_file() or any(part.startswith(".") for part in rel.parts):
            continue
        sid = rel.with_suffix("").as_posix()
        label = int("ransom" in sid.lower() or "malware" in sid.lower())
        sessions.append((path, sid, label))
    return sessions


# Lọc từng phiên theo thứ tự log
class LogCleaner:
    def __init__(
        self,
        split: str = "train",
        *,
        raw_dir: str | Path | None = None,
        interim_dir: str | Path | None = None,
    ) -> None:
        paths = Config.data_paths(split)
        self.raw_dir = Path(raw_dir) if raw_dir is not None else paths.raw_dir
        self.interim_dir = Path(interim_dir) if interim_dir is not None else paths.interim_dir
        self.split = split

    @property
    def target_gids(self) -> dict[str, list[int]]:
        # Đọc lại khi chạy ô làm sạch
        path = Config.TARGET_GIDS_PATH
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get(self.split), dict):
            raise ValueError(f"{path} thiếu mục hợp lệ cho '{self.split}'")
        targets = data[self.split]
        for sid, gids in targets.items():
            if not isinstance(gids, list) or not gids or any(type(g) is not int or g <= 0 for g in gids):
                raise ValueError(f"{path.name} cần danh sách GID nguyên dương cho {self.split}/{sid}")
        return targets

    def _sessions(self) -> list[tuple[Path, str, int]]:
        sessions = discover_sessions(self.raw_dir)
        if not sessions:
            raise FileNotFoundError(f"Không có CSV trong {self.raw_dir}")
        return sessions

    @staticmethod
    def _read(path: Path) -> tuple[pd.DataFrame, dict[str, int]]:
        df = pd.read_csv(path, keep_default_na=False, dtype=str, encoding="utf-8-sig")
        missing = set(RAW_COLUMNS) - set(df)
        if missing:
            raise ValueError(f"{path.name} thiếu cột {sorted(missing)}")
        df = df[RAW_COLUMNS].copy()
        df["operation"] = df["operation"].str.strip().str.upper()
        df["process_name"] = df["process_name"].str.strip()

        # Giữ độ chính xác của timestamp_raw
        valid = df["operation"].isin(VALID_OPS) & df["file_path"].str.strip().ne("")
        for col in INT_COLUMNS:
            valid &= df[col].str.fullmatch(r"[0-9]+", na=False)
        for col in ("timestamp_sec", "entropy"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
            valid &= np.isfinite(df[col])
        valid &= df["gid"].str.strip("0").ne("")
        excluded = df["process_name"].str.lower().isin(Config.EXCLUDED_PROCESSES)
        stats = {
            "raw_rows": len(df),
            "invalid": int((~valid).sum()),
            "excluded": int((valid & excluded).sum()),
        }
        clean = df.loc[valid & ~excluded].copy()
        clean[INT_COLUMNS] = clean[INT_COLUMNS].astype("int64")
        return clean, stats

    # Thống kê GID trước khi chọn
    def summarize_gids(self) -> pd.DataFrame:
        tables = []
        for path, sid, label in self._sessions():
            df, _ = self._read(path)
            op = df["operation"]
            renamed = op.eq("RENAME") & df["new_file_path"].str.strip().ne("")
            target = df["new_file_path"].where(renamed, df["file_path"]).map(_norm_path)
            ignored = op.isin(["CREATE", "READ"]) & target.map(_is_readonly_os_path)
            ignored |= op.eq("DELETE") & target.str.contains("\\$recycle.bin\\", regex=False)
            summary = df.assign(
                target=target.mask(ignored),
                write=op.eq("WRITE"),
                rename_delete=op.isin(["RENAME", "DELETE"]),
            ).groupby("gid", as_index=False).agg(
                processes=("process_name", lambda s: ", ".join(sorted(set(s) - {""}))),
                rows=("operation", "size"),
                write_ops=("write", "sum"),
                rename_delete_ops=("rename_delete", "sum"),
                non_os_files=("target", "nunique"),
            )
            summary.insert(0, "session_id", sid)
            summary.insert(1, "label", label)
            summary["est_ticks"] = summary["non_os_files"] // Config.N_BASE
            tables.append(summary)
        return pd.concat(tables, ignore_index=True).sort_values(
            ["label", "session_id", "est_ticks", "rows"], ascending=[False, True, False, False]
        )

    # Ghi Interim và thống kê số dòng
    def clean(self, target_gids: dict[str, list[int]] | None = None) -> pd.DataFrame:
        sessions = self._sessions()
        targets = self.target_gids if target_gids is None else target_gids
        raw, interim = self.raw_dir.resolve(), self.interim_dir.resolve()
        if raw.is_relative_to(interim) or interim.is_relative_to(raw):
            raise ValueError("Raw và Interim phải là hai thư mục riêng, không lồng nhau")
        self.interim_dir.mkdir(parents=True, exist_ok=True)
        report = []
        # Kiểm tra đủ phiên trước khi ghi đè
        with TemporaryDirectory(dir=self.interim_dir, prefix=".clean-") as staging:
            for path, sid, label in sessions:
                df, stats = self._read(path)
                before = len(df)
                if sid in targets:
                    gids = set(targets[sid])
                    missing = gids - set(df["gid"].unique())
                    if missing:
                        raise ValueError(f"{sid} thiếu GID đã chọn {sorted(missing)}")
                    df = df[df["gid"].isin(gids)]
                elif not df.empty:
                    if df["gid"].nunique() > 1:
                        raise ValueError(
                            f"{sid} có nhiều GID. Chọn GID trong mục '{self.split}' "
                            f"của {Config.TARGET_GIDS_PATH} rồi chạy lại."
                        )
                    warnings.warn(f"{sid} chưa khai báo, tự chọn GID duy nhất {df['gid'].iat[0]}.")
                if df.empty:
                    raise ValueError(f"{sid} không còn sự kiện sau khi lọc")
                out = Path(staging) / path.relative_to(self.raw_dir)
                out.parent.mkdir(parents=True, exist_ok=True)
                df.to_csv(out, index=False, encoding="utf-8")
                report.append({
                    "session_id": sid, "label": label, **stats,
                    "non_target": before - len(df), "clean_rows": len(df),
                })

            for path, _, _ in sessions:
                rel = path.relative_to(self.raw_dir)
                dest = self.interim_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                (Path(staging) / rel).replace(dest)
        return pd.DataFrame(report)
