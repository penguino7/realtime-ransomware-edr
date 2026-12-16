import ntpath
from collections import Counter, OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, List, NamedTuple, Optional, Set, Tuple

try:
    from ..Core.Config import Config
except (ImportError, ValueError):
    from Src.Core.Config import Config

VALID_OPS: Set[str] = {"CREATE", "WRITE", "RENAME", "DELETE", "READ"}
OS_READONLY_PREFIXES = ("windows\\", "program files\\", "program files (x86)\\")


# Chuẩn hóa đường dẫn NT hoặc DOS về chữ thường dùng dấu '\'
def _norm_path(path: Any) -> str:
    if not path:
        return ""
    return str(path).strip().replace("/", "\\").lower()


# Kiểm tra đường dẫn hệ điều hành chỉ-đọc sau tiền tố volume (\device\harddiskvolumeX\ hoặc C:\)
def _is_readonly_os_path(norm_path: str) -> bool:
    sub = norm_path
    if sub.startswith("\\device\\harddiskvolume"):
        idx = sub.find("\\", len("\\device\\harddiskvolume"))
        sub = sub[idx + 1:] if idx != -1 else ""
    elif len(sub) >= 3 and sub[1:3] == ":\\":
        sub = sub[3:]
    if sub.startswith(OS_READONLY_PREFIXES):
        return True
    # Bỏ qua thư mục cài phần mềm theo user (users\<user>\appdata\local\programs\...)
    if sub.startswith("users\\"):
        user_sub = sub[len("users\\"):]
        slash = user_sub.find("\\")
        if slash != -1 and user_sub[slash:].startswith("\\appdata\\local\\programs\\"):
            return True
    return False


# Lấy timestamp theo giây từ các cột thời gian chuẩn của Minifilter CSV
def _parse_timestamp_sec(ev: Dict[str, Any]) -> float:
    if "timestamp" in ev and ev["timestamp"] not in (None, ""):
        return float(ev["timestamp"])
    if "timestamp_sec" in ev and ev["timestamp_sec"] not in (None, ""):
        return float(ev["timestamp_sec"])
    if "timestamp_raw" in ev and ev["timestamp_raw"] not in (None, ""):
        return float(ev["timestamp_raw"]) / 1e7
    return 0.0


# Lần đổi tên gần nhất tới mỗi đích.
class _Rename(NamedTuple):
    source_ext: str
    target_ext: str
    appended: bool
    after_write: bool


@dataclass(slots=True)
class _RecentFile:
    first_timestamp: float
    reads: int = 0
    writes: int = 0
    write_bytes: int = 0
    renames: int = 0
    deletes: int = 0

    def update(self, op: str, size_bytes: int) -> None:
        if op == "READ":
            self.reads += 1
        elif op == "WRITE":
            self.writes += 1
            self.write_bytes += size_bytes
        elif op == "RENAME":
            self.renames += 1
        elif op == "DELETE":
            self.deletes += 1


class _GroupBuffer:
    def __init__(self, gid: int, process_name: str, recent_limit: int) -> None:
        self.gid: int = gid
        self.process_name: str = process_name

        self.recent_limit = recent_limit
        self.recent_files: OrderedDict[str, _RecentFile] = OrderedDict()
        self.distinct_files_seen: Set[str] = set()
        self.ticks_emitted: int = 0

        # Đếm file thay đổi riêng với đường dẫn sinh tick.
        self.modified_file_count = 0
        self._modified_paths: Set[str] = set()

        # Lịch sử theo đường dẫn, không chuyển theo RENAME.
        self.read_paths: Set[str] = set()
        self.write_counts: Counter[str] = Counter()
        self.deleted_paths: Set[str] = set()
        self.renames: Dict[str, _Rename] = {}
        self.read_before_write = 0
        self.modified_parts: Dict[str, Tuple[str, str]] = {}

        # None là thiếu baseline, khác với ΔH bằng 0.
        self.baseline_map: Dict[str, float] = {}
        self.baseline_by_dir_stem: Dict[Tuple[str, str], float] = {}
        self.file_write_entropy: Dict[str, Tuple[float, Optional[float]]] = {}
        self.large_write_seen: Set[str] = set()

        self.long_start_time: Optional[float] = None
        self.long_end_time = 0.0

    def track_change(self, op: str, source: str, target: str) -> None:
        if op == "READ":
            self.read_paths.add(target)
            return
        if op == "CREATE":
            return

        # Metadata gộp chuỗi thay đổi của cùng một file.
        if source not in self._modified_paths:
            self.modified_file_count += 1
        if source != target:
            self._modified_paths.discard(source)
        self._modified_paths.add(target)

        # Chỉ tách thư mục và tên một lần cho mỗi đường dẫn thay đổi.
        if op == "RENAME" and source == target:
            return
        if target not in self.modified_parts:
            self.modified_parts[target] = ntpath.split(target)

        if op == "WRITE":
            if target not in self.write_counts and target in self.read_paths:
                self.read_before_write += 1
            self.write_counts[target] += 1
        elif op == "DELETE":
            self.deleted_paths.add(target)
        elif op == "RENAME":
            old = ntpath.basename(source)
            new = self.modified_parts[target][1]
            self.renames[target] = _Rename(
                source_ext=ntpath.splitext(old)[1],
                target_ext=ntpath.splitext(new)[1],
                appended=bool(old and new.startswith(old + ".") and len(new) > len(old) + 1),
                after_write=source in self.write_counts,
            )
            self.rename_entropy(source, target)

    def rename_entropy(self, source: str, target: str) -> None:
        # Giữ baseline gốc, thay trạng thái ghi của đích bằng của nguồn.
        if source in self.baseline_map:
            self.record_baseline(target, self.baseline_map[source])
        pair = self.file_write_entropy.pop(source, None)
        if pair is None:
            self.file_write_entropy.pop(target, None)
        else:
            self.file_write_entropy[target] = pair

        self.large_write_seen.discard(target)
        if source in self.large_write_seen:
            self.large_write_seen.remove(source)
            self.large_write_seen.add(target)

    def record_baseline(self, path: str, entropy: float) -> None:
        if path in self.baseline_map:
            return
        self.baseline_map[path] = entropy
        parent = ntpath.dirname(path)
        stem, _ = ntpath.splitext(ntpath.basename(path))
        if stem:
            key = (parent, stem)
            if key not in self.baseline_by_dir_stem:
                self.baseline_by_dir_stem[key] = entropy

    def lookup_baseline(self, path: str) -> Optional[float]:
        if path in self.baseline_map:
            return self.baseline_map[path]

        # Bỏ dần hậu tố từ phải sang trái.
        slash_idx = path.rfind("\\")
        cur = path
        while True:
            dot_idx = cur.rfind(".")
            if dot_idx <= slash_idx:
                break
            cur = cur[:dot_idx]
            val = self.baseline_map.get(cur)
            if val is not None:
                return val

        # Tìm theo thư mục và tên gốc.
        parent = ntpath.dirname(path)
        cur_name = path[slash_idx + 1 :]
        while True:
            dot_idx = cur_name.rfind(".")
            if dot_idx <= 0:
                break
            cur_name = cur_name[:dot_idx]
            val = self.baseline_by_dir_stem.get((parent, cur_name))
            if val is not None:
                return val

        return None

    def _path_stats(self, paths: Set[str]) -> Dict[str, Any]:
        written = paths & self.write_counts.keys()
        renamed = paths & self.renames.keys()
        deleted = paths & self.deleted_paths
        modified = paths & self.modified_parts.keys()
        return {
            "written_files_count": len(written),
            "repeat_write_count": sum(self.write_counts[p] > 1 for p in written),
            "read_files_count": len(paths & self.read_paths),
            "deleted_files_count": len(deleted),
            "renames": [self.renames[p] for p in renamed],
            "modified_parts": [self.modified_parts[p] for p in modified],
        }

    def track_recent(self, path: str, op: str, size_bytes: int, ts: float) -> None:
        # Thứ tự theo lần xuất hiện đầu tiên, không đưa đường dẫn cũ trở lại.
        stats = self.recent_files.get(path)
        if stats is None:
            if path in self.distinct_files_seen:
                return
            self.distinct_files_seen.add(path)
            if len(self.recent_files) == self.recent_limit:
                self.recent_files.popitem(last=False)
            stats = _RecentFile(ts)
            self.recent_files[path] = stats
        stats.update(op, size_bytes)

    def _slice_recent_window(self, file_limit: int, *, short: bool = False) -> Dict[str, Any]:
        ordered = list(self.recent_files)[-file_limit:]
        files = [self.recent_files[p] for p in ordered]
        paths = set(ordered)
        # Tick luôn kết thúc bằng một đường dẫn mới thuộc cả hai cửa sổ.
        window = {
            "start_time": files[0].first_timestamp,
            "end_time": self.long_end_time,
            "read_count": sum(f.reads for f in files),
            "write_count": sum(f.writes for f in files),
            "rename_count": sum(f.renames for f in files),
            "delete_count": sum(f.deletes for f in files),
            "distinct_files": paths,
            "entropy_pairs": [
                self.file_write_entropy[p] for p in paths if p in self.file_write_entropy
            ],
        }
        if short:
            window["write_bytes"] = sum(f.write_bytes for f in files)
            window.update(self._path_stats(paths))
        return window

    def build_long_window(self) -> Dict[str, Any]:
        paths = self.distinct_files_seen.copy()
        return {
            "start_time": self.long_start_time if self.long_start_time is not None else 0.0,
            "end_time": self.long_end_time,
            "distinct_files": paths,
            "modified_file_count": self.modified_file_count,
            "read_before_write_count": self.read_before_write,
            "entropy_pairs": list(self.file_write_entropy.values()),
            **self._path_stats(paths),
        }


# Mỗi GID phát một tick sau N_BASE đường dẫn đích mới.
class WindowManager:
    def __init__(
        self,
        n_base: Optional[int] = None,
        short_window_size: Optional[int] = None,
        medium_window_size: Optional[int] = None,
        excluded_processes: Optional[Set[str]] = None,
        min_read_baseline_bytes: Optional[int] = None,
    ) -> None:
        self.n_base: int = n_base if n_base is not None else Config.N_BASE
        self.short_window_size: int = (
            short_window_size if short_window_size is not None else Config.SHORT_WINDOW_SIZE
        )
        self.medium_window_size: int = (
            medium_window_size if medium_window_size is not None else Config.MEDIUM_WINDOW_SIZE
        )
        if min(self.n_base, self.short_window_size, self.medium_window_size) < 1:
            raise ValueError("Kích thước tick và cửa sổ phải lớn hơn 0.")
        self.min_read_baseline_bytes: int = (
            min_read_baseline_bytes
            if min_read_baseline_bytes is not None
            else Config.MIN_READ_BASELINE_BYTES
        )
        if self.min_read_baseline_bytes < 0:
            raise ValueError("Ngưỡng kích thước đọc baseline không được âm.")
        self.excluded_processes: Set[str] = (
            excluded_processes if excluded_processes is not None else Config.EXCLUDED_PROCESSES
        )
        self._buffers: Dict[int, _GroupBuffer] = {}
        self._pending_recycle_reads: Dict[int, List[Tuple[str, float]]] = {}

    def reset(self) -> None:
        self._buffers.clear()
        self._pending_recycle_reads.clear()

    def remove_group(self, gid: int) -> None:
        self._buffers.pop(gid, None)
        self._pending_recycle_reads.pop(gid, None)

    # Phát ba cửa sổ khi đủ một tick.
    def add_event(
        self, event: Dict[str, Any]
    ) -> Optional[Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], int, str]]:
        try:
            gid = int(event.get("gid", 0))
        except (TypeError, ValueError):
            return None
        if gid <= 0:
            return None

        proc_raw = str(event.get("process_name", "")).strip()
        proc_lower = proc_raw.lower()
        if proc_lower in self.excluded_processes:
            return None

        op = str(event.get("operation", "")).strip().upper()
        if op not in VALID_OPS:
            return None

        old_path = _norm_path(event.get("file_path", ""))
        if op == "RENAME":
            new_path = _norm_path(event.get("new_path") or event.get("new_file_path") or "")
            target_path = new_path or old_path
        else:
            target_path = old_path

        if not old_path or not target_path:
            return None

        size_bytes = int(event.get("size_bytes") or event.get("data_length") or 0)
        entropy = float(event.get("entropy") if event.get("entropy") not in (None, "") else -1.0)

        # Bỏ qua CREATE/READ/DELETE trong $Recycle.Bin để tránh sinh tick nhiễu (vd. Babuk),
        # nhưng giữ baseline READ để không mất ΔH nếu ransomware mã hóa trực tiếp trong đó (vd. Ryuk).
        if op in ("CREATE", "READ", "DELETE") and "\\$recycle.bin\\" in target_path:
            existing = self._buffers.get(gid)
            if op == "READ" and entropy >= 0.0 and size_bytes >= self.min_read_baseline_bytes:
                if existing is not None:
                    existing.record_baseline(target_path, entropy)
                    existing.read_paths.add(target_path)
                else:
                    self._pending_recycle_reads.setdefault(gid, []).append((target_path, entropy))
            elif op == "DELETE" and existing is not None:
                prev_we = existing.file_write_entropy.get(target_path)
                if prev_we is not None and prev_we[0] == 0.0:
                    existing.file_write_entropy.pop(target_path, None)
                    existing.large_write_seen.discard(target_path)
            return None

        # Lọc thao tác mở và đọc trong thư mục hệ thống.
        if op in ("CREATE", "READ") and _is_readonly_os_path(target_path):
            return None

        buf = self._buffers.get(gid)
        if buf is None:
            buf = _GroupBuffer(gid, proc_raw or "unknown", max(self.short_window_size, self.medium_window_size))
            for rec_path, rec_entropy in self._pending_recycle_reads.pop(gid, ()):
                buf.record_baseline(rec_path, rec_entropy)
                buf.read_paths.add(rec_path)
            self._buffers[gid] = buf
        elif proc_raw and buf.process_name == "unknown":
            buf.process_name = proc_raw

        # Gỡ mẫu entropy 0 trước khi ghi nhận thống kê xóa.
        if op == "DELETE":
            prev_we = buf.file_write_entropy.get(target_path)
            if prev_we is not None and prev_we[0] == 0.0:
                buf.file_write_entropy.pop(target_path, None)
                buf.large_write_seen.discard(target_path)

        ts = _parse_timestamp_sec(event)

        buf.track_change(op, old_path, target_path)
        if op == "READ" and entropy >= 0.0 and size_bytes >= self.min_read_baseline_bytes:
            buf.record_baseline(target_path, entropy)

        # Giữ mẫu lớn khi gặp phần ghi nhỏ hoặc toàn byte 0.
        if op == "WRITE" and entropy >= 0.0:
            is_large = size_bytes >= 256
            prev_we = buf.file_write_entropy.get(target_path)
            keep_previous = entropy == 0.0 and prev_we is not None and prev_we[0] > 0.0
            if not keep_previous and (is_large or target_path not in buf.large_write_seen):
                base_h = buf.lookup_baseline(target_path)
                diff = round(entropy - base_h, 6) if base_h is not None else None
                buf.file_write_entropy[target_path] = (entropy, diff)
                if is_large:
                    buf.large_write_seen.add(target_path)

        if buf.long_start_time is None:
            buf.long_start_time = ts
        buf.long_end_time = ts

        buf.track_recent(target_path, op, size_bytes, ts)

        if len(buf.distinct_files_seen) >= (buf.ticks_emitted + 1) * self.n_base:
            buf.ticks_emitted += 1
            short_w = buf._slice_recent_window(self.short_window_size, short=True)
            med_w = buf._slice_recent_window(self.medium_window_size)
            long_w = buf.build_long_window()
            return short_w, med_w, long_w, buf.ticks_emitted, buf.process_name

        return None
