"""Human-friendly formatting helpers for bytes, transfer rates, and durations."""

from __future__ import annotations


def format_bytes(num_bytes: int | float, decimals: int = 1) -> str:
    """Format byte counts using binary IEC-style units labeled KB/MB/GB/TB (Windows style)."""
    value = float(max(0, num_bytes))
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    idx = 0
    while value >= 1024.0 and idx < len(units) - 1:
        value /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(value)} B"
    if value >= 100:
        return f"{value:.0f} {units[idx]}"
    if value >= 10:
        return f"{value:.{min(decimals, 1)}f} {units[idx]}"
    return f"{value:.{decimals}f} {units[idx]}"


def format_rate(bytes_per_sec: float) -> str:
    """Format throughput in bytes/sec as e.g. '12.4 MB/s'."""
    if bytes_per_sec < 1024:
        return f"{int(max(0.0, bytes_per_sec))} B/s"
    return f"{format_bytes(bytes_per_sec, decimals=1)}/s"


def format_uptime(seconds: float) -> str:
    """Format uptime as Windows Task Manager style 'D:HH:MM:SS' or 'HH:MM:SS'."""
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}:{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"
