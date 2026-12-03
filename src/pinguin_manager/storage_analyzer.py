"""Fast logical storage analyzer, drive overview, and safe trash helper."""

from __future__ import annotations

import gc
import heapq
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

import psutil

from .models import DriveInfo, ScanResult, StorageCategory, StorageNode

_VIRTUAL_FS = {
    "autofs",
    "bpf",
    "cgroup",
    "cgroup2",
    "configfs",
    "debugfs",
    "devpts",
    "devtmpfs",
    "efivarfs",
    "fuse.portal",
    "fusectl",
    "hugetlbfs",
    "mqueue",
    "nsfs",
    "overlay",
    "proc",
    "pstore",
    "ramfs",
    "rpc_pipefs",
    "securityfs",
    "selinuxfs",
    "squashfs",
    "sysfs",
    "tmpfs",
    "tracefs",
}

_SKIP_ABSOLUTE_DIRS = {"/proc", "/sys", "/dev", "/run"}

_MEDIA_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".raw", ".svg", ".bmp", ".tiff",
    ".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".wmv", ".m4v",
    ".mp3", ".flac", ".wav", ".ogg", ".opus", ".aac", ".m4a",
}

_CATEGORY_META = [
    ("games", "applications-games-symbolic", "#8b5cf6"),
    ("downloads", "folder-download-symbolic", "#0ea5e9"),
    ("media", "folder-videos-symbolic", "#ec4899"),
    ("documents", "folder-documents-symbolic", "#10b981"),
    ("containers", "utilities-terminal-symbolic", "#f59e0b"),
    ("caches", "edit-clear-all-symbolic", "#6366f1"),
    ("trash", "user-trash-symbolic", "#ef4444"),
    ("system", "drive-harddisk-symbolic", "#64748b"),
]

# Keep at most this many direct file nodes per folder in memory during global scans
# (folders with more files load full file listings on demand when opened in Explorer).
_MAX_CACHED_FILES_PER_DIR = 5
_PRUNE_SUBTREE_DEPTH = 4
_PRUNE_SUBTREE_BYTES = 256 * 1024


def list_drives() -> List[DriveInfo]:
    """Return user-relevant mounted drives and partitions (Windows 'This PC' style)."""
    drives: List[DriveInfo] = []
    seen_mounts: Set[str] = set()

    for part in psutil.disk_partitions(all=False):
        if part.fstype.lower() in _VIRTUAL_FS:
            continue
        mp = part.mountpoint
        if mp in seen_mounts:
            continue
        if mp.startswith(("/snap/", "/boot/efi", "/var/lib/docker/", "/var/lib/containers/")):
            continue
        try:
            usage = psutil.disk_usage(mp)
        except (PermissionError, OSError):
            continue
        if usage.total <= 0:
            continue

        seen_mounts.add(mp)
        is_removable = mp.startswith(("/run/media/", "/media/", "/mnt/"))
        if mp == "/":
            label = "System (/)"
        elif mp == "/home":
            label = "Home (/home)"
        else:
            label = Path(mp).name or mp

        drives.append(
            DriveInfo(
                device=part.device,
                mountpoint=mp,
                fstype=part.fstype,
                label=label,
                total_bytes=int(usage.total),
                used_bytes=int(usage.used),
                free_bytes=int(usage.free),
                percent=float(usage.percent),
                is_removable=is_removable,
            )
        )

    drives.sort(key=lambda d: (0 if d.mountpoint == "/" else 1 if d.mountpoint == "/home" else 2, d.mountpoint))
    return drives


def _classify_path(path: Path, is_dir: bool) -> str:
    """Assign a logical storage category key to a directory or file path."""
    parts = [p.lower() for p in path.parts]
    joined = "/".join(parts)
    name = path.name.lower()

    if ".local/share/trash" in joined or "/trash/" in joined or name == "trash":
        return "trash"
    if (
        "steam" in parts
        or "lutris" in parts
        or "heroic" in parts
        or "bottles" in parts
        or ".var/app" in joined
        or "applications" in parts
        or "flatpak" in parts
    ):
        return "games"
    if (
        "containers" in parts
        or "docker" in parts
        or "podman" in parts
        or "virtualbox vms" in parts
        or "libvirt" in parts
        or "node_modules" in parts
        or name in {".venv", "venv", "target"}
    ):
        return "containers"
    if (
        ".cache" in parts
        or name in {"cache", "cacheddata", "code cache", ".npm", ".cargo", ".gradle", ".m2"}
    ):
        return "caches"
    if "downloads" in parts:
        return "downloads"
    if (
        any(m in parts for m in ("bilder", "pictures", "videos", "musik", "music"))
        or (not is_dir and path.suffix.lower() in _MEDIA_EXTS)
    ):
        return "media"
    if any(d in parts for d in ("dokumente", "documents", "projects", "schreibtisch", "desktop")):
        return "documents"
    return "system"


def _compute_largest_folders(root: StorageNode, limit: int = 80) -> List[StorageNode]:
    """Return significant largest folders ranked descending, collapsing wrapper chains."""
    candidates: List[StorageNode] = []
    min_threshold = max(1024 * 1024, int(root.size_bytes * 0.002)) if root.size_bytes > 10 * 1024 * 1024 else 0

    def walk(node: StorageNode) -> None:
        if not node.is_dir:
            return
        if node is not root and node.size_bytes >= min_threshold:
            dir_children = [c for c in node.children if c.is_dir]
            is_wrapper = (
                len(dir_children) > 0
                and node.size_bytes > 0
                and (dir_children[0].size_bytes / node.size_bytes) >= 0.85
            )
            if not is_wrapper:
                candidates.append(node)
        for child in node.children:
            if child.is_dir:
                walk(child)

    walk(root)
    candidates.sort(key=lambda n: n.size_bytes, reverse=True)
    return candidates[:limit]


def load_direct_files_for_node(node: StorageNode) -> List[StorageNode]:
    """Return full direct children (existing subdirs + fresh direct files) when browsing a truncated dir."""
    if not node.is_dir or not node.truncated_files:
        return node.children
    existing_dirs = {str(c.path): c for c in node.children if c.is_dir}
    loaded: List[StorageNode] = []
    try:
        with os.scandir(node.path) as it:
            for entry in it:
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if entry.path in existing_dirs:
                            loaded.append(existing_dirs[entry.path])
                        else:
                            # Shallow scan for previously pruned small subdir
                            sub = scan_directory(entry.path).root
                            sub.parent = node
                            loaded.append(sub)
                    elif entry.is_file(follow_symlinks=False):
                        st = entry.stat(follow_symlinks=False)
                        loaded.append(
                            StorageNode(
                                name=entry.name,
                                path=Path(entry.path),
                                size_bytes=int(st.st_size),
                                is_dir=False,
                                file_count=1,
                                mtime=float(st.st_mtime),
                                parent=node,
                            )
                        )
                except OSError:
                    continue
    except OSError:
        return node.children
    loaded.sort(key=lambda c: c.size_bytes, reverse=True)
    return loaded


def scan_directory(
    root_path: Path | str,
    cancel_event: Optional[threading.Event] = None,
    progress_cb: Optional[Callable[[Path, int, int, int], None]] = None,
    stay_on_filesystem: bool = True,
    max_top_files: int = 80,
) -> ScanResult:
    """Recursively scan `root_path` with low memory footprint."""
    start = time.monotonic()
    root_resolved = Path(root_path).resolve()
    root_stat = os.lstat(root_resolved)
    root_dev = root_stat.st_dev

    seen_inodes: Set[Tuple[int, int]] = set()
    file_heap: List[Tuple[int, str, StorageNode]] = []
    buckets: Dict[str, List[object]] = {key: [0, 0, []] for key, _, _ in _CATEGORY_META}
    counters = {"files": 0, "dirs": 0, "bytes": 0, "skipped": 0}
    last_report = [start]

    def _record_bucket(cat: str, size_b: int, count_inc: int, sample_path: Path) -> None:
        entry = buckets[cat]
        entry[0] = int(entry[0]) + size_b
        entry[1] = int(entry[1]) + count_inc
        samples: List[Path] = entry[2]  # type: ignore[assignment]
        if len(samples) < 5 and size_b > 0:
            samples.append(sample_path)

    def _scan_dir(
        dir_path: Path,
        parent: Optional[StorageNode],
        inherited_cat: Optional[str],
        depth: int,
    ) -> StorageNode:
        node = StorageNode(
            name=dir_path.name or str(dir_path),
            path=dir_path,
            size_bytes=0,
            is_dir=True,
            parent=parent,
        )
        if cancel_event and cancel_event.is_set():
            return node

        # Determine category inheritance for this directory
        dir_cat = inherited_cat
        if parent is not None and (dir_cat is None or dir_cat == "system"):
            detected = _classify_path(dir_path, True)
            if detected != "system" or dir_cat is None:
                dir_cat = detected

        # Subtree buckets (trash, caches, containers, games, downloads) attribute directly
        subtree_locked = (
            parent is not None
            and dir_cat in {"trash", "caches", "containers", "games", "downloads"}
        )

        counters["dirs"] += 1
        subdirs: List[StorageNode] = []
        # Min-heap of up to _MAX_CACHED_FILES_PER_DIR largest direct files in this directory
        local_files_heap: List[Tuple[int, str, str, float]] = []
        direct_file_count = 0
        total_size = 0
        total_files = 0
        total_dirs = 0

        try:
            with os.scandir(dir_path) as it:
                for entry in it:
                    if cancel_event and cancel_event.is_set():
                        break
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        counters["skipped"] += 1
                        continue

                    if entry.is_symlink():
                        continue

                    entry_path = Path(entry.path)
                    if entry.is_dir(follow_symlinks=False):
                        if str(entry_path) in _SKIP_ABSOLUTE_DIRS:
                            continue
                        if stay_on_filesystem and st.st_dev != root_dev:
                            continue
                        child = _scan_dir(
                            entry_path,
                            node,
                            dir_cat if (subtree_locked or dir_cat != "system") else None,
                            depth + 1,
                        )
                        subdirs.append(child)
                        total_size += child.size_bytes
                        total_files += child.file_count
                        total_dirs += 1 + child.dir_count
                    elif entry.is_file(follow_symlinks=False):
                        inode_key = (st.st_dev, st.st_ino)
                        if st.st_nlink > 1:
                            if inode_key in seen_inodes:
                                continue
                            seen_inodes.add(inode_key)

                        fsize = int(st.st_size)
                        total_size += fsize
                        total_files += 1
                        direct_file_count += 1
                        counters["files"] += 1
                        counters["bytes"] += fsize

                        if not subtree_locked:
                            fcat = dir_cat if (dir_cat and dir_cat != "system") else _classify_path(entry_path, False)
                            _record_bucket(fcat, fsize, 1, entry_path)

                        # Track top N global largest files
                        if fsize > 0:
                            if len(file_heap) < max_top_files:
                                fnode = StorageNode(
                                    name=entry.name,
                                    path=entry_path,
                                    size_bytes=fsize,
                                    is_dir=False,
                                    file_count=1,
                                    mtime=float(st.st_mtime),
                                    parent=node,
                                )
                                heapq.heappush(file_heap, (fsize, entry.path, fnode))
                            elif fsize > file_heap[0][0]:
                                fnode = StorageNode(
                                    name=entry.name,
                                    path=entry_path,
                                    size_bytes=fsize,
                                    is_dir=False,
                                    file_count=1,
                                    mtime=float(st.st_mtime),
                                    parent=node,
                                )
                                heapq.heapreplace(file_heap, (fsize, entry.path, fnode))

                        # Keep only top _MAX_CACHED_FILES_PER_DIR lightweight tuples per dir
                        fitem = (fsize, entry.name, entry.path, float(st.st_mtime))
                        if len(local_files_heap) < _MAX_CACHED_FILES_PER_DIR:
                            heapq.heappush(local_files_heap, fitem)
                        elif fsize > local_files_heap[0][0]:
                            heapq.heapreplace(local_files_heap, fitem)
        except OSError:
            counters["skipped"] += 1

        # Prune deep tiny subtrees (<256 KB at depth >= 4) from memory; loaded on demand if opened
        pruned_deep = depth >= _PRUNE_SUBTREE_DEPTH and total_size < _PRUNE_SUBTREE_BYTES
        if pruned_deep:
            node.children = []
            node.truncated_files = total_files > 0 or total_dirs > 0
        else:
            children: List[StorageNode] = subdirs
            for fsize, fname, fpath_str, fmtime in local_files_heap:
                children.append(
                    StorageNode(
                        name=fname,
                        path=Path(fpath_str),
                        size_bytes=fsize,
                        is_dir=False,
                        file_count=1,
                        mtime=fmtime,
                        parent=node,
                    )
                )
            children.sort(key=lambda c: c.size_bytes, reverse=True)
            node.children = children
            node.truncated_files = direct_file_count > _MAX_CACHED_FILES_PER_DIR

        node.size_bytes = total_size
        node.file_count = total_files
        node.dir_count = total_dirs

        # Record subtree-locked category once at the boundary where subtree lock begins
        if subtree_locked and (inherited_cat != dir_cat):
            _record_bucket(dir_cat, total_size, max(1, total_files), dir_path)  # type: ignore[arg-type]

        now = time.monotonic()
        if progress_cb and (now - last_report[0]) >= 0.12:
            last_report[0] = now
            progress_cb(dir_path, counters["files"], counters["dirs"], counters["bytes"])

        return node

    root_node = _scan_dir(root_resolved, None, None, 0)
    duration = max(0.01, time.monotonic() - start)
    cancelled = bool(cancel_event and cancel_event.is_set())

    largest_files = [item[2] for item in sorted(file_heap, key=lambda x: x[0], reverse=True)]
    largest_folders = _compute_largest_folders(root_node)

    categories: List[StorageCategory] = []
    for key, icon, color in _CATEGORY_META:
        size_val, count_val, samples = buckets[key]
        if int(size_val) > 0:
            categories.append(
                StorageCategory(
                    key=key,
                    icon_name=icon,
                    color_hex=color,
                    size_bytes=int(size_val),
                    item_count=int(count_val),
                    sample_paths=list(samples),  # type: ignore[arg-type]
                )
            )
    categories.sort(key=lambda c: c.size_bytes, reverse=True)

    seen_inodes.clear()
    gc.collect()

    return ScanResult(
        root=root_node,
        total_bytes=root_node.size_bytes,
        total_files=root_node.file_count,
        total_dirs=root_node.dir_count,
        duration_seconds=duration,
        largest_folders=largest_folders,
        largest_files=largest_files,
        categories=categories,
        skipped_paths=counters["skipped"],
        cancelled=cancelled,
    )


def open_in_file_manager(path: Path | str) -> Tuple[bool, str]:
    """Open `path` (or its parent directory if file) in the user's file manager."""
    target = Path(path)
    open_target = target if target.is_dir() else target.parent
    if not open_target.exists():
        return False, f"Path does not exist: {open_target}"
    try:
        subprocess.Popen(
            ["xdg-open", str(open_target)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, ""
    except OSError as exc:
        return False, str(exc)


def move_to_trash(path: Path | str) -> Tuple[bool, str]:
    """Safely move a file or directory to Trash via `gio trash`."""
    target = Path(path)
    if not target.exists():
        return False, f"Path does not exist: {target}"
    try:
        res = subprocess.run(
            ["gio", "trash", str(target)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res.returncode == 0:
            return True, ""
        return False, res.stderr.strip() or f"gio trash exited with {res.returncode}"
    except OSError as exc:
        return False, str(exc)
