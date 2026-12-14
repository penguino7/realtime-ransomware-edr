import numpy as np
import pandas as pd

from ..Core import Config


def candidate_flags(
    results: pd.DataFrame,
    max_fpr: float = Config.MAX_TARGET_FPR,
    max_false_confirmations: int = Config.MAX_FALSE_CONFIRMATIONS,
) -> pd.DataFrame:
    if not 0 <= max_fpr <= 1:
        raise ValueError("Giới hạn FPR phải nằm trong [0, 1]")
    if type(max_false_confirmations) is not int or max_false_confirmations < 0:
        raise ValueError("Giới hạn số phiên xác nhận nhầm phải là số nguyên không âm")
    missing = {"fpr", "false_confirmations"} - set(results.columns)
    if missing:
        raise ValueError(f"Thiếu cột để lọc ứng viên: {sorted(missing)}")

    # FPR theo tick, xác nhận nhầm theo phiên benign.
    fpr = pd.to_numeric(results["fpr"], errors="coerce")
    counts = pd.to_numeric(results["false_confirmations"], errors="coerce")
    meets_fpr = fpr.between(0, max_fpr).fillna(False)
    meets_fc = (counts.between(0, max_false_confirmations) & counts.eq(counts.round())).fillna(False)
    return pd.DataFrame({
        "meets_fpr": meets_fpr,
        "meets_false_confirmations": meets_fc,
        "eligible": meets_fpr & meets_fc,
    })


def filter_candidates(
    results: pd.DataFrame,
    max_fpr: float = Config.MAX_TARGET_FPR,
    max_false_confirmations: int = Config.MAX_FALSE_CONFIRMATIONS,
) -> pd.DataFrame:
    flags = candidate_flags(results, max_fpr, max_false_confirmations)
    if not flags["eligible"].any():
        raise ValueError(
            f"Không có cặp đạt cả FPR ≤ {max_fpr:.2%} và số phiên xác nhận nhầm "
            f"≤ {max_false_confirmations}. Có {flags['meets_fpr'].sum()}/{len(results)} "
            "cặp đạt giới hạn FPR. Dừng chọn Model A/B."
        )
    return results.loc[flags["eligible"]]


# Chỉ xét cột kế tiếp khi các cột trước bằng nhau
def _select(
    results: pd.DataFrame, max_fpr: float, max_false_confirmations: int, criteria: dict[str, bool]
) -> pd.Series:
    valid = filter_candidates(results, max_fpr, max_false_confirmations)
    valid = valid[np.isfinite(valid[list(criteria)]).all(axis=1)]
    if valid.empty:
        raise ValueError("Thiếu chỉ số để xếp hạng các cặp đạt cả hai điều kiện")
    return valid.sort_values(
        [*criteria, "param_id", "threshold"],
        ascending=[*criteria.values(), True, True],
    ).iloc[0]


# True ưu tiên nhỏ nhất, False ưu tiên lớn nhất
def select_model_a(
    results: pd.DataFrame,
    max_fpr: float = Config.MAX_TARGET_FPR,
    max_false_confirmations: int = Config.MAX_FALSE_CONFIRMATIONS,
) -> pd.Series:
    return _select(results, max_fpr, max_false_confirmations, {
        "session_recall": False,
        "false_confirmations": True,
        "false_alerts": True,
        "edr_at_5": False,
        "recall": False,
        "fpr": True,
    })


def select_model_b(
    results: pd.DataFrame,
    max_fpr: float = Config.MAX_TARGET_FPR,
    max_false_confirmations: int = Config.MAX_FALSE_CONFIRMATIONS,
) -> pd.Series:
    return _select(results, max_fpr, max_false_confirmations, {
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
