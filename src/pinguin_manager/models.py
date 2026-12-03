"""Data models for PinguinManager."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class ProcessInfo:
    """Snapshot of a single running OS process."""

    pid: int
    ppid: int
    name: str
    exe: str
    cmdline: str
    username: str
    status: str
    cpu_percent: float
    memory_bytes: int
    memory_percent: float
    num_threads: int
    io_read_rate: float = 0.0
    io_write_rate: float = 0.0
    create_time: float = 0.0
    children_count: int = 0
    app_id: str = ""
    app_name: str = ""
    app_icon: str = ""
    is_gui_app: bool = False
    systemd_scope: str = ""

    @property
    def is_system_process(self) -> bool:
        """Return True if process belongs to root or a system account."""
        return self.username in {"root", "systemd-journal", "dbus", "polkitd", "avahi"}


@dataclass
class DiskIOStats:
    """Throughput stats for a physical disk or partition."""

    name: str
    read_bytes_per_sec: float
    write_bytes_per_sec: float
    total_read_bytes: int
    total_write_bytes: int


@dataclass
class NetIOStats:
    """Throughput stats for a network interface."""

    name: str
    recv_bytes_per_sec: float
    sent_bytes_per_sec: float
    total_recv_bytes: int
    total_sent_bytes: int
    ipv4: str = ""
    is_up: bool = True


@dataclass
class GPUInfo:
    """Basic GPU telemetry when available."""

    name: str
    vendor: str
    busy_percent: Optional[float] = None
    vram_used_bytes: Optional[int] = None
    vram_total_bytes: Optional[int] = None
    temp_celsius: Optional[float] = None


@dataclass
class PerfSnapshot:
    """Single-tick system performance snapshot."""

    timestamp: float
    cpu_total_percent: float
    cpu_per_core: List[float]
    cpu_freq_mhz: float
    cpu_freq_max_mhz: float
    cpu_cores_physical: int
    cpu_cores_logical: int
    load_avg: tuple[float, float, float]
    process_count: int
    thread_count: int
    uptime_seconds: float

    mem_total: int
    mem_used: int
    mem_available: int
    mem_cached: int
    mem_buffers: int
    mem_percent: float
    swap_total: int
    swap_used: int
    swap_percent: float

    disk_read_rate: float
    disk_write_rate: float
    net_recv_rate: float
    net_sent_rate: float
    disks: List[DiskIOStats] = field(default_factory=list)
    networks: List[NetIOStats] = field(default_factory=list)
    gpu: Optional[GPUInfo] = None


@dataclass
class DriveInfo:
    """Mounted filesystem / drive information (Windows 'Dieser PC' style)."""

    device: str
    mountpoint: str
    fstype: str
    label: str
    total_bytes: int
    used_bytes: int
    free_bytes: int
    percent: float
    is_removable: bool = False


@dataclass(slots=True)
class StorageNode:
    """Node in the scanned directory tree."""

    name: str
    path: Path
    size_bytes: int
    is_dir: bool
    file_count: int = 0
    dir_count: int = 0
    mtime: float = 0.0
    children: List[StorageNode] = field(default_factory=list)
    parent: Optional[StorageNode] = field(default=None, repr=False)
    category: str = ""
    truncated_files: bool = False

    @property
    def percent_of_parent(self) -> float:
        if self.parent is None or self.parent.size_bytes <= 0:
            return 100.0
        return min(100.0, (self.size_bytes / self.parent.size_bytes) * 100.0)


@dataclass
class StorageCategory:
    """Logical storage usage bucket (Downloads, Caches, Games, Media, Trash, etc.)."""

    key: str
    icon_name: str
    color_hex: str
    size_bytes: int
    item_count: int
    sample_paths: List[Path] = field(default_factory=list)


@dataclass
class ScanResult:
    """Completed directory analysis result."""

    root: StorageNode
    total_bytes: int
    total_files: int
    total_dirs: int
    duration_seconds: float
    largest_folders: List[StorageNode] = field(default_factory=list)
    largest_files: List[StorageNode] = field(default_factory=list)
    categories: List[StorageCategory] = field(default_factory=list)
    skipped_paths: int = 0
    cancelled: bool = False


@dataclass
class AutostartEntry:
    """Desktop autostart entry."""

    desktop_id: str
    name: str
    comment: str
    exec_cmd: str
    icon_name: str
    enabled: bool
    source_path: Path
    is_system_wide: bool


@dataclass
class SystemSummary:
    """Static / slow-changing system specification summary."""

    hostname: str
    os_name: str
    kernel: str
    architecture: str
    desktop_env: str
    session_type: str
    cpu_model: str
    mem_total_bytes: int
    python_version: str
