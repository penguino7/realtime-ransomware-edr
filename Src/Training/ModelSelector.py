import warnings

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
    if max_false_confirmations < 0:
        raise ValueError("Giới hạn xác nhận nhầm không được âm")

    # Mọi lần chia đều phải đạt FPR, xác nhận đủ ransomware và đạt giới hạn xác nhận nhầm.
    if "n_repeats" in results:
        fprs = results.filter(regex="^fpr_seed_")
        if fprs.empty or not results["n_repeats"].eq(fprs.shape[1]).all():
            raise ValueError("Thiếu FPR của một hoặc nhiều lần lặp")
        meets_fpr = (fprs.ge(0) & fprs.le(max_fpr)).fillna(False).all(axis=1)
        coverage = results["min_session_recall"]
        worst_fc = results["max_false_confirmations"]
    else:
        meets_fpr = results["fpr"].between(0, max_fpr).fillna(False)
        coverage = results["session_recall"]
        worst_fc = results["false_confirmations"]

    complete = coverage.eq(1).fillna(False)
    clean_confirm = (worst_fc.ge(0) & worst_fc.le(max_false_confirmations)).fillna(False)
    return pd.DataFrame({
        "meets_fpr": meets_fpr,
        "full_coverage": complete,
        "clean_confirm": clean_confirm,
        "eligible": meets_fpr & complete & clean_confirm,
    })


def select_best(
    results: pd.DataFrame,
    max_fpr: float = Config.MAX_TARGET_FPR,
    max_false_confirmations: int = Config.MAX_FALSE_CONFIRMATIONS,
) -> pd.Series:
    flags = candidate_flags(results, max_fpr, max_false_confirmations)
    valid = results.loc[flags["eligible"]]
    fc_col = "max_false_confirmations" if "n_repeats" in results else "false_confirmations"

    # Nấc dự phòng chỉ bật khi không có cặp nào đạt sạch xác nhận nhầm ở mọi lần lặp.
    if valid.empty:
        base_valid = results.loc[flags["meets_fpr"] & flags["full_coverage"]]
        if base_valid.empty:
            raise ValueError(
                f"Không có cặp nào đạt FPR ≤ {max_fpr:.2%} và xác nhận đủ các phiên "
                "ransomware ở mọi lần chia. Kiểm tra bảng tìm kiếm trước khi huấn luyện."
            )
        min_fc = float(base_valid[fc_col].min())
        warnings.warn(
            f"Không có cặp nào đạt {fc_col} ≤ {max_false_confirmations} ở mọi lần chia; "
            f"dùng mức thấp nhất khả dụng ({min_fc:g}).",
            RuntimeWarning,
            stacklevel=2,
        )
        valid = base_valid.loc[base_valid[fc_col].eq(min_fc)]
        min_avg_fc = float(valid["false_confirmations"].min())
        valid = valid.loc[valid["false_confirmations"].eq(min_avg_fc)]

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
