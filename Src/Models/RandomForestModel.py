from typing import Any

import pandas as pd
from sklearn.ensemble import RandomForestClassifier

try:
    from ..Core.Config import Config
    from .BaseModel import BaseRansomwareModel
except (ImportError, ValueError):
    from Src.Core.Config import Config
    from Src.Models.BaseModel import BaseRansomwareModel


# Mô hình Random Forest phát hiện Ransomware
class RandomForestRansomwareModel(BaseRansomwareModel):
    def __init__(
        self,
        threshold: float = 0.5,
        feature_names: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        params = {"random_state": Config.RANDOM_STATE, "n_jobs": -1, **kwargs}
        super().__init__(
            estimator=RandomForestClassifier(**params),
            threshold=threshold,
            feature_names=feature_names,
        )

    # Không gian siêu tham số mặc định cho quá trình tuning Random Forest
    def default_param_grid(self) -> dict[str, list[Any]]:
        return {
            "n_estimators": [100, 150, 200, 250, 300],
            "max_depth": [6, 10, 14, 20, None],
            "min_samples_split": [2, 5, 10],
            "min_samples_leaf": [1, 2, 3, 5, 8],
            "max_features": ["sqrt", "log2", 0.3, 0.5],
            "class_weight": ["balanced", None],
        }

    # Trả về bảng xếp hạng độ quan trọng của các đặc trưng
    def get_feature_importance(self, feature_names: list[str] | None = None) -> pd.DataFrame:
        names = list(feature_names) if feature_names is not None else self.feature_names
        return (
            pd.DataFrame({
                "feature": names,
                "importance": self.estimator.feature_importances_,
            })
            .sort_values("importance", ascending=False)
            .reset_index(drop=True)
        )
