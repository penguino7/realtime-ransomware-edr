import os
from typing import Any, Dict, List, Optional, Set, Tuple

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


# Bộ đệm trạng thái riêng cho mỗi GroupId (GID)
class _GroupBuffer:
    def __init__(self, gid: int, process_name: str) -> None:
        self.gid: int = gid
        self.process_name: str = process_name

        self.recent_events: List[Dict[str, Any]] = []
        self.distinct_files_seen: Set[str] = set()
        self.distinct_files_order: List[str] = []
        self.ticks_emitted: int = 0

        # Đếm file thay đổi riêng với đường dẫn sinh tick.
        self.modified_file_count = 0
        self._modified_paths: Set[str] = set()
        self._read_paths: Set[str] = set()
        self._pending_temp: Set[str] = set()
        self.confirmed_temp_paths: Set[str] = set()

        # Trạng thái Entropy gốc & lúc ghi (cộng dồn toàn vòng đời GID)
        self.baseline_map: Dict[str, float] = {}
        self.baseline_by_dir_stem: Dict[Tuple[str, str], float] = {}
        self.file_write_entropy: Dict[str, Tuple[float, float]] = {}
        self.large_write_seen: Set[str] = set()

        # Bộ đếm cộng dồn cho Long Window (không cần giữ toàn bộ events từ đầu)
        self.long_start_time: Optional[float] = None
        self.long_end_time: float = 0.0
        self.long_write_ops: int = 0
        self.long_read_ops: int = 0
        self.long_write_bytes: int = 0
        self.long_rename_count: int = 0
        self.long_delete_count: int = 0
        self.long_written_files: Set[str] = set()

    def _reset_temp_save(self, path: str) -> None:
        self._read_paths.discard(path)
        self._pending_temp.discard(path)
        self._pending_temp.discard(path + ".tmp")

    def track_change(self, op: str, source: str, target: str) -> None:
        # Một chuỗi WRITE, RENAME, DELETE chỉ tính một lần.
        if op in {"WRITE", "RENAME", "DELETE"}:
            if source not in self._modified_paths:
                self.modified_file_count += 1
            if source != target:
                self._modified_paths.discard(source)
            self._modified_paths.add(target)

        # Chỉ xác nhận sau READ x, WRITE x.tmp, RENAME x.tmp -> x.
        self.confirmed_temp_paths.discard(target)
        if op == "READ":
            self._read_paths.add(target)
        elif op == "WRITE" and target.endswith(".tmp") and target[:-4] in self._read_paths:
            self._pending_temp.add(target)
        elif op == "RENAME" and source != target:
            self.confirmed_temp_paths.discard(source)
            if source in self._pending_temp and source == target + ".tmp":
                self.confirmed_temp_paths.add(source)
            self._reset_temp_save(source)
            self._reset_temp_save(target)
        elif op == "DELETE":
            self._reset_temp_save(target)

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
        parent = os.path.dirname(path)
        stem, _ = os.path.splitext(os.path.basename(path))
        if stem:
            key = (parent, stem)
            if key not in self.baseline_by_dir_stem:
                self.baseline_by_dir_stem[key] = entropy

    def lookup_baseline(self, path: str) -> Optional[float]:
        if path in self.baseline_map:
            return self.baseline_map[path]

        # 1. Thử cắt dần từng đuôi nối thêm từ phải sang trái trong baseline_map
        #    (khớp cả đuôi đơn a.docx.locked lẫn đuôi đa chấm Phobos/Thanos như a.sqlite.id[...].[email].eight)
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

        # 2. Nếu đuôi gốc đã bị thay thế hoàn toàn (a.docx -> a.locked hoặc a.id[...].[email].eight),
        #    tra theo (parent, stem) từ dài xuống ngắn trong baseline_by_dir_stem
        parent = os.path.dirname(path)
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

    def _slice_recent_window(self, file_limit: int) -> Dict[str, Any]:
        target_list = self.distinct_files_order[-file_limit:]
        target_set = set(target_list)

        first_idx = None
        for i, ev in enumerate(self.recent_events):
            if ev["target_path"] in target_set:
                first_idx = i
                break

        if first_idx is None:
            events: List[Dict[str, Any]] = []
        else:
            events = [
                ev for ev in self.recent_events[first_idx:]
                if ev["target_path"] in target_set
            ]

        entropy_pairs = [
            self.file_write_entropy[p]
            for p in target_set
            if p in self.file_write_entropy
        ]
        return {
            "events": events,
            "distinct_files": target_set,
            "confirmed_temp_paths": self.confirmed_temp_paths & target_set,
            "entropy_pairs": entropy_pairs,
        }

    def trim_recent_events(self, medium_size: int) -> None:
        if len(self.distinct_files_order) <= medium_size:
            return
        active_med = set(self.distinct_files_order[-medium_size:])
        first_idx = None
        for i, ev in enumerate(self.recent_events):
            if ev["target_path"] in active_med:
                first_idx = i
                break
        if first_idx is None:
            self.recent_events.clear()
        elif first_idx > 0:
            self.recent_events = self.recent_events[first_idx:]

    def build_long_window(self) -> Dict[str, Any]:
        return {
            "start_time": self.long_start_time if self.long_start_time is not None else 0.0,
            "end_time": self.long_end_time,
            "distinct_files": self.distinct_files_seen.copy(),
            "confirmed_temp_paths": self.confirmed_temp_paths.copy(),
            "modified_file_count": self.modified_file_count,
            "write_ops": self.long_write_ops,
            "read_ops": self.long_read_ops,
            "write_bytes": self.long_write_bytes,
            "rename_count": self.long_rename_count,
            "delete_count": self.long_delete_count,
            "written_files_count": len(self.long_written_files),
            "entropy_pairs": list(self.file_write_entropy.values()),
        }


# Mỗi GID phát một tick sau N_BASE đường dẫn đích mới.
class WindowManager:
    def __init__(
        self,
        n_base: Optional[int] = None,
        short_window_size: Optional[int] = None,
        medium_window_size: Optional[int] = None,
        excluded_processes: Optional[Set[str]] = None,
    ) -> None:
        self.n_base: int = n_base if n_base is not None else Config.N_BASE
        self.short_window_size: int = (
            short_window_size if short_window_size is not None else Config.SHORT_WINDOW_SIZE
        )
        self.medium_window_size: int = (
            medium_window_size if medium_window_size is not None else Config.MEDIUM_WINDOW_SIZE
        )
        self.excluded_processes: Set[str] = (
            excluded_processes if excluded_processes is not None else Config.EXCLUDED_PROCESSES
        )
        self._buffers: Dict[int, _GroupBuffer] = {}

    def reset(self) -> None:
        self._buffers.clear()

    # Nạp 1 dòng IRP (dict từ CSV hoặc listener) và trả về (short_w, med_w, long_w, tick_idx, proc_name) khi chạm Tick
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

        # Bước 1: Bỏ qua CREATE/READ vào thư mục hệ điều hành chỉ-đọc (không tính vào thời gian/Tick)
        if op in ("CREATE", "READ") and _is_readonly_os_path(target_path):
            return None

        buf = self._buffers.get(gid)
        if buf is None:
            if op == "DELETE" and "\\$recycle.bin\\" in target_path:
                return None
            buf = _GroupBuffer(gid=gid, process_name=proc_raw or "unknown")
            self._buffers[gid] = buf
        elif proc_raw and buf.process_name == "unknown":
            buf.process_name = proc_raw

        # File bị ghi toàn byte 0 (wipe 0x00) rồi DELETE:
        # gỡ giá trị 0.0 khỏi file_write_entropy để không kéo tụt mean_entropy/entropy_diff,
        # và làm bước này trước khi lọc DELETE ở $Recycle.Bin (tránh rác từ SHEmptyRecycleBin)
        if op == "DELETE":
            prev_we = buf.file_write_entropy.get(target_path)
            if prev_we is not None and prev_we[0] == 0.0:
                buf.file_write_entropy.pop(target_path, None)
                buf.large_write_seen.discard(target_path)
            if "\\$recycle.bin\\" in target_path:
                return None

        ts = _parse_timestamp_sec(event)
        size_bytes = int(event.get("size_bytes") or event.get("data_length") or 0)
        entropy = float(event.get("entropy") if event.get("entropy") not in (None, "") else -1.0)

        # Bước 2: Theo dõi file thay đổi và chuyển entropy khi đổi tên.
        buf.track_change(op, old_path, target_path)
        if op == "RENAME" and old_path != target_path:
            buf.rename_entropy(old_path, target_path)

        # Bước 3: First-Read-Wins cập nhật baseline từ OP_READ (ByteOffset == 0 -> entropy >= 0)
        if op == "READ" and entropy >= 0.0:
            buf.record_baseline(target_path, entropy)

        # Bước 4: Cập nhật Write-Entropy & Delta H từ OP_WRITE (chặn footer < 256B và khối 0x00 ghi đè chunk đã có dữ liệu > 0)
        if op == "WRITE" and entropy >= 0.0:
            is_large = size_bytes >= 256
            prev_we = buf.file_write_entropy.get(target_path)
            if entropy == 0.0 and prev_we is not None and prev_we[0] > 0.0:
                pass
            elif is_large or target_path not in buf.large_write_seen:
                base_h = buf.lookup_baseline(target_path)
                diff = round(entropy - base_h, 6) if base_h is not None else 0.0
                buf.file_write_entropy[target_path] = (entropy, diff)
                if is_large:
                    buf.large_write_seen.add(target_path)

        # Bước 5: Cập nhật bộ đếm cộng dồn Long Window & bộ đệm sự kiện gần đây
        if buf.long_start_time is None:
            buf.long_start_time = ts
        buf.long_end_time = ts

        if op == "WRITE":
            buf.long_write_ops += 1
            buf.long_write_bytes += size_bytes
            buf.long_written_files.add(target_path)
        elif op == "READ":
            buf.long_read_ops += 1
        elif op == "RENAME":
            buf.long_rename_count += 1
        elif op == "DELETE":
            buf.long_delete_count += 1

        if target_path not in buf.distinct_files_seen:
            buf.distinct_files_seen.add(target_path)
            buf.distinct_files_order.append(target_path)

        buf.recent_events.append({
            "timestamp": ts,
            "operation": op,
            "target_path": target_path,
            "size_bytes": size_bytes,
        })
        buf.trim_recent_events(self.medium_window_size)

        if len(buf.distinct_files_seen) >= (buf.ticks_emitted + 1) * self.n_base:
            buf.ticks_emitted += 1
            short_w = buf._slice_recent_window(self.short_window_size)
            med_w = buf._slice_recent_window(self.medium_window_size)
            long_w = buf.build_long_window()
            return short_w, med_w, long_w, buf.ticks_emitted, buf.process_name

        return None
