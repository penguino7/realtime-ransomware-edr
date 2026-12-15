from io import BytesIO
from math import sqrt
from pathlib import Path

import numpy as np
from faker import Faker
from PIL import Image

from .Base import BaseFileGenerator


def picture(rng, target: int, fmt: str = "JPEG") -> BytesIO:
    # Cảnh màu tổng hợp có nhiễu hạt, điều chỉnh theo dung lượng đã nén.
    pixels = target / (2.45 if fmt == "PNG" else 0.68)
    source = np.random.default_rng(rng.getrandbits(64))
    colors = source.integers(32, 224, (5, 7, 3), dtype=np.uint8)
    for _ in range(3):
        width = max(12, int(sqrt(pixels * 1.5)))
        height = max(8, width * 2 // 3)
        base = Image.fromarray(colors).resize((width, height), Image.Resampling.BICUBIC)
        noise = source.integers(0, 64, (height, width, 3), dtype=np.uint8)
        data = np.asarray(base.point(lambda v: int(v * 0.74))) + noise
        output = BytesIO()
        Image.fromarray(data).save(output, format=fmt, quality=91, compress_level=1)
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
