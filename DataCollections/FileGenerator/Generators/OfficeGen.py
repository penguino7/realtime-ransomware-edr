import re
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import docx
import openpyxl
from faker import Faker
from openpyxl.drawing.image import Image

from .Base import BaseFileGenerator
from .ImageGen import picture


class OfficeDocumentGenerator(BaseFileGenerator):
    def __init__(self, faker: Faker, doc_type: str = "docx") -> None:
        super().__init__(faker)
        self.doc_type = doc_type.lower()
        if self.doc_type not in ("docx", "xlsx", "pptx"):
            raise ValueError(f"Định dạng Office không hợp lệ {self.doc_type}")

    def generate(self, file_path: Path, target_bytes: int = 40_000) -> None:
        rng = self.faker.random
        overhead = {"docx": 38000, "xlsx": 7500, "pptx": 30000}[self.doc_type]
        photo = picture(rng, target_bytes - overhead) if target_bytes > overhead + 3000 else None
        build = {"docx": self._word, "xlsx": self._excel, "pptx": self._slides}
        buffer = BytesIO()
        build[self.doc_type](photo).save(buffer)
        # Giữ hash ổn định khi tạo lại cùng seed; ảnh media đã nén sẵn nên dùng ZIP_STORED.
        with ZipFile(buffer) as source, ZipFile(file_path, "w", compression=ZIP_DEFLATED, compresslevel=1) as dest:
            for name in source.namelist():
                content = source.read(name)
                if name == "docProps/core.xml":
                    content = re.sub(rb"\d{4}-\d\d-\d\dT[\d:.]+Z", b"2025-01-01T00:00:00Z", content)
                ctype = ZIP_STORED if "/media/" in name else ZIP_DEFLATED
                dest.writestr(ZipInfo(name), content, compress_type=ctype)

    def _word(self, photo):
        doc = docx.Document()
        doc.add_heading(self.faker.sentence(nb_words=6), level=1)
        doc.add_paragraph(f"Tác giả {self.faker.name()}")
        for _ in range(self.faker.random.randint(3, 7)):
            doc.add_paragraph(self.faker.paragraph(nb_sentences=5))
        if photo:
            doc.add_picture(photo, width=docx.shared.Inches(5))
        return doc

    def _excel(self, photo):
        book = openpyxl.Workbook()
        ws = book.active
        ws.title = "Financial_Summary"
        ws.append(["Mã giao dịch", "Khách hàng", "Thành phố", "Số tiền (USD)", "Trạng thái"])
        rng = self.faker.random
        for i in range(rng.randint(20, 50)):
            ws.append([f"TXN-{1000 + i}", self.faker.name(), self.faker.city(),
                       round(rng.uniform(100, 5000), 2), rng.choice(("Pending", "Approved", "Audited"))])
        if photo:
            image = Image(photo)
            image.width, image.height = 420, 280
            ws.add_image(image, "G2")
        return book

    def _slides(self, photo):
        from pptx import Presentation
        from pptx.util import Inches

        slides = Presentation()
        for i in range(3):
            slide = slides.slides.add_slide(slides.slide_layouts[1])
            slide.shapes.title.text = self.faker.sentence(nb_words=4)
            if i == 1 and photo:
                slide.shapes.add_picture(photo, Inches(1), Inches(2), width=Inches(7))
            else:
                slide.placeholders[1].text = "\n".join(self.faker.sentences(nb=4))
        return slides
