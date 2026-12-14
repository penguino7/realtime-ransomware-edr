import ntpath
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from math import isfinite
from typing import Any

from .PipeClient import IO_OPERATIONS, OPERATIONS, PipeClient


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
    parent_pid: int = 0
    image_path: str = ""
    status: str = "OBSERVED"
    exit_time: float | None = None


@dataclass(slots=True)
class GroupInfo:
    gid: int
    first_seen: float
    last_seen: float
    last_pid: int
    event_count: int = 0
    processes: dict[int, ProcessInfo] = field(default_factory=dict)
    previous_processes: list[ProcessInfo] = field(default_factory=list)
    exit_time: float | None = None

    @property
    def active_pids(self) -> set[int]:
        return {pid for pid, proc in self.processes.items() if proc.status == "ACTIVE"}

    @property
    def active_count(self) -> int:
        return len(self.active_pids)

    @property
    def status(self) -> str:
        if self.exit_time is not None:
            return "EXITED"
        if self.active_pids:
            return "ACTIVE"
        if any(p.status == "OBSERVED" for p in self.processes.values()):
            return "OBSERVED"
        return "WAITING_GROUP_EXIT"

    def _process_for_io(self, pid: int, ts: float) -> ProcessInfo | None:
        proc = self.processes.get(pid)
        if proc is None or ts >= proc.first_seen:
            return proc
        # Timestamp I/O được ghi trước khi hoàn tất, PID có thể đã được cấp lại.
        for previous in reversed(self.previous_processes):
            if previous.pid == pid and previous.exit_time is not None and ts <= previous.exit_time:
                proc = previous
                if ts >= previous.first_seen:
                    break
        return proc


def _parse_id(value: Any, field_name: str, *, allow_zero: bool = False) -> int:
    if isinstance(value, str) and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 <= value <= 0xFFFFFFFF or (not value and not allow_zero):
        raise ValueError(f"{field_name} không hợp lệ.")
    return value


class ProcessTracker:
    def __init__(self) -> None:
        self._groups: dict[int, GroupInfo] = {}

    def stream_io(self, client: PipeClient) -> Iterator[dict]:
        # Cập nhật theo thứ tự trên pipe, chỉ chuyển I/O sang WindowManager.
        self.reset()
        for event in client.stream(on_disconnect=self.reset):
            io = self.track_event(event)
            if event["operation"] == "GROUP_EXIT":
                self.remove_group(int(event["gid"]))
            if io is not None:
                yield io

    def track_event(self, event: dict) -> dict | None:
        proc = self._track(event)
        if proc is None:
            return None
        if proc.image_path and event.get("process_name") != proc.process_name:
            return {**event, "process_name": proc.process_name}
        return event

    def update(self, event: Mapping[str, Any]) -> bool:
        # True khi bản ghi là I/O của nhóm chưa kết thúc.
        return self._track(event) is not None

    def _track(self, event: Mapping[str, Any]) -> ProcessInfo | None:
        gid = _parse_id(event.get("gid"), "gid")
        op = event.get("operation")
        if op not in OPERATIONS.values():
            raise ValueError(f"Sự kiện không hợp lệ: {op}")
        pid = _parse_id(event.get("pid"), "pid", allow_zero=op == "GROUP_EXIT")
        if op == "GROUP_EXIT" and pid != 0:
            raise ValueError("GROUP_EXIT yêu cầu PID bằng 0.")
        parent = 0
        if op == "PROCESS_CREATE":
            parent = _parse_id(event.get("parent_pid", 0), "parent_pid", allow_zero=True)
        try:
            ts = float(event["timestamp_sec"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Thiếu hoặc sai timestamp_sec.") from exc
        if not isfinite(ts):
            raise ValueError("timestamp_sec phải là số hữu hạn.")
        group = self._groups.get(gid)
        if group is not None and group.exit_time is not None:
            return None

        if op == "GROUP_EXIT":
            if group is not None:
                group.exit_time = ts
                group.last_seen = max(group.last_seen, ts)
                for proc in group.processes.values():
                    # Nếu thiếu PROCESS_EXIT thì chưa biết chính xác giờ thoát PID.
                    proc.status = "EXITED"
            return None

        if group is None:
            group = GroupInfo(gid, ts, ts, pid)
            self._groups[gid] = group

        group.first_seen = min(group.first_seen, ts)
        if ts >= group.last_seen:
            group.last_seen = ts
            group.last_pid = pid

        name = str(event.get("process_name") or "").strip() or "unknown"
        if op in IO_OPERATIONS.values():
            proc = group._process_for_io(pid, ts)
        else:
            proc = group.processes.get(pid)
        if proc and op == "PROCESS_CREATE" and proc.status == "EXITED":
            if proc.exit_time is not None and ts < proc.exit_time:
                return None
            # Windows có thể cấp lại cùng PID trong một GID.
            group.previous_processes.append(proc)
            proc = None

        if proc is None:
            proc = ProcessInfo(pid, name, ts, ts)
            group.processes[pid] = proc

        proc.first_seen = min(proc.first_seen, ts)
        proc.last_seen = max(proc.last_seen, ts)
        if op == "PROCESS_CREATE":
            proc.parent_pid = parent
            proc.image_path = str(event.get("image_path") or "")
            proc.process_name = ntpath.basename(proc.image_path) or name
            proc.status = "ACTIVE"
            return None
        if op == "PROCESS_EXIT":
            if proc.exit_time is None:
                proc.exit_time = ts
            proc.status = "EXITED"
            return None

        # I/O về muộn vẫn được tính, không đổi PID đã thoát thành ACTIVE.
        if not proc.image_path and name != "unknown" and proc.status != "EXITED":
            if proc.process_name == "unknown" or ts >= proc.last_seen:
                proc.process_name = name
        group.event_count += 1
        proc.event_count += 1
        if op == "WRITE":
            proc.write_count += 1
        elif op == "RENAME":
            proc.rename_count += 1
        elif op == "DELETE":
            proc.delete_count += 1
        return proc

    # Trả bản sao để bên hiển thị không sửa bộ đếm đang chạy.
    def get_group(self, gid: int) -> GroupInfo | None:
        group = self._groups.get(gid)
        if group is None:
            return None
        return replace(
            group,
            processes={pid: replace(p) for pid, p in group.processes.items()},
            previous_processes=[replace(p) for p in group.previous_processes],
        )

    def get_processes(self, gid: int) -> list[ProcessInfo]:
        group = self._groups.get(gid)
        if group is None:
            return []
        return [replace(p) for p in (*group.previous_processes, *group.processes.values())]

    def get_process(self, gid: int, pid: int) -> ProcessInfo | None:
        group = self._groups.get(gid)
        proc = group.processes.get(pid) if group else None
        return replace(proc) if proc else None

    def remove_group(self, gid: int) -> None:
        self._groups.pop(gid, None)

    def reset(self) -> None:
        self._groups.clear()
