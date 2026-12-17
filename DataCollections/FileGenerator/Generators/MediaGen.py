import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

from .Base import BaseFileGenerator


class MediaFileGenerator(BaseFileGenerator):
    def generate(self, file_path: Path, target_bytes: int = 200_000) -> None:
        if file_path.suffix.lower() == ".wav":
            self._audio(file_path, target_bytes)
        elif file_path.suffix.lower() == ".mp4":
            self._video(file_path, target_bytes)
        else:
            raise ValueError(f"Không hỗ trợ {file_path.suffix}")

    def _audio(self, path: Path, target: int) -> None:
        rate = 44100
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, rate, 0, "NONE", "NONE"))
            remaining = (target - 44) // 2
            while remaining > 0:
                n = min(rate * 4, remaining)
                hz = self.faker.random.choice((262, 294, 330, 349, 392, 440, 494))
                phase = np.arange(n, dtype=np.float32) * (2.0 * np.pi * hz / rate)
                samples = (np.sin(phase) + 0.25 * np.sin(2.0 * phase)) * np.hanning(n).astype(np.float32)
                audio.writeframesraw((samples * 12000.0).astype("<i2").tobytes())
                remaining -= n

    def _video(self, path: Path, target: int) -> None:
        from imageio_ffmpeg import get_ffmpeg_exe

        if target >= 2_000_000:
            resolution, fps = "1280x720", 30
        else:
            resolution = self.faker.random.choice(("480x270", "640x360", "720x400"))
            fps = 15
        command = [
            get_ffmpeg_exe(), "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc2=size={resolution}:rate={fps}",
            "-c:v", "mpeg4", "-q:v", "1", "-g", "1", "-threads", "0",
            "-t", "300", "-fs", str(target), str(path),
        ]
        subprocess.run(command, check=True, timeout=120,
                       creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
