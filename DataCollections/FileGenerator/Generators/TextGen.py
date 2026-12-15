from pathlib import Path

from faker import Faker

from .Base import BaseFileGenerator


# Mỗi bản ghi hoàn chỉnh, không cắt giữa chuỗi UTF-8.
def write_records(path: Path, target: int, faker: Faker, kind: str) -> None:
    formats = {
        "csv": ("id,item,quantity\n", "{i},{item},{qty}\n", ""),
        "json": ("[\n", '  {{"id":{i},"item":"{item}","quantity":{qty}}}', "\n]\n"),
        "html": ("<!doctype html><title>Orders</title><table>\n",
                 "<tr><td>{i}</td><td>{item}</td><td>{qty}</td></tr>\n", "</table>"),
        "xml": ("<orders>\n", '  <item id="{i}" quantity="{qty}">{item}</item>\n', "</orders>"),
        "sql": ("CREATE TABLE orders(id INTEGER PRIMARY KEY, item TEXT, quantity INTEGER);\n",
                "INSERT INTO orders VALUES ({i}, '{item}', {qty});\n", ""),
        "log": ("", "2025-05-01 10:{minute:02}:{second:02} INFO order={i} item={item} quantity={qty}\n", ""),
        "ini": ("", "[store_{i}]\nitem={item}\ncapacity={qty}\n", ""),
        "yaml": ("stores:\n", "  - id: {i}\n    item: {item}\n    capacity: {qty}\n", ""),
    }
    header, row, footer = formats[kind]
    rng = faker.random
    items = [f"{word}-{rng.randrange(1000)}" for word in faker.words(nb=32) if word.isalpha()]
    with path.open("wb") as stream:
        stream.write(header.encode())
        i = 0
        while stream.tell() < target - len(footer):
            if i and kind == "json":
                stream.write(b",\n")
            i += 1
            record = row.format(i=i, item=rng.choice(items), qty=rng.randrange(1, 5000),
                                minute=i // 60 % 60, second=i % 60)
            stream.write(record.encode())
        stream.write(footer.encode())


class TextDocumentGenerator(BaseFileGenerator):
    def generate(self, file_path: Path, target_bytes: int = 3000) -> None:
        paragraphs = [self.faker.paragraph(nb_sentences=6).encode() for _ in range(24)]
        with file_path.open("wb") as stream:
            while stream.tell() < target_bytes:
                stream.write(self.faker.random.choice(paragraphs) + b"\n\n")


class StructuredDataGenerator(BaseFileGenerator):
    def __init__(self, faker: Faker, file_type: str = "json") -> None:
        super().__init__(faker)
        self.file_type = file_type.lower()
        if self.file_type not in ("json", "csv"):
            raise ValueError(f"Định dạng không hợp lệ {file_type}")

    def generate(self, file_path: Path, target_bytes: int = 3000) -> None:
        write_records(file_path, target_bytes, self.faker, self.file_type)
