import numpy as np
import pandas as pd

from ..Core import Config


def candidate_flags(
    results: pd.DataFrame, max_fpr: float = Config.MAX_TARGET_FPR
) -> pd.DataFrame:
    if not 0 <= max_fpr <= 1:
        raise ValueError("Giới hạn FPR phải nằm trong [0, 1]")

    # Mọi lần chia đều phải đạt FPR và xác nhận đủ các phiên ransomware.
    if "n_repeats" in results:
        fprs = results.filter(regex="^fpr_seed_")
        if fprs.empty or not results["n_repeats"].eq(fprs.shape[1]).all():
            raise ValueError("Thiếu FPR của một hoặc nhiều lần lặp")
        meets_fpr = (fprs.ge(0) & fprs.le(max_fpr)).fillna(False).all(axis=1)
        coverage = results["min_session_recall"]
    else:
        meets_fpr = results["fpr"].between(0, max_fpr).fillna(False)
        coverage = results["session_recall"]

    complete = coverage.eq(1).fillna(False)
    return pd.DataFrame({
        "meets_fpr": meets_fpr,
        "full_coverage": complete,
        "eligible": meets_fpr & complete,
    })


def select_best(
    results: pd.DataFrame, max_fpr: float = Config.MAX_TARGET_FPR
) -> pd.Series:
    flags = candidate_flags(results, max_fpr)
    valid = results.loc[flags["eligible"]]
    if valid.empty:
        raise ValueError(
            f"Không có cặp nào đạt FPR ≤ {max_fpr:.2%} và xác nhận đủ các phiên "
            "ransomware ở mọi lần chia. Kiểm tra bảng tìm kiếm trước khi huấn luyện."
        )

    # Chỉ xét tiêu chí tiếp theo khi bằng điểm.
    order = {
        "fn": True,
        "worst_session_tick_recall": False,
        "macro_tick_recall": False,
        "eds": False,
        "edr_at_5": False,
        "fp": True,
        "param_id": True,
        "threshold": True,
    }
    if not np.isfinite(valid[list(order)].to_numpy(dtype=float)).all():
        raise ValueError("Thiếu chỉ số để xếp hạng các cặp hợp lệ")
    return valid.sort_values(list(order), ascending=list(order.values())).iloc[0]
