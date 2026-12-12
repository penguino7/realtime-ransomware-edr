from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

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

try:
    from ..Core.Config import Config
except (ImportError, ValueError):
    from Src.Core.Config import Config


# Lớp cơ sở chung cho các mô hình phát hiện Ransomware
class BaseRansomwareModel(ABC):
    def __init__(
        self,
        estimator: Any,
        threshold: float = 0.5,
        feature_names: list[str] | None = None,
    ) -> None:
        self.estimator = estimator
        self.threshold = float(threshold)
        self.feature_names = list(feature_names) if feature_names is not None else list(Config.FEATURE_NAMES)

    # Không gian siêu tham số mặc định của từng mô hình
    @abstractmethod
    def default_param_grid(self) -> dict[str, list[Any]]:
        pass

    # Huấn luyện mô hình trên tập dữ liệu đầu vào
    def fit(self, X: pd.DataFrame | np.ndarray, y: pd.Series | np.ndarray) -> "BaseRansomwareModel":
        self.estimator.fit(X, y)
        return self

    # Trả về xác suất dự đoán thuộc lớp Ransomware (nhãn 1)
    def predict_proba(self, X: pd.DataFrame | np.ndarray) -> np.ndarray:
        return self.estimator.predict_proba(X)[:, 1]

    # Dự đoán nhãn 0/1 dựa trên ngưỡng self.threshold
    def predict(self, X: pd.DataFrame | np.ndarray) -> np.ndarray:
        return (self.predict_proba(X) >= self.threshold).astype(int)

    # Tìm bộ siêu tham số tối ưu bằng RandomizedSearchCV chấm điểm ROC-AUC
    def tune(
        self,
        X: pd.DataFrame | np.ndarray,
        y: pd.Series | np.ndarray,
        groups: pd.Series | np.ndarray,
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

    # Trượt ngưỡng trên xác suất Out-of-Fold (ưu tiên FPR mục tiêu, tối ưu F1)
    def find_best_threshold(
        self,
        X: pd.DataFrame | np.ndarray,
        y: pd.Series | np.ndarray,
        groups: pd.Series | np.ndarray,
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

    # Đánh giá các chỉ số phân loại trên tập dữ liệu đầu vào
    def evaluate(self, X: pd.DataFrame | np.ndarray, y: pd.Series | np.ndarray) -> dict[str, float]:
        y_arr = np.asarray(y)
        y_prob = self.predict_proba(X)
        return self.evaluate_probs(y_arr, y_prob, self.threshold)

    # Tính đầy đủ chỉ số từ xác suất dự đoán (dùng chung cho cả OOF và Test)
    @staticmethod
    def evaluate_probs(
        y_true: pd.Series | np.ndarray,
        y_prob: np.ndarray,
        threshold: float,
    ) -> dict[str, float]:
        y_arr = np.asarray(y_true)
        y_pred = (np.asarray(y_prob, dtype=float) >= threshold).astype(int)
        tn, fp, _, _ = confusion_matrix(y_arr, y_pred, labels=[0, 1]).ravel()
        fpr = float(fp / (fp + tn)) if (fp + tn) > 0 else 0.0

        return {
            "accuracy": float(accuracy_score(y_arr, y_pred)),
            "precision": float(precision_score(y_arr, y_pred, zero_division=0)),
            "recall": float(recall_score(y_arr, y_pred, zero_division=0)),
            "f1": float(f1_score(y_arr, y_pred, zero_division=0)),
            "fpr": fpr,
            "roc_auc": float(roc_auc_score(y_arr, y_prob)) if len(np.unique(y_arr)) > 1 else 0.0,
            "pr_auc": float(average_precision_score(y_arr, y_prob)) if len(np.unique(y_arr)) > 1 else 0.0,
            "threshold": float(threshold),
        }

    # Lưu mô hình, ngưỡng tối ưu và danh sách đặc trưng ra tệp
    def save(self, filepath: Path) -> None:
        filepath.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(
            {
                "estimator": self.estimator,
                "threshold": self.threshold,
                "feature_names": self.feature_names,
            },
            filepath,
            compress=3,
        )

    # Nạp mô hình và ngưỡng đã lưu từ tệp
    @classmethod
    def load(cls, filepath: Path) -> "BaseRansomwareModel":
        payload = joblib.load(filepath)
        instance = cls.__new__(cls)
        instance.estimator = payload["estimator"]
        instance.threshold = float(payload["threshold"])
        instance.feature_names = list(payload.get("feature_names", Config.FEATURE_NAMES))
        return instance
