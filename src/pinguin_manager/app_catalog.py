"""Desktop application discovery and running process-to-app attribution."""

from __future__ import annotations

import configparser
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

_APP_DIRS = [
    Path.home() / ".local" / "share" / "applications",
    Path.home() / ".local" / "share" / "flatpak" / "exports" / "share" / "applications",
    Path("/var/lib/flatpak/exports/share/applications"),
    Path("/usr/local/share/applications"),
    Path("/usr/share/applications"),
]

_GENERIC_BINS = {
    "bash",
    "sh",
    "zsh",
    "fish",
    "dash",
    "env",
    "python",
    "python3",
    "node",
    "java",
    "bwrap",
    "xdg-dbus-proxy",
    "electron",
    "wine",
    "wine64",
    "wineserver",
    "start",
    "cmd",
    "gio",
    "gtk4-launch",
}

_FLATPAK_SCOPE_RE = re.compile(r"app-flatpak-([A-Za-z0-9_.\-\\]+?)-\d+\.scope")
_GNOME_SCOPE_RE = re.compile(r"app-(?:gnome|kde)-([A-Za-z0-9_.\-\\]+?)-\d+\.scope")

_STEAM_BINS = {
    "steam",
    "steamwebhelper",
    "steam.sh",
    "steamerrorreporter",
    "steam-runtime-launcher-service",
    "srt-logger",
    "srt-bwrap",
    "srt-client-container",
    "pv-adverb",
    "reaper",
}

_WELL_KNOWN_BIN_TO_APP_ID = {
    "steamwebhelper": "steam",
    "steam": "steam",
    "chrome": "com.google.Chrome",
    "google-chrome": "com.google.Chrome",
    "chrome_crashpad_handler": "com.google.Chrome",
    "msedge": "microsoft-edge-stable",
    "microsoft-edge": "microsoft-edge-stable",
    "firefox": "org.mozilla.firefox",
    "firefox-bin": "org.mozilla.firefox",
    "thunderbird": "net.thunderbird.Thunderbird",
    "code": "com.visualstudio.code",
    "obsidian": "obsidian",
    "antigravity": "antigravity-ide",
    "studio": "android-studio",
    "anydesk": "com.anydesk.Anydesk",
    "rustdesk": "com.rustdesk.RustDesk",
    "losslesscut": "no.mifi.losslesscut",
    "pinguin-manager": "io.github.doctorxch.PinguinManager",
    "pinguin-installer": "io.github.doctorxch.PinguinInstaller",
}


@dataclass
class DesktopAppInfo:
    """Metadata parsed from a `.desktop` launcher."""

    app_id: str
    name: str
    icon: str
    exec_bins: Set[str] = field(default_factory=set)
    wm_class: str = ""
    hidden: bool = False


def _unescape_systemd_name(raw: str) -> str:
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), raw)


def _extract_exec_bins(exec_line: str) -> Set[str]:
    bins: Set[str] = set()
    if not exec_line:
        return bins
    tokens = exec_line.replace('"', "").replace("'", "").split()
    for tok in tokens:
        if tok in {"env", "flatpak", "run", "nohup"} or "=" in tok or tok.startswith("%") or tok.startswith("-"):
            continue
        base = Path(tok).name.lower()
        if base and base not in _GENERIC_BINS:
            bins.add(base)
        break
    return bins


def parse_cgroup_scope(pid: int) -> Tuple[str, str]:
    """Read `/proc/<pid>/cgroup` and return (scope_unit, extracted_app_id)."""
    cg_path = Path(f"/proc/{pid}/cgroup")
    try:
        content = cg_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return "", ""

    for line in content.splitlines():
        m_fp = _FLATPAK_SCOPE_RE.search(line)
        if m_fp:
            unit = m_fp.group(0)
            app_id = _unescape_systemd_name(m_fp.group(1))
            return unit, app_id
        m_gn = _GNOME_SCOPE_RE.search(line)
        if m_gn:
            unit = m_gn.group(0)
            app_id = _unescape_systemd_name(m_gn.group(1))
            return unit, app_id
    return "", ""


class AppCatalog:
    """Indexes installed `.desktop` files and attributes running processes to apps."""

    def __init__(self, app_dirs: Optional[List[Path]] = None) -> None:
        self._app_dirs = app_dirs or _APP_DIRS
        self._by_id: Dict[str, DesktopAppInfo] = {}
        self._by_id_lower: Dict[str, DesktopAppInfo] = {}
        self._by_bin: Dict[str, DesktopAppInfo] = {}
        self._by_wm: Dict[str, DesktopAppInfo] = {}
        self._by_folder_lower: Dict[str, DesktopAppInfo] = {}
        self.reload()

    def reload(self) -> None:
        self._by_id.clear()
        self._by_id_lower.clear()
        self._by_bin.clear()
        self._by_wm.clear()
        self._by_folder_lower.clear()

        # Iterate in reverse priority so higher-priority dirs (user local) win
        for directory in reversed(self._app_dirs):
            if not directory.is_dir():
                continue
            for desktop_file in sorted(directory.glob("*.desktop")):
                info = self._parse_desktop(desktop_file)
                if info is None:
                    continue
                if info.hidden:
                    self._by_id.pop(info.app_id, None)
                    self._by_id_lower.pop(info.app_id.lower(), None)
                    continue
                self._by_id[info.app_id] = info
                self._by_id_lower[info.app_id.lower()] = info
                for b in info.exec_bins:
                    self._by_bin[b] = info
                if info.wm_class:
                    self._by_wm[info.wm_class.lower()] = info
                self._by_folder_lower[info.name.lower()] = info

    @staticmethod
    def _parse_desktop(path: Path) -> Optional[DesktopAppInfo]:
        cp = configparser.ConfigParser(interpolation=None)
        try:
            cp.read(path, encoding="utf-8")
        except Exception:
            return None
        if not cp.has_section("Desktop Entry"):
            return None
        sec = cp["Desktop Entry"]
        if sec.get("Type", "Application") != "Application":
            return None
        hidden = (
            sec.get("Hidden", "false").strip().lower() == "true"
            or sec.get("NoDisplay", "false").strip().lower() == "true"
        )
        name = sec.get("Name", path.stem).strip()
        icon = sec.get("Icon", "").strip()
        exec_line = sec.get("Exec", "").strip()
        wm_class = sec.get("StartupWMClass", "").strip()
        return DesktopAppInfo(
            app_id=path.stem,
            name=name,
            icon=icon,
            exec_bins=_extract_exec_bins(exec_line),
            wm_class=wm_class,
            hidden=hidden,
        )

    def _lookup_id(self, app_id: str) -> Optional[DesktopAppInfo]:
        if not app_id:
            return None
        return self._by_id.get(app_id) or self._by_id_lower.get(app_id.lower())

    def resolve_process(
        self,
        pid: int,
        name: str,
        exe: str,
        cmdline: str,
        scope_unit: str = "",
        scope_app_id: str = "",
    ) -> Tuple[str, str, str, bool]:
        """Return (app_id, app_name, app_icon, is_gui_app) for a running process."""
        low_name = name.lower()
        low_cmd = cmdline.lower()
        low_exe = exe.lower()

        # 1. Steam detection (handles bash steam.sh, pv-adverb, srt-bwrap, steamwebhelper, etc.)
        if (
            scope_app_id.lower() == "steam"
            or low_name in _STEAM_BINS
            or "/.local/share/steam/" in low_cmd
            or "/steamrt" in low_cmd
            or "/pressure-vessel/" in low_cmd
            or "steamwebhelper" in low_cmd
        ):
            steam_info = self._lookup_id("steam")
            return (
                "steam",
                steam_info.name if steam_info else "Steam",
                (steam_info.icon if steam_info and steam_info.icon else "steam"),
                True,
            )

        # 2. Pinguin suite python modules
        if "pinguin_manager" in low_cmd:
            info = self._lookup_id("io.github.doctorxch.PinguinManager")
            return (
                "io.github.doctorxch.PinguinManager",
                info.name if info else "PinguinManager",
                info.icon if info else "io.github.doctorxch.PinguinManager",
                True,
            )
        if "pinguin_installer" in low_cmd:
            info = self._lookup_id("io.github.doctorxch.PinguinInstaller")
            return (
                "io.github.doctorxch.PinguinInstaller",
                info.name if info else "PinguinInstaller",
                info.icon if info else "io.github.doctorxch.PinguinInstaller",
                True,
            )

        # 3. ~/Applications/<AppName>/... (PinguinInstaller Wine & Linux apps)
        apps_dir = str(Path.home() / "Applications").lower() + os.sep
        for source in (low_exe, low_cmd):
            if apps_dir in source:
                after = source.split(apps_dir, 1)[1]
                folder = after.split(os.sep, 1)[0].split(" ", 1)[0]
                # Handle folder names with spaces when inside cmdline
                apps_root = Path.home() / "Applications"
                if apps_root.is_dir():
                    for child in apps_root.iterdir():
                        if child.is_dir() and f"{apps_dir}{child.name.lower()}{os.sep}" in source:
                            folder = child.name.lower()
                            break
                matched = self._by_folder_lower.get(folder) or self._lookup_id(folder)
                if matched:
                    return (matched.app_id, matched.name, matched.icon, True)

        # 4. Systemd cgroup scope (Flatpak / GNOME app launch)
        if scope_app_id:
            info = self._lookup_id(scope_app_id)
            if info:
                return (info.app_id, info.name, info.icon, True)
            # Clean fallback from scope_app_id
            pretty = scope_app_id.split(".")[-1].replace("-", " ").title()
            return (scope_app_id, pretty, scope_app_id, True)

        # 5. Well-known helper/binary names (browsers, Electron, IDEs)
        exe_base = Path(exe).name.lower() if exe else low_name
        for candidate in (low_name, exe_base):
            mapped_id = _WELL_KNOWN_BIN_TO_APP_ID.get(candidate)
            if mapped_id:
                info = self._lookup_id(mapped_id)
                if info:
                    return (info.app_id, info.name, info.icon, True)

        if "firefox" in low_exe or ("/firefox" in low_cmd and low_name in {"web content", "isolated web co", "socket process", "privileged cont", "rdd process", "utility process"}):
            info = self._lookup_id("org.mozilla.firefox") or self._lookup_id("firefox")
            if info:
                return (info.app_id, info.name, info.icon, True)
            return ("firefox", "Firefox", "firefox", True)

        if "android-studio" in low_cmd:
            info = self._lookup_id("android-studio")
            if info:
                return (info.app_id, info.name, info.icon, True)

        if "/antigravity" in low_cmd:
            info = self._lookup_id("antigravity-ide") or self._lookup_id("antigravity")
            if info:
                return (info.app_id, info.name, info.icon, True)

        if "/obsidian" in low_cmd or "obsidian.appimage" in low_cmd:
            info = self._lookup_id("obsidian")
            if info:
                return (info.app_id, info.name, info.icon, True)

        # 6. Direct match against `.desktop` Exec binaries
        for candidate in (exe_base, low_name):
            if candidate and candidate not in _GENERIC_BINS:
                info = self._by_bin.get(candidate) or self._by_wm.get(candidate)
                if info:
                    return (info.app_id, info.name, info.icon, True)

        return ("", name, "", False)
