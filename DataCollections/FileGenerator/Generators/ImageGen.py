from io import BytesIO
from math import sqrt
from pathlib import Path

import numpy as np
from faker import Faker
from PIL import Image

from .Base import BaseFileGenerator


def picture(rng, target: int, fmt: str = "JPEG") -> BytesIO:
    # Cảnh màu tổng hợp có nhiễu hạt, điều chỉnh theo dung lượng đã nén.
    pixels = target / (3.18 if fmt == "PNG" else 0.51)
    source = np.random.default_rng(rng.getrandbits(64))
    colors = (source.integers(32, 224, (5, 7, 3), dtype=np.uint8) * 0.74).astype(np.uint8)
    for _ in range(3):
        width = max(12, int(sqrt(pixels * 1.5)))
        height = max(8, width * 2 // 3)
        base = Image.fromarray(colors).resize((width, height), Image.Resampling.BILINEAR)
        arr = np.asarray(base).copy()
        arr += (np.frombuffer(source.bytes(height * width * 3), dtype=np.uint8) & 63).reshape(height, width, 3)
        output = BytesIO()
        Image.fromarray(arr).save(output, format=fmt, quality=91, compress_level=1)
        actual = output.tell()
        output.seek(0)
        if 0.8 * target < actual < 1.2 * target:
            break
        pixels *= target / actual
    return output


class ImageFileGenerator(BaseFileGenerator):
    def __init__(self, faker: Faker, image_format: str = "JPEG") -> None:
        super().__init__(faker)
        self.image_format = image_format.upper()

    def generate(self, file_path: Path, target_bytes: int = 180_000) -> None:
        file_path.write_bytes(picture(self.faker.random, target_bytes, self.image_format).getbuffer())
