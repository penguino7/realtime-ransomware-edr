from pathlib import Path

from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from .Base import BaseFileGenerator
from .ImageGen import picture


class PDFDocumentGenerator(BaseFileGenerator):
    def generate(self, file_path: Path, target_bytes: int = 20_000) -> None:
        doc = canvas.Canvas(str(file_path), invariant=1, pageCompression=1)
        doc.setTitle(self.faker.sentence(nb_words=4))
        doc.setAuthor(self.faker.name())
        doc.setFont("Helvetica-Bold", 16)
        doc.drawString(50, 785, self.faker.company())
        doc.setFont("Helvetica", 10)
        for i in range(12):
            doc.drawString(50, 750 - i * 18, self.faker.sentence(nb_words=8)[:88])
        if target_bytes >= 4096:
            image = picture(self.faker.random, int((target_bytes - 2400) * 0.8))
            doc.drawImage(ImageReader(image), 50, 180, width=480, height=320)
        doc.save()
