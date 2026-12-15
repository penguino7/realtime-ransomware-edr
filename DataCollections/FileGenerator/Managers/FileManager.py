import json
import secrets
import shutil
import stat
from collections import Counter
from datetime import datetime
from pathlib import Path
from random import Random

from faker import Faker

from Src.Core.Helpers import get_monitored_directories
from ..Generators import (
    ArchiveFileGenerator, DatabaseConfigFileGenerator, ImageFileGenerator,
    MediaFileGenerator, OfficeDocumentGenerator, PDFDocumentGenerator,
    SourceCodeGenerator, StructuredDataGenerator, TextDocumentGenerator,
)
from ..Profiles import EXTENSIONS, LAYOUTS, plan
from .ManifestManager import DEFAULT_METADATA, ManifestManager


def _root(path: Path) -> Path:
    path = Path(path).absolute()
    if path.is_symlink() or (path.exists() and getattr(path.lstat(), "st_file_attributes", 0)
                             & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"Không dùng liên kết làm thư mục phiên {path}")
    return path.resolve()


def _folders(roots: list[Path], layout: str, rng: Random) -> list[tuple[Path, Path]]:
    low, high, min_depth, max_depth = LAYOUTS[layout]
    depth = rng.randint(min_depth, max_depth)
    count = max(len(roots), rng.randint(low, high))
    depth = min(depth, count - len(roots) + 1)
    names = ("Hồ sơ", "Design", "Dự án", "Media", "Data", "Kế toán", "Archive", "Reports", "2025")
    folders = []
    for i in range(count):
        if i < depth:
            root = roots[0]
            parent = folders[-1][1] if i else root
        elif i < depth + len(roots) - 1:
            root = parent = roots[i - depth + 1]
        else:
            parents = [(r, d) for r, d in folders if len(d.relative_to(r).parts) < depth]
            root, parent = rng.choice(parents + [(r, r) for r in roots])
        folder = parent / f"{rng.choice(names)}_{i + 1:02}"
        folder.mkdir()
        folders.append((root, folder))
    return folders + [(root, root) for root in roots]


class FileEnvironmentManager:
    REGISTRY_FILENAME = "decoy_registry.json"

    def __init__(self, base_dirs: list[Path] | None = None, locale: str = "en_US",
                 metadata_dir: Path = DEFAULT_METADATA):
        self.faker = Faker(locale)
        self.target_dirs = [_root(d) for d in (base_dirs or get_monitored_directories())]
        self.metadata = ManifestManager(metadata_dir)
        registry_dir = (Path(__file__).resolve().parents[1] if self.metadata.directory == DEFAULT_METADATA
                        else self.metadata.directory)
        self.registry_path = registry_dir / self.REGISTRY_FILENAME
        self.created_files = []
        self.summary = {}
        self.generators = {
            "": TextDocumentGenerator(self.faker),
            ".txt": TextDocumentGenerator(self.faker),
            ".json": StructuredDataGenerator(self.faker, "json"),
            ".csv": StructuredDataGenerator(self.faker, "csv"),
            ".pdf": PDFDocumentGenerator(self.faker),
            ".jpg": ImageFileGenerator(self.faker, "JPEG"),
            ".png": ImageFileGenerator(self.faker, "PNG"),
            ".zip": ArchiveFileGenerator(self.faker, "zip"),
            **{ext: MediaFileGenerator(self.faker) for ext in EXTENSIONS["media"]},
        }
        for group, generator in (("office", OfficeDocumentGenerator), ("code", SourceCodeGenerator),
                                 ("database", DatabaseConfigFileGenerator)):
            self.generators.update({ext: generator(self.faker, ext[1:]) for ext in EXTENSIONS[group]})

    def _validate(self, session: str) -> None:
        if self.metadata.manifest(session).exists() or self.metadata.active_roots(session):
            raise FileExistsError(f"Trùng mã phiên {session}")
        for i, root in enumerate(self.target_dirs):
            if self.metadata.directory.is_relative_to(root) or self.registry_path.is_relative_to(root):
                raise ValueError("Đặt metadata và registry bên ngoài thư mục file mồi.")
            if any(root.is_relative_to(d) or d.is_relative_to(root) for d in self.target_dirs[:i]):
                raise ValueError("Các thư mục gốc không được lồng nhau.")
            if self.metadata.owner(root) or (root.exists() and any(root.iterdir())):
                raise ValueError(f"Chọn thư mục trống hoặc cleanup phiên cũ tại {root}")

    def populate(self, total_files: int = 300, *, profile: str = "general", size: str = "balanced",
                 layout: str = "normal", seed: int | None = None, session: str | None = None) -> list[Path]:
        if seed is None:
            seed = secrets.randbits(32)
        if session is None:
            session = datetime.now().strftime(f"{profile}_%Y%m%d_%H%M%S_%f")
        if layout not in LAYOUTS:
            raise ValueError(f"Layout không hợp lệ {layout}")
        rng = Random(seed)
        self.faker.seed_instance(seed)
        specs = plan(total_files, profile, size, rng)
        self._validate(session)
        extensions = {spec.extension for spec in specs}
        if ".mp4" in extensions or ".pptx" in extensions:
            from importlib.util import find_spec
            for ext, package in ((".mp4", "imageio_ffmpeg"), (".pptx", "pptx")):
                if ext in extensions and find_spec(package) is None:
                    raise ValueError(f"Thiếu {package}. Chạy python -m pip install -r requirements.txt")
        for root in self.target_dirs:
            self.metadata.claim(root, session)
        destinations = _folders(self.target_dirs, layout, rng)
        rng.shuffle(destinations)
        names = ("Báo cáo tháng", "Budget", "Kế hoạch dự án", "IMG", "Notes", "Hợp đồng",
                 "Profile", "Research", "Tổng hợp chi phí", "Backup", "Số liệu", "Draft")
        previous = {}
        rows = []
        self.created_files.clear()
        for i, spec in enumerate(specs, 1):
            root, folder = destinations[(i - 1) % len(destinations)]
            ext = spec.extension
            name = f"{rng.choice(names)}_{i:04}{ext}"
            # Một số file trùng tên ở các thư mục khác nhau.
            if ext in previous and rng.random() < 0.12 and not (folder / previous[ext]).exists():
                name = previous[ext]
            previous[ext] = name
            file = folder / name
            file.touch(exist_ok=False)
            self.generators[ext].generate(file, spec.target_bytes)
            self.created_files.append(file)
            rows.append(self.metadata.record(i, root, file, spec))

        params = dict(session_id=session, profile=profile, size_profile=size, layout=layout, seed=seed)
        self.summary = self.metadata.save(params, rows)
        entries = self._registry()
        entries.extend(map(str, self.created_files))
        self._save_registry(entries)
        return self.created_files

    def _registry(self) -> list[str]:
        if self.registry_path.exists():
            return json.loads(self.registry_path.read_text(encoding="utf-8"))
        return []

    def _save_registry(self, entries: list[str]) -> None:
        if entries:
            self.registry_path.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            self.registry_path.unlink(missing_ok=True)

    def cleanup(self, session: str | None = None) -> int:
        original = self._registry()
        entries = original
        deleted = 0
        for root in self.target_dirs:
            if _root(root) != root:
                raise ValueError(f"Thư mục đã thay đổi {root}")
            owner = self.metadata.owner(root)
            if not owner or (session is not None and owner != session):
                continue
            if root.exists():
                deleted += sum(file.is_file() for file in root.rglob("*"))
                shutil.rmtree(root)
            self.metadata.release(root)
            entries = [entry for entry in entries if not Path(entry).is_relative_to(root)]
        if entries != original:
            self._save_registry(entries)
        if session is None or session == self.summary.get("session_id"):
            self.created_files.clear()
            self.summary.clear()
        return deleted

    def get_summary_report(self) -> dict:
        return {
            "total_size_bytes": 0,
            **self.summary,
            "total_files": len(self.created_files),
            "breakdown_by_extension": dict(Counter(p.suffix for p in self.created_files)),
            "total_size_mb": round(self.summary.get("total_size_bytes", 0) / 1024**2, 2),
            "target_directories": [str(d) for d in self.target_dirs],
        }
