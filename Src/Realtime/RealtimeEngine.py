from collections.abc import Iterator
from uuid import uuid4

from ..Features import FeatureExtractor, WindowManager
from .PipeClient import PipeClient
from .Predictor import Prediction, Predictor
from .ProcessTracker import ProcessTracker


class RealtimeEngine:
    def __init__(self, predictor: Predictor | None = None) -> None:
        self.predictor = predictor if predictor is not None else Predictor()
        self.tracker = ProcessTracker()
        self.window_manager = WindowManager()
        self.extractor = FeatureExtractor()
        self.sample_id = uuid4().hex

    def reset(self) -> None:
        self.tracker.reset()
        self.window_manager.reset()
        self.predictor.reset()
        self.sample_id = uuid4().hex

    def remove_group(self, gid: int) -> None:
        self.window_manager.remove_group(gid)
        self.predictor.remove_group(self.sample_id, gid)
        self.tracker.remove_group(gid)

    def process_event(self, event: dict) -> Prediction | None:
        io = self.tracker.track_event(event)
        # Driver gửi GROUP_EXIT sau các I/O cuối, kể cả khi PID đã thoát.
        if event["operation"] == "GROUP_EXIT":
            self.remove_group(int(event["gid"]))
            return None
        if io is None:
            return None

        windows = self.window_manager.add_event(io)
        if windows is None:
            return None
        short, medium, long, index, name = windows
        tick = self.extractor.extract_features(
            short, medium, long, sample_id=self.sample_id,
            gid=int(io["gid"]), process_name=name, tick_index=index,
        )
        tick["modified_file_count"] = int(long.get("modified_file_count", 0))
        return self.predictor.predict_tick(tick)

    def stream(self, client: PipeClient | None = None) -> Iterator[Prediction]:
        pipe = client if client is not None else PipeClient()
        self.reset()
        try:
            for event in pipe.stream(on_disconnect=self.reset):
                prediction = self.process_event(event)
                if prediction is not None:
                    yield prediction
        finally:
            pipe.close()
            self.reset()
