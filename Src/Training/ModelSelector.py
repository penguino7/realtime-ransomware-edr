import numpy as np
import pandas as pd

from ..Core import Config


def filter_candidates(
    results: pd.DataFrame, max_fpr: float = Config.MAX_TARGET_FPR
) -> pd.DataFrame:
    if not 0 <= max_fpr <= 1:
        raise ValueError("Giới hạn FPR phải nằm trong [0, 1]")
    fpr = results["fpr"]
    valid = results[fpr.between(0, max_fpr)]
    if valid.empty:
        tested = fpr[fpr.between(0, 1)]
        if tested.empty:
            raise ValueError("Không có cặp nào có FPR hợp lệ")
        raise ValueError(
            f"Không có cặp đạt FPR ≤ {max_fpr:.2%}. FPR thấp nhất đã thử là {tested.min():.4%}."
        )
    return valid


# Chỉ xét cột kế tiếp khi các cột trước bằng nhau
def _select(
    results: pd.DataFrame, max_fpr: float, criteria: dict[str, bool]
) -> pd.Series:
    valid = filter_candidates(results, max_fpr)
    valid = valid[np.isfinite(valid[list(criteria)]).all(axis=1)]
    if valid.empty:
        raise ValueError("Thiếu chỉ số để xếp hạng các cặp đạt giới hạn FPR")
    return valid.sort_values(
        [*criteria, "param_id", "threshold"],
        ascending=[*criteria.values(), True, True],
    ).iloc[0]


# True ưu tiên nhỏ nhất, False ưu tiên lớn nhất
def select_model_a(results: pd.DataFrame, max_fpr: float = Config.MAX_TARGET_FPR) -> pd.Series:
    return _select(results, max_fpr, {
        "session_recall": False,
        "false_confirmations": True,
        "false_alerts": True,
        "edr_at_5": False,
        "recall": False,
        "fpr": True,
    })


def select_model_b(results: pd.DataFrame, max_fpr: float = Config.MAX_TARGET_FPR) -> pd.Series:
    return _select(results, max_fpr, {
        "eds": False,
        "session_recall": False,
        "false_confirmations": True,
        "false_alerts": True,
        "recall": False,
        "fpr": True,
    })


# Baseline chỉ đối chiếu OOF theo cách chọn cũ
def select_baseline(results: pd.DataFrame, max_fpr: float = Config.MAX_TARGET_FPR) -> pd.Series:
    columns = ["mean_cv_auc", "f1", "recall", "fpr"]
    valid = results[np.isfinite(results[columns]).all(axis=1)]
    if valid.empty:
        raise ValueError("Thiếu chỉ số để chọn Baseline")
    best_id = valid.groupby("param_id")["mean_cv_auc"].first().idxmax()
    group = valid[valid["param_id"] == best_id].reset_index(drop=True)
    ranked = group.assign(
        meets_fpr=group["fpr"] <= max_fpr,
        f1=group["f1"].round(6),
        recall=group["recall"].round(6),
        fpr=group["fpr"].round(6),
        distance=(group["threshold"] - 0.5).abs(),
    ).sort_values(
        ["meets_fpr", "f1", "recall", "fpr", "distance", "threshold"],
        ascending=[False, False, False, True, True, True],
    )
    return group.loc[ranked.index[0]]
