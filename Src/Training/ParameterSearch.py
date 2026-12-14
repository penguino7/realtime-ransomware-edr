from collections.abc import Callable, Iterator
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
    session_recalls: pd.DataFrame


@dataclass
class RepeatedSearchResult:
    results: pd.DataFrame
    params: dict[int, dict[str, Any]]
    repeat_results: pd.DataFrame
    oof_by_seed: dict[int, dict[int, np.ndarray]]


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
    ) -> Iterator[dict[str, Any]]:
        for threshold in self.thresholds:
            evaluation = Metrics.evaluate_probs(data, probabilities, threshold)
            alert = evaluation.session_metrics.loc["alert"]
            confirmed = evaluation.session_metrics.loc["confirmed"]
            sessions = evaluation.sessions
            positive = sessions.loc[sessions["label"] == 1]
            recalls = positive.set_index("sample_id")["accuracy"]
            yield {
                **evaluation.tick_metrics,
                "session_recalls": recalls.to_dict(),
                "macro_tick_recall": recalls.mean(),
                "worst_session_tick_recall": recalls.min(),
                "alert_session_recall": alert["session_recall"],
                "false_alerts": int(alert["false_positives"]),
                "false_notifications": int(sessions.loc[sessions["label"] == 0, "notifications"].sum()),
                "detected": int(confirmed["detected"]),
                "missed": int(confirmed["missed"]),
                "session_recall": confirmed["session_recall"],
                "false_confirmations": int(confirmed["false_positives"]),
                "edr_at_5": confirmed["edr_at_5"],
                "eds": evaluation.eds,
            }

    def search(self, data: pd.DataFrame, folds: list[Fold]) -> SearchResult:
        return self._search_once(data, folds, self.sample_parameters())

    def _search_once(
        self, data: pd.DataFrame, folds: list[Fold], params: dict[int, dict[str, Any]]
    ) -> SearchResult:
        SessionGroupSplitter(n_splits=len(folds)).validate_folds(data, folds)
        X = data[self.model.feature_names]
        y = data["label"].to_numpy()
        ticks = data[["sample_id", "gid", "tick_index", "label"]]
        oof_probs = {}
        rows = []
        for param_id, config in params.items():
            scores = self.generate_oof(X, y, folds, config)
            oof_probs[param_id] = scores
            # ROC-AUC chỉ dùng để báo cáo.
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
        recalls = pd.DataFrame(results.pop("session_recalls").tolist())
        recalls.index = pd.MultiIndex.from_frame(results[["param_id", "threshold"]])
        return SearchResult(results, params, oof_probs, recalls)

    def search_repeated(
        self,
        data: pd.DataFrame,
        repeats: dict[int, list[Fold]],
        *,
        on_repeat: Callable[[int], None] | None = None,
    ) -> RepeatedSearchResult:
        if not repeats or len({len(folds) for folds in repeats.values()}) != 1:
            raise ValueError("Các lần lặp phải có cùng số fold")
        params = self.sample_parameters()
        frames = []
        session_recalls = []
        oof_by_seed = {}
        for seed, folds in repeats.items():
            run = self._search_once(data, folds, params)
            frames.append(run.results.assign(seed=seed))
            session_recalls.append(run.session_recalls)
            oof_by_seed[seed] = run.oof_probs
            if on_repeat is not None:
                on_repeat(seed)

        details = pd.concat(frames, ignore_index=True)
        results = self._summarize_repeats(details, params)
        # Lấy trung bình từng phiên qua các seed rồi mới chọn phiên kém nhất.
        means = pd.concat(session_recalls).groupby(level=["param_id", "threshold"]).mean()
        results = results.drop(columns="worst_session_tick_recall").join(
            means.min(axis=1).rename("worst_session_tick_recall"), on=["param_id", "threshold"]
        )
        return RepeatedSearchResult(results, params, details, oof_by_seed)

    @staticmethod
    def _summarize_repeats(
        details: pd.DataFrame, params: dict[int, dict[str, Any]]
    ) -> pd.DataFrame:
        # Chấm từng lần trước khi lấy trung bình, giữ tên cột cho notebook.
        keys = ["param_id", "threshold"]
        settings = pd.DataFrame.from_dict(params, orient="index").add_prefix("param_")
        metrics = details.drop(columns=["seed", *settings.columns])
        grouped = metrics.groupby(keys, sort=False)
        summary = grouped.mean()
        summary["n_repeats"] = grouped.size()
        summary["min_session_recall"] = grouped["session_recall"].min()
        summary["max_false_confirmations"] = grouped["false_confirmations"].max()
        summary["max_fpr"] = grouped["fpr"].max()
        summary["std_recall"] = grouped["recall"].std(ddof=0)
        summary["std_eds"] = grouped["eds"].std(ddof=0)
        # Độ lệch chuẩn trên toàn bộ fold của mọi lần lặp.
        second = details["std_cv_auc"] ** 2 + details["mean_cv_auc"] ** 2
        second = second.groupby([details[k] for k in keys]).mean()
        summary["std_cv_auc"] = np.sqrt((second - summary["mean_cv_auc"] ** 2).clip(lower=0))
        fprs = details.pivot(index=keys, columns="seed", values="fpr").add_prefix("fpr_seed_")
        return summary.join(fprs).reset_index().join(settings, on="param_id")
