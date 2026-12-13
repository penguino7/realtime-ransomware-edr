from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import ParameterSampler, cross_val_predict

from ..Core import Config
from ..Models import BaseRansomwareModel
from . import Metrics
from .DataSplitter import Fold, SessionGroupSplitter


@dataclass
class SearchResult:
    results: pd.DataFrame
    params: dict[int, dict[str, Any]]
    oof_probs: dict[int, np.ndarray]


# Tránh sai số cộng dồn ở các ngưỡng như 0.73
def threshold_grid() -> list[float]:
    start = Decimal(str(Config.THRESHOLD_MIN))
    stop = Decimal(str(Config.THRESHOLD_MAX))
    step = Decimal(str(Config.THRESHOLD_STEP))
    if not 0 <= start <= stop <= 1 or step <= 0:
        raise ValueError("Cần dải ngưỡng trong [0, 1] và bước dương")
    return [float(start + i * step) for i in range(int((stop - start) // step) + 1)]


class ParameterSearch:
    def __init__(self, model: BaseRansomwareModel, n_iter: int = Config.N_ITER) -> None:
        if n_iter < 1:
            raise ValueError("Cần ít nhất một cấu hình để tìm kiếm")
        self.model = model
        self.n_iter = n_iter
        self.thresholds = threshold_grid()

    def sample_parameters(self) -> dict[int, dict[str, Any]]:
        sampler = ParameterSampler(
            self.model.default_param_grid(),
            n_iter=self.n_iter,
            random_state=Config.RANDOM_STATE,
        )
        return dict(enumerate(sampler, start=1))

    def generate_oof(
        self, X: pd.DataFrame, y: np.ndarray, folds: list[Fold], params: dict[str, Any]
    ) -> np.ndarray:
        estimator = clone(self.model.estimator).set_params(**params)
        return cross_val_predict(
            estimator, X, y, cv=folds, method="predict_proba", n_jobs=1,
        )[:, 1]

    # Chấm mọi ngưỡng trên cùng dãy điểm OOF
    def evaluate_thresholds(
        self, data: pd.DataFrame, probabilities: np.ndarray
    ) -> Iterator[dict[str, int | float]]:
        for threshold in self.thresholds:
            evaluation = Metrics.evaluate_probs(data, probabilities, threshold)
            alert = evaluation.session_metrics.loc["alert"]
            confirmed = evaluation.session_metrics.loc["confirmed"]
            yield {
                **evaluation.tick_metrics,
                "alert_session_recall": alert["session_recall"],
                "false_alerts": int(alert["false_positives"]),
                "detected": int(confirmed["detected"]),
                "missed": int(confirmed["missed"]),
                "session_recall": confirmed["session_recall"],
                "false_confirmations": int(confirmed["false_positives"]),
                "edr_at_5": confirmed["edr_at_5"],
                "eds": evaluation.eds,
            }

    def search(self, data: pd.DataFrame, folds: list[Fold]) -> SearchResult:
        SessionGroupSplitter(n_splits=len(folds)).validate_folds(data, folds)
        X = data[self.model.feature_names]
        y = data["label"].to_numpy()
        ticks = data[["sample_id", "gid", "tick_index", "label"]]
        params = self.sample_parameters()
        oof_probs = {}
        rows = []
        for param_id, config in params.items():
            scores = self.generate_oof(X, y, folds, config)
            oof_probs[param_id] = scores
            # Baseline lấy trung bình ROC-AUC của từng fold
            aucs = [roc_auc_score(y[val], scores[val]) for _, val in folds]
            summary = {
                "param_id": param_id,
                "mean_cv_auc": np.mean(aucs),
                "std_cv_auc": np.std(aucs),
            }
            for metrics in self.evaluate_thresholds(ticks, scores):
                rows.append({**summary, **metrics})

        settings = pd.DataFrame.from_dict(params, orient="index").add_prefix("param_")
        results = pd.DataFrame(rows).join(settings, on="param_id")
        return SearchResult(results, params, oof_probs)
