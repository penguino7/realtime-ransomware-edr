import csv
import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from ..Profiles import FileSpec, bucket

DEFAULT_METADATA = Path(__file__).resolve().parents[3] / "Data" / "Metadata"


def fingerprint(path: Path) -> tuple[int, float, str]:
    digest = hashlib.sha256()
    counts = np.zeros(256, dtype=np.int64)
    with path.open("rb") as stream:
        while chunk := stream.read(256 * 1024):
            digest.update(chunk)
            counts += np.bincount(np.frombuffer(chunk, dtype=np.uint8), minlength=256)
    length = int(counts.sum())
    if not length:
        raise ValueError(f"File rỗng {path}")
    probabilities = counts[counts > 0] / length
    entropy = -float(probabilities @ np.log2(probabilities))
    return length, round(entropy, 6), digest.hexdigest()


class ManifestManager:
    def __init__(self, metadata_dir: Path = DEFAULT_METADATA):
        self.directory = Path(metadata_dir).resolve()

    def manifest(self, session: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", session) or Path(session).is_reserved():
            raise ValueError("Mã phiên chỉ dùng chữ ASCII, số, dấu gạch ngang và gạch dưới.")
        return self.directory / "Manifests" / f"{session}.csv"

    def _marker(self, root: Path) -> Path:
        key = hashlib.sha256(str(root).casefold().encode()).hexdigest()
        return self.directory / "Active" / f"{key}.json"

    def claim(self, root: Path, session: str) -> None:
        # Ghi quyền sở hữu bên ngoài cây dữ liệu để không ảnh hưởng số file.
        root.mkdir(parents=True, exist_ok=True)
        if any(root.iterdir()):
            raise ValueError(f"Cần thư mục trống cho phiên mới {root}")
        marker = self._marker(root)
        marker.parent.mkdir(parents=True, exist_ok=True)
        with marker.open("x", encoding="utf-8") as stream:
            json.dump({"root": str(root), "id": root.stat().st_ino, "session": session}, stream)

    def owner(self, root: Path) -> str | None:
        marker = self._marker(root)
        if not marker.exists():
            return None
        info = json.loads(marker.read_text(encoding="utf-8"))
        if Path(info["root"]) != root or (root.exists() and root.stat().st_ino != info["id"]):
            raise ValueError(f"Thư mục đã thay đổi {root}")
        return info["session"]

    def active_roots(self, session: str) -> list[Path]:
        roots = []
        for marker in (self.directory / "Active").glob("*.json"):
            info = json.loads(marker.read_text(encoding="utf-8"))
            if info["session"] == session:
                root = Path(info["root"])
                if self.owner(root) == session:
                    roots.append(root)
        return roots

    def release(self, root: Path) -> None:
        self._marker(root).unlink(missing_ok=True)

    @staticmethod
    def record(index: int, root: Path, file: Path, spec: FileSpec) -> dict:
        length, entropy, digest = fingerprint(file)
        return {
            "file_id": index, "root": str(root), "relative_path": file.relative_to(root).as_posix(),
            "group": spec.group, "extension": spec.extension, "target_size_class": spec.size,
            "target_bytes": spec.target_bytes, "size_bytes": length, "size_class": bucket(length),
            "initial_entropy": entropy, "sha256": digest,
        }

    def save(self, params: dict, rows: list[dict]) -> dict:
        path = self.manifest(params["session_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=[*params, *rows[0]])
            writer.writeheader()
            writer.writerows({**params, **row} for row in rows)
        summary = {
            **params, "created_utc": datetime.now(timezone.utc).isoformat(),
            "total_files": len(rows), "total_size_bytes": sum(row["size_bytes"] for row in rows),
            "mean_entropy": round(sum(row["initial_entropy"] for row in rows) / len(rows), 6),
            "size_mismatches": sum(row["size_class"] != row["target_size_class"] for row in rows),
        }
        for field in ("group", "target_size_class", "size_class"):
            summary[field] = json.dumps(Counter(row[field] for row in rows), sort_keys=True)
        with (self.directory / "sessions.csv").open("a", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=summary.keys())
            if stream.tell() == 0:
                writer.writeheader()
            writer.writerow(summary)
        return summary

    def inputs(self, session: str, directory: Path | None = None) -> tuple[list[Path], list[Path]]:
        roots = []
        paths = []
        with self.manifest(session).open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                root = Path(row["root"]).resolve()
                if row["session_id"] != session or (directory and root != directory.resolve()):
                    raise ValueError("Mã phiên hoặc --dir không khớp manifest.")
                if root not in roots:
                    if self.owner(root) != session or not root.is_dir():
                        raise ValueError(f"Phiên không còn hoạt động tại {root}")
                    roots.append(root)
                file = root / row["relative_path"]
                if not file.resolve().is_relative_to(root):
                    raise ValueError(f"Đường dẫn nằm ngoài phiên {file}")
                if file.is_file():
                    paths.append(file)
        if not paths:
            raise ValueError("Không còn file nào của phiên này.")
        return roots, paths
