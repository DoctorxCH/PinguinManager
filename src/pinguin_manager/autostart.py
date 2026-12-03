"""XDG autostart entry reader and non-destructive user toggle helper."""

from __future__ import annotations

import configparser
from pathlib import Path
from typing import Dict, List, Tuple

from .models import AutostartEntry

USER_AUTOSTART_DIR = Path.home() / ".config" / "autostart"
SYSTEM_AUTOSTART_DIRS = [
    Path("/etc/xdg/autostart"),
]


def _parse_desktop_file(path: Path, is_system: bool) -> AutostartEntry | None:
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read(path, encoding="utf-8")
    except Exception:
        return None
    if not cp.has_section("Desktop Entry"):
        return None
    sec = cp["Desktop Entry"]
    name = sec.get("Name", path.stem)
    comment = sec.get("Comment", "")
    exec_cmd = sec.get("Exec", "")
    icon_name = sec.get("Icon", "application-x-executable")
    hidden = sec.get("Hidden", "false").strip().lower() == "true"
    no_display = sec.get("NoDisplay", "false").strip().lower() == "true"
    if no_display and not exec_cmd:
        return None
    return AutostartEntry(
        desktop_id=path.name,
        name=name,
        comment=comment,
        exec_cmd=exec_cmd,
        icon_name=icon_name,
        enabled=not hidden,
        source_path=path,
        is_system_wide=is_system,
    )


def list_autostart_entries(
    user_dir: Path | None = None,
    system_dirs: List[Path] | None = None,
) -> List[AutostartEntry]:
    """List merged XDG autostart entries (user overrides system)."""
    u_dir = user_dir or USER_AUTOSTART_DIR
    s_dirs = system_dirs if system_dirs is not None else SYSTEM_AUTOSTART_DIRS

    by_id: Dict[str, AutostartEntry] = {}

    for s_dir in s_dirs:
        if not s_dir.is_dir():
            continue
        for desktop_file in sorted(s_dir.glob("*.desktop")):
            entry = _parse_desktop_file(desktop_file, is_system=True)
            if entry is not None:
                by_id[entry.desktop_id] = entry

    if u_dir.is_dir():
        for desktop_file in sorted(u_dir.glob("*.desktop")):
            entry = _parse_desktop_file(desktop_file, is_system=False)
            if entry is not None:
                # Preserve system_wide flag if overriding a system entry
                if entry.desktop_id in by_id and by_id[entry.desktop_id].is_system_wide:
                    entry.is_system_wide = True
                by_id[entry.desktop_id] = entry

    return sorted(by_id.values(), key=lambda e: e.name.lower())


def set_autostart_enabled(
    entry: AutostartEntry,
    enabled: bool,
    user_dir: Path | None = None,
) -> Tuple[bool, str]:
    """Enable or disable an autostart entry by updating/creating its user `.desktop` file."""
    u_dir = user_dir or USER_AUTOSTART_DIR
    try:
        u_dir.mkdir(parents=True, exist_ok=True)
        target_file = u_dir / entry.desktop_id
        source_file = target_file if target_file.exists() else entry.source_path

        lines = source_file.read_text(encoding="utf-8", errors="ignore").splitlines()
        out_lines: List[str] = []
        in_desktop_entry = False
        replaced_hidden = False

        for line in lines:
            stripped = line.strip()
            if stripped.startswith("["):
                if in_desktop_entry and not replaced_hidden:
                    out_lines.append(f"Hidden={'false' if enabled else 'true'}")
                    replaced_hidden = True
                in_desktop_entry = stripped == "[Desktop Entry]"
                out_lines.append(line)
                continue

            if in_desktop_entry and stripped.startswith("Hidden="):
                out_lines.append(f"Hidden={'false' if enabled else 'true'}")
                replaced_hidden = True
            else:
                out_lines.append(line)

        if in_desktop_entry and not replaced_hidden:
            out_lines.append(f"Hidden={'false' if enabled else 'true'}")

        target_file.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
        entry.enabled = enabled
        return True, ""
    except OSError as exc:
        return False, str(exc)
