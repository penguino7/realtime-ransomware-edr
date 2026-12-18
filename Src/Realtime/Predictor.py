from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite
from numbers import Integral
from pathlib import Path
from time import perf_counter_ns
from typing import Any

from ..Core.Config import Config


@dataclass(frozen=True, slots=True)
class Prediction:
    sample_id: str
    gid: int
    process_name: str
    tick_index: int
    score: float
    threshold: float
    alert: bool
    confirmed: bool
    notify: bool
    inference_ms: float
    elapsed_sec: float = 0.0
    modified_files: int = 0


class Predictor:
    def __init__(self, model_path: str | Path | None = None, *, n_jobs: int = 1) -> None:
        # PipeClient vẫn dùng được khi chưa cài thư viện ML.
        from ..Models import DetectionRule, RandomForestRansomwareModel

        if isinstance(n_jobs, bool) or not isinstance(n_jobs, int) or n_jobs == 0:
            raise ValueError("n_jobs phải là số nguyên khác 0.")
        if model_path is None:
            model_path = Config.MODELS_DIR / Config.MODEL_FILENAME
        self._model = RandomForestRansomwareModel.load(model_path)
        self._names = tuple(self._model.feature_names)
        estimator = self._model.estimator
        if self._names != tuple(Config.FEATURE_NAMES) or len(set(self._names)) != len(self._names):
            raise ValueError("Danh sách đặc trưng của model không khớp Config.FEATURE_NAMES.")
        if estimator.n_features_in_ != len(self._names):
            raise ValueError("Số đặc trưng của Random Forest không khớp model đã lưu.")
        self._named_input = hasattr(estimator, "feature_names_in_")
        if self._named_input and tuple(estimator.feature_names_in_) != self._names:
            raise ValueError("Thứ tự đặc trưng khác thứ tự khi huấn luyện.")
        if set(estimator.classes_) != {0, 1}:
            raise ValueError("Model phải có hai lớp 0 và 1.")

        # Chỉ đổi trên bản đang chạy, giữ nguyên file joblib.
        estimator.set_params(n_jobs=n_jobs)
        self._rule = DetectionRule(self._model.threshold)

    @property
    def threshold(self) -> float:
        return self._rule.threshold

    def reset(self) -> None:
        # Dùng khi bắt đầu phiên mới cùng WindowManager.
        self._rule.reset()

    def remove_group(self, sample_id: str, gid: int) -> None:
        self._rule.remove_group(sample_id, gid)

    def _score(self, tick: Mapping[str, Any]) -> tuple[float, float]:
        import numpy as np
        from pandas import DataFrame

        # Chọn theo tên để bỏ qua metadata và thứ tự của dict.
        try:
            values = [float(tick[name]) for name in self._names]
        except KeyError as exc:
            raise ValueError(f"Thiếu đặc trưng {exc.args[0]}") from exc
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Đặc trưng phải có giá trị số.") from exc
        if not all(map(isfinite, values)):
            raise ValueError("Đặc trưng chứa NaN hoặc vô cực.")

        matrix = np.asarray([values], dtype=np.float64)
        features = DataFrame(matrix, columns=self._names) if self._named_input else matrix

        start = perf_counter_ns()
        score = float(self._model.predict_proba(features)[0])
        return score, (perf_counter_ns() - start) / 1_000_000

    # Nhận một dòng từ FeatureExtractor.extract_features().
    def predict_tick(self, tick: Mapping[str, Any]) -> Prediction:
        sample_id = tick.get("sample_id")
        if not isinstance(sample_id, str) or not sample_id.strip():
            raise ValueError("Thiếu sample_id của phiên.")
        for key in ("gid", "tick_index"):
            value = tick.get(key)
            if isinstance(value, bool) or not isinstance(value, Integral) or value < 1:
                raise ValueError(f"{key} phải là số nguyên dương.")

        gid, index = int(tick["gid"]), int(tick["tick_index"])
        score, inference_ms = self._score(tick)
        detection = self._rule.update(sample_id, gid, index, score)
        elapsed_sec = max(0.0, float(tick.get("long_duration_sec", 0.0)))
        modified_files = max(0, int(tick.get("modified_file_count", 0)))
        return Prediction(
            sample_id=sample_id,
            gid=gid,
            process_name=str(tick.get("process_name") or "unknown"),
            tick_index=index,
            score=score,
            threshold=self.threshold,
            alert=detection.alert,
            confirmed=detection.confirmed,
            notify=detection.notify,
            inference_ms=inference_ms,
            elapsed_sec=elapsed_sec,
            modified_files=modified_files,
        )
