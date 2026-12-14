from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from math import isfinite
from typing import Any

from .PipeClient import OPERATIONS


@dataclass(slots=True)
class ProcessInfo:
    pid: int
    process_name: str
    first_seen: float
    last_seen: float
    event_count: int = 0
    write_count: int = 0
    rename_count: int = 0
    delete_count: int = 0


@dataclass(slots=True)
class GroupInfo:
    gid: int
    first_seen: float
    last_seen: float
    last_pid: int
    event_count: int = 0
    processes: dict[int, ProcessInfo] = field(default_factory=dict)


def _parse_id(value: Any, field_name: str) -> int:
    if isinstance(value, str) and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 < value <= 0xFFFFFFFF:
        raise ValueError(f"{field_name} phải là số nguyên dương 32 bit.")
    return value


# Mỗi phiên có một tracker. PID đã quan sát có thể đã thoát.
class ProcessTracker:
    def __init__(self) -> None:
        self._groups: dict[int, GroupInfo] = {}

    def update(self, event: Mapping[str, Any]) -> None:
        gid = _parse_id(event.get("gid"), "gid")
        pid = _parse_id(event.get("pid"), "pid")
        op = event.get("operation")
        if op not in OPERATIONS.values():
            raise ValueError(f"Thao tác I/O không hợp lệ: {op}")
        try:
            ts = float(event["timestamp_sec"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Thiếu hoặc sai timestamp_sec.") from exc
        if not isfinite(ts):
            raise ValueError("timestamp_sec phải là số hữu hạn.")
        name = str(event.get("process_name") or "").strip() or "unknown"

        group = self._groups.get(gid)
        if group is None:
            group = GroupInfo(gid, ts, ts, pid)
            self._groups[gid] = group

        # Sự kiện có thể đến lệch thứ tự thời gian.
        group.event_count += 1
        group.first_seen = min(group.first_seen, ts)
        if ts >= group.last_seen:
            group.last_seen = ts
            group.last_pid = pid

        proc = group.processes.get(pid)
        if proc is None:
            proc = ProcessInfo(pid, name, ts, ts)
            group.processes[pid] = proc
        elif name != "unknown" and (proc.process_name == "unknown" or ts >= proc.last_seen):
            proc.process_name = name

        proc.first_seen = min(proc.first_seen, ts)
        proc.last_seen = max(proc.last_seen, ts)
        proc.event_count += 1
        if op == "WRITE":
            proc.write_count += 1
        elif op == "RENAME":
            proc.rename_count += 1
        elif op == "DELETE":
            proc.delete_count += 1

    # Trả bản sao để bên hiển thị không sửa bộ đếm đang chạy.
    def get_group(self, gid: int) -> GroupInfo | None:
        group = self._groups.get(gid)
        if group is None:
            return None
        return replace(group, processes={pid: replace(p) for pid, p in group.processes.items()})

    def get_processes(self, gid: int) -> list[ProcessInfo]:
        group = self._groups.get(gid)
        return [replace(p) for p in group.processes.values()] if group else []

    def get_process(self, gid: int, pid: int) -> ProcessInfo | None:
        group = self._groups.get(gid)
        proc = group.processes.get(pid) if group else None
        return replace(proc) if proc else None

    def remove_group(self, gid: int) -> None:
        self._groups.pop(gid, None)

    def reset(self) -> None:
        self._groups.clear()
