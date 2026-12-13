from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Self

import joblib
import numpy as np
import pandas as pd

from ..Core.Config import Config

Features = pd.DataFrame | np.ndarray
Labels = pd.Series | np.ndarray


# Giao diện chung cho mô hình phân loại
class BaseRansomwareModel(ABC):
    def __init__(
        self,
        estimator: Any,
        threshold: float = 0.5,
        feature_names: list[str] | None = None,
    ) -> None:
        self.estimator = estimator
        self.threshold = float(threshold)
        if not 0 <= self.threshold <= 1:
            raise ValueError("Ngưỡng dự đoán phải nằm trong [0, 1]")
        self.feature_names = list(Config.FEATURE_NAMES if feature_names is None else feature_names)

    # Không gian tham số của từng mô hình
    @abstractmethod
    def default_param_grid(self) -> dict[str, list[Any]]:
        pass

    def fit(self, X: Features, y: Labels) -> Self:
        self.estimator.fit(X, y)
        return self

    # Xác suất lớp ransomware
    def predict_proba(self, X: Features) -> np.ndarray:
        probs = self.estimator.predict_proba(X)
        positive = np.flatnonzero(self.estimator.classes_ == 1)
        if not positive.size:
            return np.zeros(len(probs), dtype=float)
        return probs[:, positive[0]]

    def predict(self, X: Features) -> np.ndarray:
        return (self.predict_proba(X) >= self.threshold).astype(int)

    # Lưu cả ngưỡng và thứ tự đặc trưng
    def save(self, filepath: str | Path) -> None:
        path = Path(filepath)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "estimator": self.estimator,
            "threshold": self.threshold,
            "feature_names": self.feature_names,
        }
        joblib.dump(payload, path, compress=3)

    @classmethod
    def load(cls, filepath: str | Path) -> Self:
        payload = joblib.load(filepath)
        instance = cls.__new__(cls)
        BaseRansomwareModel.__init__(
            instance,
            estimator=payload["estimator"],
            threshold=payload["threshold"],
            feature_names=payload.get("feature_names"),
        )
        return instance
