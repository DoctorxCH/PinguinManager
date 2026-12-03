"""Real-time system performance, process monitoring, and process control."""

from __future__ import annotations

import os
import platform
import signal
import subprocess
import time
from collections import deque
from pathlib import Path
from typing import Deque, Dict, List, Optional, Set, Tuple

import psutil

from .app_catalog import AppCatalog, parse_cgroup_scope
from .models import (
    DiskIOStats,
    GPUInfo,
    NetIOStats,
    PerfSnapshot,
    ProcessInfo,
    SystemSummary,
)

HISTORY_LENGTH = 60

_IGNORED_DISK_PREFIXES = ("loop", "ram", "zram", "dm-", "sr")
_IGNORED_NET_PREFIXES = ("lo",)


def _read_first_line(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return ""


def _detect_cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        try:
            for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.lower().startswith("model name"):
                    _, _, value = line.partition(":")
                    if value.strip():
                        return value.strip()
        except Exception:
            pass
    return platform.processor() or platform.machine()


def _detect_os_name() -> str:
    os_release = Path("/etc/os-release")
    if os_release.is_file():
        try:
            for line in os_release.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
        except Exception:
            pass
    return f"{platform.system()} {platform.release()}"


def get_system_summary() -> SystemSummary:
    """Return static hardware and OS summary."""
    vm = psutil.virtual_memory()
    return SystemSummary(
        hostname=platform.node() or "linux",
        os_name=_detect_os_name(),
        kernel=platform.release(),
        architecture=platform.machine(),
        desktop_env=os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "Linux Desktop",
        session_type=os.environ.get("XDG_SESSION_TYPE", "unknown"),
        cpu_model=_detect_cpu_model(),
        mem_total_bytes=int(vm.total),
        python_version=platform.python_version(),
    )


def _detect_gpu_sysfs() -> Optional[GPUInfo]:
    """Read lightweight GPU telemetry from Linux DRM sysfs when exposed by driver."""
    drm_dir = Path("/sys/class/drm")
    if not drm_dir.is_dir():
        return None
    for card in sorted(drm_dir.glob("card[0-9]")):
        dev = card / "device"
        if not dev.is_dir():
            continue
        vendor_id = _read_first_line(dev / "vendor").lower()
        vendor_map = {
            "0x1002": "AMD",
            "0x8086": "Intel",
            "0x10de": "NVIDIA",
        }
        vendor = vendor_map.get(vendor_id, "GPU")
        busy_str = _read_first_line(dev / "gpu_busy_percent")
        vram_used_str = _read_first_line(dev / "mem_info_vram_used")
        vram_total_str = _read_first_line(dev / "mem_info_vram_total")
        if not busy_str and not vram_total_str:
            continue
        busy = float(busy_str) if busy_str.isdigit() else None
        vram_used = int(vram_used_str) if vram_used_str.isdigit() else None
        vram_total = int(vram_total_str) if vram_total_str.isdigit() else None
        temp: Optional[float] = None
        for hwmon in (dev / "hwmon").glob("hwmon*/temp1_input"):
            raw = _read_first_line(hwmon)
            if raw.isdigit():
                temp = int(raw) / 1000.0
                break
        name = f"{vendor} Graphics ({card.name})"
        return GPUInfo(
            name=name,
            vendor=vendor,
            busy_percent=busy,
            vram_used_bytes=vram_used,
            vram_total_bytes=vram_total,
            temp_celsius=temp,
        )
    return None


class SystemMonitor:
    """Stateful collector for processes and 60-tick performance history."""

    def __init__(self, history_len: int = HISTORY_LENGTH) -> None:
        self.history_len = history_len
        self._app_catalog = AppCatalog()
        self._proc_cache: Dict[int, psutil.Process] = {}
        self._proc_io_prev: Dict[int, Tuple[float, int, int]] = {}

        self._last_disk_sample: Optional[Tuple[float, Dict[str, Tuple[int, int]]]] = None
        self._last_net_sample: Optional[Tuple[float, Dict[str, Tuple[int, int]]]] = None

        self.cpu_history: Deque[float] = deque([0.0] * history_len, maxlen=history_len)
        self.mem_history: Deque[float] = deque([0.0] * history_len, maxlen=history_len)
        self.disk_read_history: Deque[float] = deque([0.0] * history_len, maxlen=history_len)
        self.disk_write_history: Deque[float] = deque([0.0] * history_len, maxlen=history_len)
        self.net_recv_history: Deque[float] = deque([0.0] * history_len, maxlen=history_len)
        self.net_sent_history: Deque[float] = deque([0.0] * history_len, maxlen=history_len)
        self.gpu_history: Deque[float] = deque([0.0] * history_len, maxlen=history_len)

        # Prime psutil CPU counters so the first real sample is immediately meaningful
        psutil.cpu_percent(interval=None)
        psutil.cpu_percent(interval=None, percpu=True)
        self._prime_processes()

    def _prime_processes(self) -> None:
        for proc in psutil.process_iter(["pid"]):
            try:
                proc.cpu_percent(interval=None)
                self._proc_cache[proc.pid] = proc
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

    def sample_performance(self) -> PerfSnapshot:
        """Collect a performance tick and append values to rolling history."""
        now = time.monotonic()

        cpu_total = float(psutil.cpu_percent(interval=None))
        cpu_cores = [float(x) for x in psutil.cpu_percent(interval=None, percpu=True)]
        freq = psutil.cpu_freq()
        freq_cur = float(freq.current) if freq else 0.0
        freq_max = float(freq.max) if freq and freq.max else freq_cur
        phys_cores = psutil.cpu_count(logical=False) or len(cpu_cores) or 1
        log_cores = psutil.cpu_count(logical=True) or len(cpu_cores) or 1
        try:
            load_avg = os.getloadavg()
        except OSError:
            load_avg = (0.0, 0.0, 0.0)

        pids = psutil.pids()
        proc_count = len(pids)
        thread_count = 0
        # Estimate thread count cheaply from /proc/stat or cached procs
        for proc in list(self._proc_cache.values()):
            try:
                thread_count += proc.num_threads()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if thread_count == 0:
            thread_count = proc_count

        uptime = max(0.0, time.time() - psutil.boot_time())

        vm = psutil.virtual_memory()
        swap = psutil.swap_memory()
        cached = int(getattr(vm, "cached", 0))
        buffers = int(getattr(vm, "buffers", 0))

        # Disk I/O rates
        disks, total_disk_read, total_disk_write = self._sample_disks(now)
        # Network I/O rates
        networks, total_net_recv, total_net_sent = self._sample_networks(now)

        gpu = _detect_gpu_sysfs()

        self.cpu_history.append(cpu_total)
        self.mem_history.append(float(vm.percent))
        self.disk_read_history.append(total_disk_read)
        self.disk_write_history.append(total_disk_write)
        self.net_recv_history.append(total_net_recv)
        self.net_sent_history.append(total_net_sent)
        if gpu and gpu.busy_percent is not None:
            self.gpu_history.append(gpu.busy_percent)

        return PerfSnapshot(
            timestamp=now,
            cpu_total_percent=cpu_total,
            cpu_per_core=cpu_cores,
            cpu_freq_mhz=freq_cur,
            cpu_freq_max_mhz=freq_max,
            cpu_cores_physical=phys_cores,
            cpu_cores_logical=log_cores,
            load_avg=load_avg,
            process_count=proc_count,
            thread_count=thread_count,
            uptime_seconds=uptime,
            mem_total=int(vm.total),
            mem_used=int(vm.used),
            mem_available=int(vm.available),
            mem_cached=cached,
            mem_buffers=buffers,
            mem_percent=float(vm.percent),
            swap_total=int(swap.total),
            swap_used=int(swap.used),
            swap_percent=float(swap.percent),
            disk_read_rate=total_disk_read,
            disk_write_rate=total_disk_write,
            disks=disks,
            net_recv_rate=total_net_recv,
            net_sent_rate=total_net_sent,
            networks=networks,
            gpu=gpu,
        )

    def _sample_disks(self, now: float) -> Tuple[List[DiskIOStats], float, float]:
        raw_counters = psutil.disk_io_counters(perdisk=True) or {}
        filtered: Dict[str, Tuple[int, int]] = {}
        for name, counters in raw_counters.items():
            if name.startswith(_IGNORED_DISK_PREFIXES):
                continue
            # Prefer whole disks over partitions when partitions exist (e.g. nvme0n1 vs nvme0n1p1)
            filtered[name] = (int(counters.read_bytes), int(counters.write_bytes))

        # Keep whole-device names when both whole disk and partition appear
        whole_names = set(filtered.keys())
        physical: Dict[str, Tuple[int, int]] = {}
        for name, vals in filtered.items():
            is_partition = any(
                other != name and name.startswith(other) and name[len(other):].lstrip("p").isdigit()
                for other in whole_names
            )
            if not is_partition:
                physical[name] = vals
        if not physical:
            physical = filtered

        stats: List[DiskIOStats] = []
        total_read_rate = 0.0
        total_write_rate = 0.0

        prev_ts, prev_map = self._last_disk_sample if self._last_disk_sample else (now, {})
        dt = max(0.1, now - prev_ts)

        for name, (r_bytes, w_bytes) in sorted(physical.items()):
            if name in prev_map:
                pr, pw = prev_map[name]
                r_rate = max(0.0, (r_bytes - pr) / dt)
                w_rate = max(0.0, (w_bytes - pw) / dt)
            else:
                r_rate = 0.0
                w_rate = 0.0
            total_read_rate += r_rate
            total_write_rate += w_rate
            stats.append(
                DiskIOStats(
                    name=name,
                    read_bytes_per_sec=r_rate,
                    write_bytes_per_sec=w_rate,
                    total_read_bytes=r_bytes,
                    total_write_bytes=w_bytes,
                )
            )

        self._last_disk_sample = (now, physical)
        return stats, total_read_rate, total_write_rate

    def _sample_networks(self, now: float) -> Tuple[List[NetIOStats], float, float]:
        raw = psutil.net_io_counters(pernic=True) or {}
        addrs = psutil.net_if_addrs() or {}
        if_stats = psutil.net_if_stats() or {}

        current_map: Dict[str, Tuple[int, int]] = {}
        for name, c in raw.items():
            if name.startswith(_IGNORED_NET_PREFIXES):
                continue
            current_map[name] = (int(c.bytes_recv), int(c.bytes_sent))

        prev_ts, prev_map = self._last_net_sample if self._last_net_sample else (now, {})
        dt = max(0.1, now - prev_ts)

        stats: List[NetIOStats] = []
        total_recv_rate = 0.0
        total_sent_rate = 0.0

        for name, (recv_b, sent_b) in sorted(current_map.items()):
            if name in prev_map:
                pr, ps = prev_map[name]
                r_rate = max(0.0, (recv_b - pr) / dt)
                s_rate = max(0.0, (sent_b - ps) / dt)
            else:
                r_rate = 0.0
                s_rate = 0.0

            is_up = bool(if_stats[name].isup) if name in if_stats else True
            ipv4 = ""
            for addr in addrs.get(name, []):
                if getattr(addr.family, "name", "") == "AF_INET":
                    ipv4 = addr.address
                    break

            if is_up or recv_b > 0 or sent_b > 0:
                total_recv_rate += r_rate
                total_sent_rate += s_rate
                stats.append(
                    NetIOStats(
                        name=name,
                        recv_bytes_per_sec=r_rate,
                        sent_bytes_per_sec=s_rate,
                        total_recv_bytes=recv_b,
                        total_sent_bytes=sent_b,
                        ipv4=ipv4,
                        is_up=is_up,
                    )
                )

        self._last_net_sample = (now, current_map)
        return stats, total_recv_rate, total_sent_rate

    def sample_processes(self) -> List[ProcessInfo]:
        """Collect current process list with normalized CPU% and memory usage."""
        now = time.monotonic()
        num_cpus = psutil.cpu_count(logical=True) or 1
        alive_pids = set()
        results: List[ProcessInfo] = []

        for pid in psutil.pids():
            alive_pids.add(pid)
            proc = self._proc_cache.get(pid)
            is_new = False
            if proc is None:
                try:
                    proc = psutil.Process(pid)
                    self._proc_cache[pid] = proc
                    is_new = True
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue

            try:
                with proc.oneshot():
                    name = proc.name()
                    ppid = proc.ppid()
                    status = proc.status()
                    username = proc.username()
                    mem_info = proc.memory_info()
                    mem_pct = proc.memory_percent()
                    num_threads = proc.num_threads()
                    create_time = proc.create_time()
                    raw_cpu = proc.cpu_percent(interval=None)
                    cpu_pct = 0.0 if is_new else min(100.0, raw_cpu / num_cpus)
                    try:
                        exe = proc.exe()
                    except (psutil.AccessDenied, psutil.ZombieProcess):
                        exe = ""
                    try:
                        cmdline_list = proc.cmdline()
                        cmdline = " ".join(cmdline_list) if cmdline_list else name
                    except (psutil.AccessDenied, psutil.ZombieProcess):
                        cmdline = name

                    io_read_rate = 0.0
                    io_write_rate = 0.0
                    try:
                        io = proc.io_counters()
                        r_b = int(io.read_bytes)
                        w_b = int(io.write_bytes)
                        prev = self._proc_io_prev.get(pid)
                        if prev is not None:
                            pts, pr, pw = prev
                            dt = max(0.1, now - pts)
                            io_read_rate = max(0.0, (r_b - pr) / dt)
                            io_write_rate = max(0.0, (w_b - pw) / dt)
                        self._proc_io_prev[pid] = (now, r_b, w_b)
                    except (psutil.AccessDenied, psutil.ZombieProcess, AttributeError):
                        pass

                scope_unit, scope_app_id = parse_cgroup_scope(pid)
                app_id, app_name, app_icon, is_gui_app = self._app_catalog.resolve_process(
                    pid=pid,
                    name=name,
                    exe=exe,
                    cmdline=cmdline,
                    scope_unit=scope_unit,
                    scope_app_id=scope_app_id,
                )

                results.append(
                    ProcessInfo(
                        pid=pid,
                        ppid=ppid,
                        name=name,
                        exe=exe,
                        cmdline=cmdline,
                        username=username,
                        status=status,
                        cpu_percent=float(cpu_pct),
                        memory_bytes=int(mem_info.rss),
                        memory_percent=float(mem_pct),
                        num_threads=int(num_threads),
                        io_read_rate=io_read_rate,
                        io_write_rate=io_write_rate,
                        create_time=float(create_time),
                        app_id=app_id,
                        app_name=app_name,
                        app_icon=app_icon,
                        is_gui_app=is_gui_app,
                        systemd_scope=scope_unit,
                    )
                )
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

        # Prune terminated PIDs
        for stale in set(self._proc_cache.keys()) - alive_pids:
            self._proc_cache.pop(stale, None)
            self._proc_io_prev.pop(stale, None)

        return results


def terminate_process(pid: int, force: bool = False) -> Tuple[bool, str]:
    """Send SIGTERM or SIGKILL to a single process. Returns (success, status_key)."""
    try:
        proc = psutil.Process(pid)
        if force:
            proc.kill()
        else:
            proc.terminate()
        return True, "ok"
    except psutil.NoSuchProcess:
        return False, "missing"
    except psutil.AccessDenied:
        return False, "denied"
    except OSError as exc:
        if exc.errno in (1, 13):  # EPERM / EACCES
            return False, "denied"
        return False, "error"


def terminate_process_tree(pid: int, force: bool = False) -> Tuple[int, str]:
    """Terminate a process and all its child processes. Returns (killed_count, status_key)."""
    try:
        parent = psutil.Process(pid)
        targets = parent.children(recursive=True)
        targets.append(parent)
    except psutil.NoSuchProcess:
        return 0, "missing"
    except psutil.AccessDenied:
        return 0, "denied"

    sig = signal.SIGKILL if force else signal.SIGTERM
    count = 0
    denied = False
    for proc in targets:
        try:
            proc.send_signal(sig)
            count += 1
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            denied = True
    if count == 0 and denied:
        return 0, "denied"
    return count, "ok"


def terminate_app_group(
    pids: List[int],
    scopes: Optional[List[str]] = None,
    force: bool = False,
) -> Tuple[int, str]:
    """Terminate all processes in an app group, including supervisors and systemd scopes.

    Terminating systemd user scopes (`app-gnome-*` / `app-flatpak-*`) and outer
    supervisors first prevents multi-process apps like Steam or Chrome from
    respawning helper processes.
    """
    sig = signal.SIGKILL if force else signal.SIGTERM
    sig_name = "SIGKILL" if force else "SIGTERM"
    killed = 0
    denied = False

    # 1. Signal systemd user scopes atomically (kills supervisors & helpers together)
    unique_scopes = sorted({s for s in (scopes or []) if s})
    for scope in unique_scopes:
        try:
            res = subprocess.run(
                ["systemctl", "--user", "kill", f"--signal={sig_name}", scope],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if res.returncode == 0:
                killed += 1
        except (OSError, subprocess.SubprocessError):
            pass

    # 2. Also collect all processes + descendants, ordering parents/supervisors FIRST
    pid_set: Set[int] = set(pids)
    all_procs: Dict[int, psutil.Process] = {}
    for pid in pids:
        try:
            proc = psutil.Process(pid)
            all_procs[pid] = proc
            for child in proc.children(recursive=True):
                all_procs[child.pid] = child
                pid_set.add(child.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    # Order roots/parents before children so supervisors die before helpers can respawn
    ordered_pids = sorted(
        all_procs.keys(),
        key=lambda p: (0 if all_procs[p].ppid() not in pid_set else 1, p),
    )

    for pid in ordered_pids:
        try:
            all_procs[pid].send_signal(sig)
            killed += 1
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            denied = True

    if killed == 0 and denied:
        return 0, "denied"
    if killed == 0:
        return 0, "missing"
    return killed, "ok"
