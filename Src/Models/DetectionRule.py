from collections import deque
from numbers import Integral
from typing import NamedTuple

import numpy as np
import pandas as pd

from ..Core.Config import Config


class Detection(NamedTuple):
    alert: bool
    confirmed: bool
    notify: bool


class DetectionRule:
    def __init__(
        self,
        threshold: float,
        window: int = Config.CONFIRM_WINDOW,
        required: int = Config.CONFIRM_REQUIRED,
    ) -> None:
        if not 0 <= threshold <= 1:
            raise ValueError("Ngưỡng phải nằm trong [0, 1]")
        if not (isinstance(window, int) and isinstance(required, int) and 1 <= required <= window):
            raise ValueError("Cần 1 <= required <= window với hai số nguyên")
        self.threshold = float(threshold)
        self.window = window
        self.required = required
        self._history: dict[tuple[str, int], deque[tuple[int, bool]]] = {}
        self._notified: set[tuple[str, int]] = set()

    def reset(self) -> None:
        self._history.clear()
        self._notified.clear()

    def remove_group(self, sample_id: str, gid: int) -> None:
        key = (sample_id, gid)
        self._history.pop(key, None)
        self._notified.discard(key)

    # Xử lý một tick theo thứ tự trong GID
    def update(
        self, sample_id: str, gid: int, tick_index: int, probability: float
    ) -> Detection:
        if pd.isna(sample_id) or not str(sample_id).strip() or pd.isna(gid):
            raise ValueError("Thiếu sample_id hoặc gid")
        if not isinstance(tick_index, Integral) or tick_index < 1:
            raise ValueError("tick_index phải là số nguyên bắt đầu từ 1")
        if not 0 <= probability <= 1:
            raise ValueError("Xác suất phải nằm trong [0, 1]")

        key = (sample_id, gid)
        if key not in self._history:
            self._history[key] = deque()
        history = self._history[key]
        if history and tick_index <= history[-1][0]:
            raise ValueError(f"Tick trùng hoặc sai thứ tự tại {key}: {tick_index}")

        # Chỉ xét cảnh báo còn trong cửa sổ
        alert = bool(probability >= self.threshold)
        while history and tick_index - history[0][0] >= self.window:
            history.popleft()
        history.append((tick_index, alert))
        confirmed = alert and sum(hit for _, hit in history) >= self.required
        # Chỉ thông báo lần xác nhận đầu tiên của GID trong phiên.
        notify = confirmed and key not in self._notified
        if notify:
            self._notified.add(key)
        return Detection(alert, confirmed, notify)

    # Mỗi lượt đánh giá có lịch sử riêng
    def apply(self, data: pd.DataFrame, probabilities: np.ndarray | pd.Series) -> pd.DataFrame:
        keys = ["sample_id", "gid", "tick_index"]
        missing = set(keys) - set(data.columns)
        if missing:
            raise ValueError(f"Thiếu cột phát hiện: {sorted(missing)}")
        if isinstance(probabilities, pd.Series) and not probabilities.index.equals(data.index):
            raise ValueError("Chỉ mục xác suất không khớp dữ liệu")
        scores = np.asarray(probabilities, dtype=float)
        if scores.shape != (len(data),):
            raise ValueError("Mỗi dòng cần đúng một xác suất")

        ordered = data[keys].reset_index(drop=True).sort_values(keys)
        rule = DetectionRule(self.threshold, self.window, self.required)
        flags = np.empty((len(data), 3), dtype=bool)
        for i, sample_id, gid, tick in ordered.itertuples(name=None):
            flags[i] = rule.update(sample_id, gid, tick, scores[i])
        return data.assign(score=scores, alert=flags[:, 0], confirmed=flags[:, 1], notify=flags[:, 2])
