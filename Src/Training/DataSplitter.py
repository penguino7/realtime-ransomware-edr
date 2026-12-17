import re
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.model_selection import StratifiedGroupKFold

from ..Core.Config import Config

Fold = tuple[np.ndarray, np.ndarray]


def extract_ransomware_family(sample_id: str) -> str:
    name = re.sub(r"^(ransomware|ransom|malware)_", "", Path(str(sample_id)).name.lower())
    return re.sub(r"(_test|_\d+)+$", "", name) or "unknown"


# Chia fold trên tập Train: ransomware gom theo họ (family), benign gom theo phiên (sample_id)
class SessionGroupSplitter:
    def __init__(
        self,
        group_col: str = "sample_id",
        target_col: str = "label",
        n_splits: int = Config.N_SPLITS,
        random_state: int = Config.RANDOM_STATE,
        group_by_family: bool = True,
    ) -> None:
        self.group_col = group_col
        self.target_col = target_col
        self.n_splits = n_splits
        self.random_state = random_state
        self.group_by_family = group_by_family

    def get_cv(self, n_splits: int | None = None) -> StratifiedGroupKFold:
        return StratifiedGroupKFold(
            n_splits=self.n_splits if n_splits is None else n_splits,
            shuffle=True,
            random_state=self.random_state,
        )

    def resolve_groups(self, df: pd.DataFrame) -> pd.Series:
        missing = {self.group_col, self.target_col} - set(df.columns)
        if missing:
            raise ValueError(f"Thiếu cột để chia fold: {sorted(missing)}")
        raw_groups = df[self.group_col]
        labels = df[self.target_col]
        if raw_groups.isna().any() or raw_groups.astype(str).str.strip().eq("").any():
            raise ValueError(f"Cột {self.group_col} có mã phiên trống")
        if not labels.isin([0, 1]).all():
            raise ValueError(f"Cột {self.target_col} chỉ nhận nhãn 0 hoặc 1")

        groups = raw_groups.astype(str)
        if self.group_by_family and self.group_col == "sample_id":
            ransom_mask = labels.eq(1)
            if ransom_mask.any():
                families = groups.loc[ransom_mask].map(extract_ransomware_family)
                groups = groups.copy()
                groups.loc[ransom_mask] = families
        return groups

    # Tạo một lần, dùng chung cho tìm tham số và OOF
    def create_folds(self, df: pd.DataFrame) -> list[Fold]:
        groups = self.resolve_groups(df)
        labels = df[self.target_col]
        group_frame = pd.DataFrame({"_group": groups, "_label": labels}).drop_duplicates()
        if group_frame["_group"].duplicated().any():
            raise ValueError("Mỗi nhóm chỉ được có một nhãn")
        counts = group_frame["_label"].value_counts().reindex([0, 1], fill_value=0)
        if counts.min() < self.n_splits:
            raise ValueError(f"Cần ít nhất {self.n_splits} nhóm mỗi lớp để chia đủ fold")

        folds = list(self.get_cv().split(df, labels, groups=groups))
        self.validate_folds(df, folds)
        return folds

    # Giữ nguyên nhóm và chỉ đổi seed chia fold.
    def create_repeated_folds(
        self, df: pd.DataFrame, n_repeats: int = Config.N_REPEATS
    ) -> dict[int, list[Fold]]:
        if type(n_repeats) is not int or n_repeats < 1:
            raise ValueError("Số lần lặp phải là số nguyên dương")
        repeats = {}
        for seed in range(self.random_state, self.random_state + n_repeats):
            splitter = SessionGroupSplitter(
                self.group_col,
                self.target_col,
                self.n_splits,
                seed,
                group_by_family=self.group_by_family,
            )
            repeats[seed] = splitter.create_folds(df)
        return repeats

    # Chỉ số theo vị trí dòng, dùng với iloc
    def validate_folds(self, df: pd.DataFrame, folds: list[Fold]) -> None:
        if len(folds) != self.n_splits:
            raise ValueError(f"Cần đủ {self.n_splits} fold")
        groups = self.resolve_groups(df).to_numpy()
        labels = df[self.target_col].to_numpy()
        positions = np.arange(len(df))
        visits = np.zeros(len(df), dtype=int)
        for number, (train_idx, val_idx) in enumerate(folds, 1):
            indices = np.concatenate((train_idx, val_idx))
            if indices.dtype.kind not in "iu" or not np.array_equal(np.sort(indices), positions):
                raise ValueError(f"Fold {number} có chỉ số dòng thiếu, trùng hoặc không hợp lệ")
            if set(groups[train_idx]).intersection(groups[val_idx]):
                raise ValueError(f"Fold {number} có nhóm trùng giữa train và validation")
            if set(labels[train_idx]) != {0, 1} or set(labels[val_idx]) != {0, 1}:
                raise ValueError(f"Fold {number} cần đủ hai lớp ở cả train và validation")
            visits[val_idx] += 1
        if not np.all(visits == 1):
            raise ValueError("Mỗi tick phải xuất hiện đúng một lần trong validation")
