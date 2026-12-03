"""Linux system acceleration, health telemetry, and smart cleanup backend."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple


@dataclass
class ZramStats:
    """ZRAM swap compression telemetry."""

    active: bool
    orig_bytes: int = 0
    compr_bytes: int = 0
    mem_used_bytes: int = 0
    disksize_bytes: int = 0

    @property
    def ratio(self) -> float:
        if self.compr_bytes <= 0:
            return 1.0
        return self.orig_bytes / self.compr_bytes

    @property
    def saved_bytes(self) -> int:
        return max(0, self.orig_bytes - self.mem_used_bytes)


@dataclass
class BootStats:
    """Boot timing summary from `systemd-analyze`."""

    total_time: str = "—"
    userspace_time: str = "—"
    kernel_time: str = "—"
    top_blame: List[Tuple[str, str]] = field(default_factory=list)


@dataclass
class PowerProfileState:
    """Current power/tuning profile and CPU scaling governor."""

    backend: str  # "tuned", "powerprofilesctl", or ""
    active_profile: str
    available_profiles: List[str]
    cpu_governor: str


@dataclass
class CleanupItem:
    """Selectable cleanup target with exact scanned byte size."""

    key: str
    icon_name: str
    size_bytes: int
    needs_root: bool
    default_checked: bool
    detail: str = ""


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _clear_dir_contents(path: Path) -> int:
    """Delete files/subdirs inside `path` without removing `path` itself. Returns freed bytes."""
    if not path.is_dir():
        return 0
    freed = 0
    try:
        with os.scandir(path) as it:
            for entry in it:
                p = Path(entry.path)
                try:
                    if entry.is_symlink() or entry.is_file(follow_symlinks=False):
                        sz = entry.stat(follow_symlinks=False).st_size
                        p.unlink(missing_ok=True)
                        freed += sz
                    elif entry.is_dir(follow_symlinks=False):
                        sz = _dir_size(p)
                        shutil.rmtree(p, ignore_errors=True)
                        if not p.exists():
                            freed += sz
                except OSError:
                    continue
    except OSError:
        pass
    return freed


def read_zram_stats() -> ZramStats:
    """Read Linux ZRAM swap compression statistics from sysfs."""
    zram_root = Path("/sys/block")
    if not zram_root.is_dir():
        return ZramStats(active=False)

    orig_total = 0
    compr_total = 0
    mem_total = 0
    disk_total = 0
    found = False

    for dev in sorted(zram_root.glob("zram[0-9]*")):
        mm_stat = dev / "mm_stat"
        disksize = dev / "disksize"
        if not mm_stat.is_file():
            continue
        try:
            parts = mm_stat.read_text(encoding="utf-8").strip().split()
            ds = int(disksize.read_text(encoding="utf-8").strip()) if disksize.is_file() else 0
            if len(parts) >= 3 and ds > 0:
                found = True
                orig_total += int(parts[0])
                compr_total += int(parts[1])
                mem_total += int(parts[2])
                disk_total += ds
        except (OSError, ValueError):
            continue

    return ZramStats(
        active=found,
        orig_bytes=orig_total,
        compr_bytes=compr_total,
        mem_used_bytes=mem_total,
        disksize_bytes=disk_total,
    )


def read_boot_stats() -> BootStats:
    """Collect startup duration and slowest services via `systemd-analyze`."""
    stats = BootStats()
    if not shutil.which("systemd-analyze"):
        return stats

    try:
        res = subprocess.run(
            ["systemd-analyze", "time"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout:
            line = res.stdout.splitlines()[0]
            # Example: "... = 38.859s"
            if "=" in line:
                stats.total_time = line.rsplit("=", 1)[1].strip()
            for part in line.split("+"):
                p = part.strip()
                if "(kernel)" in p:
                    stats.kernel_time = p.split()[0]
                elif "(userspace)" in p:
                    stats.userspace_time = p.split()[0]
    except (OSError, subprocess.SubprocessError):
        pass

    try:
        res_b = subprocess.run(
            ["systemd-analyze", "blame", "--no-pager"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res_b.returncode == 0 and res_b.stdout:
            for line in res_b.stdout.splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                parts = stripped.split(None, 1)
                if len(parts) == 2:
                    dur, unit = parts
                    if unit.endswith(".service"):
                        stats.top_blame.append((dur, unit))
                if len(stats.top_blame) >= 6:
                    break
    except (OSError, subprocess.SubprocessError):
        pass

    return stats


def get_power_state() -> PowerProfileState:
    """Detect active tuning/power profile and CPU governor."""
    gov_path = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
    governor = ""
    if gov_path.is_file():
        try:
            governor = gov_path.read_text(encoding="utf-8").strip()
        except OSError:
            pass

    if shutil.which("tuned-adm"):
        active = ""
        avail: List[str] = []
        try:
            r1 = subprocess.run(["tuned-adm", "active"], capture_output=True, text=True, timeout=3)
            if r1.returncode == 0 and ":" in r1.stdout:
                active = r1.stdout.split(":", 1)[1].strip()
            r2 = subprocess.run(["tuned-adm", "list"], capture_output=True, text=True, timeout=3)
            if r2.returncode == 0:
                for line in r2.stdout.splitlines():
                    if line.startswith("- "):
                        prof = line[2:].split(" - ", 1)[0].strip()
                        avail.append(prof)
        except (OSError, subprocess.SubprocessError):
            pass
        return PowerProfileState(
            backend="tuned",
            active_profile=active,
            available_profiles=avail,
            cpu_governor=governor,
        )

    if shutil.which("powerprofilesctl"):
        active = ""
        try:
            r1 = subprocess.run(["powerprofilesctl", "get"], capture_output=True, text=True, timeout=3)
            if r1.returncode == 0:
                active = r1.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
        return PowerProfileState(
            backend="powerprofilesctl",
            active_profile=active,
            available_profiles=["power-saver", "balanced", "performance"],
            cpu_governor=governor,
        )

    return PowerProfileState(backend="", active_profile="", available_profiles=[], cpu_governor=governor)


def set_power_profile(profile: str) -> Tuple[bool, str]:
    """Switch the active Linux power/tuning profile."""
    if shutil.which("tuned-adm"):
        try:
            res = subprocess.run(["tuned-adm", "profile", profile], capture_output=True, text=True, timeout=10)
            if res.returncode == 0:
                return True, ""
            return False, res.stderr.strip() or res.stdout.strip()
        except (OSError, subprocess.SubprocessError) as exc:
            return False, str(exc)

    if shutil.which("powerprofilesctl"):
        try:
            res = subprocess.run(["powerprofilesctl", "set", profile], capture_output=True, text=True, timeout=10)
            if res.returncode == 0:
                return True, ""
            return False, res.stderr.strip() or res.stdout.strip()
        except (OSError, subprocess.SubprocessError) as exc:
            return False, str(exc)

    return False, "No power profile daemon available"


def count_failed_user_units() -> int:
    """Return count of failed systemd --user units."""
    try:
        res = subprocess.run(
            ["systemctl", "--user", "--failed", "--no-legend", "--plain"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode == 0:
            return len([ln for ln in res.stdout.splitlines() if ln.strip()])
    except (OSError, subprocess.SubprocessError):
        pass
    return 0


def reset_failed_user_units() -> bool:
    """Reset failed systemd --user units."""
    try:
        res = subprocess.run(["systemctl", "--user", "reset-failed"], capture_output=True, timeout=4)
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _browser_and_dev_cache_dirs() -> List[Path]:
    """Return safe, regenerable user cache directories."""
    home = Path.home()
    candidates = [
        home / ".cache" / "thumbnails",
        home / ".cache" / "mesa_shader_cache",
        home / ".cache" / "mesa_shader_cache_db",
        home / ".cache" / "google-chrome",
        home / ".cache" / "chromium",
        home / ".cache" / "microsoft-edge",
        home / ".cache" / "mozilla",
        home / ".cache" / "pip" / "http-v2",
        home / ".cache" / "pip" / "wheels",
        home / ".cache" / "yarn",
        home / ".npm" / "_cacache",
    ]
    return [p for p in candidates if p.is_dir()]


def _flatpak_cache_dirs() -> List[Path]:
    var_app = Path.home() / ".var" / "app"
    if not var_app.is_dir():
        return []
    return [p for p in var_app.glob("*/cache") if p.is_dir()]


def _package_cache_dir() -> Optional[Path]:
    for p in (Path("/var/cache/libdnf5"), Path("/var/cache/dnf"), Path("/var/cache/apt/archives")):
        if p.is_dir():
            return p
    return None


def scan_cleanup_items() -> List[CleanupItem]:
    """Scan safe Linux cleanup buckets and calculate reclaimable sizes."""
    home = Path.home()
    items: List[CleanupItem] = []

    # 1. Flatpak app caches (~/.var/app/*/cache)
    fp_caches = _flatpak_cache_dirs()
    fp_size = sum(_dir_size(d) for d in fp_caches)
    items.append(
        CleanupItem(
            key="flatpak_cache",
            icon_name="web-browser-symbolic",
            size_bytes=fp_size,
            needs_root=False,
            default_checked=True,
            detail=f"{len(fp_caches)} App-Caches (~/.var/app/*/cache)",
        )
    )

    # 2. Thumbnails & browser/shader caches
    safe_dirs = _browser_and_dev_cache_dirs()
    safe_size = sum(_dir_size(d) for d in safe_dirs)
    items.append(
        CleanupItem(
            key="user_caches",
            icon_name="edit-clear-all-symbolic",
            size_bytes=safe_size,
            needs_root=False,
            default_checked=True,
            detail="~/.cache/thumbnails, Browser- & Shader-Caches",
        )
    )

    # 3. Trash (~/.local/share/Trash)
    trash_size = _dir_size(home / ".local" / "share" / "Trash")
    items.append(
        CleanupItem(
            key="trash",
            icon_name="user-trash-symbolic",
            size_bytes=trash_size,
            needs_root=False,
            default_checked=False,
            detail="~/.local/share/Trash",
        )
    )

    # 4. Systemd journal logs (/var/log/journal)
    journal_dir = Path("/var/log/journal")
    journal_size = _dir_size(journal_dir)
    reclaimable_journal = max(0, journal_size - 150 * 1024 * 1024)
    if journal_dir.is_dir():
        items.append(
            CleanupItem(
                key="journal",
                icon_name="text-x-generic-symbolic",
                size_bytes=reclaimable_journal,
                needs_root=True,
                default_checked=reclaimable_journal > 50 * 1024 * 1024,
                detail="/var/log/journal (auf 150 MB begrenzen)",
            )
        )

    # 5. Package manager cache (dnf / apt)
    pkg_dir = _package_cache_dir()
    if pkg_dir is not None:
        items.append(
            CleanupItem(
                key="pkg_cache",
                icon_name="package-x-generic-symbolic",
                size_bytes=_dir_size(pkg_dir),
                needs_root=True,
                default_checked=False,
                detail=str(pkg_dir),
            )
        )

    return items


def execute_cleanup(
    selected_keys: List[str],
    run_fstrim: bool = False,
    drop_page_cache: bool = False,
    remove_unused_flatpaks: bool = False,
) -> Tuple[int, List[str]]:
    """Execute selected cleanup & optimization tasks. Returns (freed_bytes, log_messages)."""
    freed = 0
    logs: List[str] = []
    keys = set(selected_keys)

    if "flatpak_cache" in keys:
        f = sum(_clear_dir_contents(d) for d in _flatpak_cache_dirs())
        freed += f
        logs.append(f"Flatpak-Caches: {f} B")

    if "user_caches" in keys:
        f = sum(_clear_dir_contents(d) for d in _browser_and_dev_cache_dirs())
        freed += f
        logs.append(f"Benutzer-Caches: {f} B")

    if "trash" in keys:
        trash_sz = _dir_size(Path.home() / ".local" / "share" / "Trash")
        try:
            subprocess.run(["gio", "trash", "--empty"], check=False, timeout=20)
            freed += trash_sz
            logs.append(f"Papierkorb geleert: {trash_sz} B")
        except OSError as exc:
            logs.append(f"Papierkorb-Fehler: {exc}")

    if remove_unused_flatpaks and shutil.which("flatpak"):
        try:
            res = subprocess.run(
                ["flatpak", "uninstall", "--unused", "-y"],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if res.returncode == 0:
                logs.append("Ungenutzte Flatpak-Runtimes geprüft/entfernt.")
        except (OSError, subprocess.SubprocessError) as exc:
            logs.append(f"Flatpak-Fehler: {exc}")

    # Batch privileged commands into a single pkexec call
    root_cmds: List[str] = []
    est_root_freed = 0
    if "journal" in keys:
        j_before = _dir_size(Path("/var/log/journal"))
        est_root_freed += max(0, j_before - 150 * 1024 * 1024)
        root_cmds.append("journalctl --vacuum-size=150M")

    if "pkg_cache" in keys:
        pkg_dir = _package_cache_dir()
        if pkg_dir is not None:
            est_root_freed += _dir_size(pkg_dir)
        if shutil.which("dnf"):
            root_cmds.append("dnf clean all")
        elif shutil.which("apt-get"):
            root_cmds.append("apt-get clean")

    if run_fstrim and shutil.which("fstrim"):
        root_cmds.append("fstrim -av")

    if drop_page_cache:
        root_cmds.append("sync && sysctl -w vm.drop_caches=3")

    if root_cmds and shutil.which("pkexec"):
        combined = " && ".join(root_cmds)
        try:
            res = subprocess.run(
                ["pkexec", "sh", "-c", combined],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if res.returncode == 0:
                freed += est_root_freed
                logs.append("System-Optimierung (Admin) erfolgreich ausgeführt.")
            else:
                logs.append(res.stderr.strip() or "Admin-Optimierung abgebrochen.")
        except (OSError, subprocess.SubprocessError) as exc:
            logs.append(f"pkexec-Fehler: {exc}")

    return freed, logs


def run_quick_boost() -> Tuple[int, int, str]:
    """Run safe, password-free instant boost (clean user caches + reset failed scopes).

    Returns (freed_bytes, reset_failed_count, summary_note).
    """
    freed = 0
    freed += sum(_clear_dir_contents(d) for d in _flatpak_cache_dirs())
    freed += sum(_clear_dir_contents(d) for d in _browser_and_dev_cache_dirs())

    failed_before = count_failed_user_units()
    reset_ok = reset_failed_user_units() if failed_before > 0 else False
    reset_cnt = failed_before if reset_ok else 0

    return freed, reset_cnt, "OK"
