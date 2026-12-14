from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, confusion_matrix, roc_auc_score

from ..Core.Config import Config
from ..Models import BaseRansomwareModel, DetectionRule


@dataclass
class Evaluation:
    ticks: pd.DataFrame
    sessions: pd.DataFrame
    tick_metrics: dict[str, int | float]
    session_metrics: pd.DataFrame
    eds: float
    damage_metrics: pd.DataFrame


def _ratio(numerator: float, denominator: int) -> float:
    return float(numerator / denominator) if denominator else np.nan


# Phân loại từng tick trước xác nhận
def tick_metrics(ticks: pd.DataFrame) -> dict[str, int | float]:
    truth, scores = ticks["label"], ticks["score"]
    tn, fp, fn, tp = confusion_matrix(truth, ticks["alert"], labels=[0, 1]).ravel().tolist()
    both = truth.nunique() == 2
    return {
        "tp": tp, "fp": fp, "tn": tn, "fn": fn,
        "accuracy": _ratio(tp + tn, len(ticks)),
        "precision": _ratio(tp, tp + fp),
        "recall": _ratio(tp, tp + fn),
        "f1": _ratio(2 * tp, 2 * tp + fp + fn),
        "fpr": _ratio(fp, fp + tn),
        "roc_auc": float(roc_auc_score(truth, scores)) if both else np.nan,
        "average_precision": float(average_precision_score(truth, scores)) if both else np.nan,
    }


# Mỗi phiên một dòng, lấy tick sớm nhất trong các GID
def summarize_sessions(ticks: pd.DataFrame) -> pd.DataFrame:
    index = ticks["tick_index"].astype("Int64")
    return (
        ticks.assign(
            alert_tick=index.where(ticks["alert"]),
            confirmed_tick=index.where(ticks["confirmed"]),
            correct=ticks["alert"] == ticks["label"],
        )
        .groupby("sample_id", as_index=False, sort=False)
        .agg(
            label=("label", "first"),
            gids=("gid", "nunique"),
            ticks=("tick_index", "size"),
            alerts=("alert", "sum"),
            confirmations=("confirmed", "sum"),
            notifications=("notify", "sum"),
            first_alert_tick=("alert_tick", "min"),
            first_confirmed_tick=("confirmed_tick", "min"),
            accuracy=("correct", "mean"),
            mean_score=("score", "mean"),
        )
    )


def session_metrics(
    sessions: pd.DataFrame, edr_ticks: tuple[int, ...] = Config.EDR_TICKS
) -> pd.DataFrame:
    positive = sessions["label"].eq(1)
    rows = {}
    for stage in ("alert", "confirmed"):
        first = sessions[f"first_{stage}_tick"]
        hits = first[positive].dropna()
        total = int(positive.sum())
        rows[stage] = {
            "detected": len(hits),
            "missed": total - len(hits),
            "false_positives": int(first[~positive].notna().sum()),
            "session_recall": _ratio(len(hits), total),
            **{f"edr_at_{k}": _ratio((hits <= k).sum(), total) for k in edr_ticks},
        }
    return pd.DataFrame.from_dict(rows, orient="index")


# Phiên chưa xác nhận nhận 0 điểm
def early_detection_score(
    sessions: pd.DataFrame, alpha: float = Config.EDS_ALPHA, required: int = Config.CONFIRM_REQUIRED
) -> float:
    if not 0 < alpha < 1:
        raise ValueError("Hệ số alpha phải nằm trong (0, 1)")
    first = sessions.loc[sessions["label"] == 1, "first_confirmed_tick"]
    scores = np.power(alpha, first.dropna().to_numpy(dtype=float) - required)
    return _ratio(scores.sum(), len(first))


# Thời gian tính từ mốc hành vi của từng phiên, cùng đơn vị với timestamp_sec
def damage_metrics(
    ticks: pd.DataFrame, start_times: Mapping[str, float] | None = None
) -> pd.DataFrame:
    positive = ticks[ticks["label"] == 1]
    gid_counts = positive.groupby("sample_id")["gid"].nunique()
    rows = {}
    for stage in ("alert", "confirmed"):
        # Giữ lần phát hiện đầu theo tick trước khi so thời gian giữa các GID
        hits = (
            positive[positive[stage]]
            .sort_values("tick_index")
            .drop_duplicates(["sample_id", "gid"])
        )
        delays = pd.Series(dtype=float)
        files = pd.Series(dtype=float)
        if not hits.empty and start_times and "timestamp_sec" in hits:
            times = hits.groupby("sample_id")["timestamp_sec"].min()
            starts = pd.Series(start_times, dtype=float).reindex(times.index)
            delays = times - starts
            delays = delays[delays.ge(0) & np.isfinite(delays)]

        # Bộ đếm tới tick chỉ ước lượng theo GID, không cộng chéo GID
        if not hits.empty and "modified_file_count" in hits:
            single = hits[hits["sample_id"].isin(gid_counts[gid_counts == 1].index)]
            files = single["modified_file_count"].dropna()
        rows[stage] = {
            "timed_sessions": len(delays),
            "mean_delay_sec": delays.mean(),
            "file_sessions": len(files),
            "mean_modified_files_at_tick": files.mean(),
        }
    return pd.DataFrame.from_dict(rows, orient="index")


def evaluate_probs(
    data: pd.DataFrame,
    probabilities: np.ndarray | pd.Series,
    threshold: float,
    *,
    alpha: float = Config.EDS_ALPHA,
    start_times: Mapping[str, float] | None = None,
) -> Evaluation:
    if data.empty or "label" not in data or not data["label"].isin([0, 1]).all():
        raise ValueError("Cần dữ liệu có nhãn 0 hoặc 1")
    rule = DetectionRule(threshold)
    ticks = rule.apply(data, probabilities)
    if ticks.groupby("sample_id")["label"].nunique().gt(1).any():
        raise ValueError("Mỗi phiên chỉ được có một nhãn")
    sessions = summarize_sessions(ticks)
    return Evaluation(
        ticks=ticks,
        sessions=sessions,
        tick_metrics={"threshold": rule.threshold, **tick_metrics(ticks)},
        session_metrics=session_metrics(sessions),
        eds=early_detection_score(sessions, alpha, rule.required),
        damage_metrics=damage_metrics(ticks, start_times),
    )


# Đánh giá mô hình đã chốt ngưỡng
def evaluate(
    model: BaseRansomwareModel,
    data: pd.DataFrame,
    *,
    alpha: float = Config.EDS_ALPHA,
    start_times: Mapping[str, float] | None = None,
) -> Evaluation:
    probabilities = model.predict_proba(data[model.feature_names])
    return evaluate_probs(data, probabilities, model.threshold, alpha=alpha, start_times=start_times)
