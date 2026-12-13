from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Self

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import RandomizedSearchCV, cross_val_predict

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

    # Baseline hiện tại của TrainModels.ipynb
    # Chọn tham số theo ROC-AUC
    def tune(
        self,
        X: Features,
        y: Labels,
        groups: Labels,
        cv: Any,
        n_iter: int = 20,
        param_distributions: dict[str, list[Any]] | None = None,
    ) -> tuple[dict[str, Any], float, pd.DataFrame]:
        params = param_distributions or self.default_param_grid()
        search = RandomizedSearchCV(
            estimator=self.estimator,
            param_distributions=params,
            n_iter=n_iter,
            scoring="roc_auc",
            cv=cv,
            random_state=Config.RANDOM_STATE,
            n_jobs=1,
            verbose=1,
        )
        search.fit(X, y, groups=groups)
        self.estimator = search.best_estimator_
        return search.best_params_, float(search.best_score_), pd.DataFrame(search.cv_results_)

    # Chọn ngưỡng trên điểm OOF
    def find_best_threshold(
        self,
        X: Features,
        y: Labels,
        groups: Labels,
        cv: Any,
        max_target_fpr: float | None = 0.005,
    ) -> tuple[float, float, np.ndarray]:
        y_arr = np.asarray(y)
        oof_probs = cross_val_predict(
            self.estimator,
            X,
            y_arr,
            groups=groups,
            cv=cv,
            method="predict_proba",
            n_jobs=1,
        )[:, 1]

        thresholds = np.round(np.arange(0.10, 0.91, 0.01), 2)
        best_rank: tuple[int, float, float, float, float] | None = None
        best_t = 0.5
        best_f1 = 0.0

        for t in thresholds:
            y_pred = (oof_probs >= t).astype(int)
            tn, fp, _, _ = confusion_matrix(y_arr, y_pred, labels=[0, 1]).ravel()
            fpr = float(fp / (fp + tn)) if (fp + tn) > 0 else 0.0
            f1 = float(f1_score(y_arr, y_pred, zero_division=0))
            rec = float(recall_score(y_arr, y_pred, zero_division=0))

            meets_fpr = 1 if (max_target_fpr is None or fpr <= max_target_fpr) else 0
            rank = (meets_fpr, round(f1, 6), round(rec, 6), round(-fpr, 6), -abs(float(t) - 0.5))
            if best_rank is None or rank > best_rank:
                best_rank = rank
                best_t = float(t)
                best_f1 = f1

        self.threshold = best_t
        return self.threshold, best_f1, oof_probs

    def evaluate(self, X: Features, y: Labels) -> dict[str, float]:
        return self.evaluate_probs(y, self.predict_proba(X), self.threshold)

    # Chỉ số theo tick cho OOF và Test
    @staticmethod
    def evaluate_probs(
        y_true: Labels,
        y_prob: np.ndarray,
        threshold: float,
    ) -> dict[str, float]:
        y_arr = np.asarray(y_true)
        y_pred = (np.asarray(y_prob, dtype=float) >= threshold).astype(int)
        tn, fp, _, _ = confusion_matrix(y_arr, y_pred, labels=[0, 1]).ravel()
        fpr = float(fp / (fp + tn)) if (fp + tn) > 0 else 0.0

        has_both_classes = len(np.unique(y_arr)) > 1
        return {
            "accuracy": float(accuracy_score(y_arr, y_pred)),
            "precision": float(precision_score(y_arr, y_pred, zero_division=0)),
            "recall": float(recall_score(y_arr, y_pred, zero_division=0)),
            "f1": float(f1_score(y_arr, y_pred, zero_division=0)),
            "fpr": fpr,
            "roc_auc": float(roc_auc_score(y_arr, y_prob)) if has_both_classes else 0.0,
            "pr_auc": float(average_precision_score(y_arr, y_prob)) if has_both_classes else 0.0,
            "threshold": float(threshold),
        }
