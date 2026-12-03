"""Tests for StorageAnalyzer directory scanning, wrapper collapsing, and categories."""

import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pinguin_manager.storage_analyzer import list_drives, scan_directory


class TestStorageAnalyzer(unittest.TestCase):
    def test_list_drives_returns_root(self) -> None:
        drives = list_drives()
        mounts = {d.mountpoint for d in drives}
        self.assertIn("/", mounts)

    def test_scan_directory_hierarchy_and_categories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Wrapper chain: Games/Steam/steamapps/common/{GameA, GameB}
            common = root / "Games" / "Steam" / "steamapps" / "common"
            (common / "GameA").mkdir(parents=True)
            (common / "GameB").mkdir(parents=True)
            (common / "GameA" / "pak01.bin").write_bytes(b"a" * 60000)
            (common / "GameB" / "pak02.bin").write_bytes(b"b" * 30000)

            dl = root / "Downloads"
            dl.mkdir()
            (dl / "installer.iso").write_bytes(b"c" * 20000)

            cache = root / ".cache"
            cache.mkdir()
            (cache / "blob.dat").write_bytes(b"d" * 5000)

            res = scan_directory(root)
            self.assertFalse(res.cancelled)
            self.assertEqual(res.total_bytes, 115000)
            self.assertEqual(res.total_files, 4)

            # Largest file must be pak01.bin
            self.assertEqual(res.largest_files[0].name, "pak01.bin")
            self.assertEqual(res.largest_files[0].size_bytes, 60000)

            # Wrapper folders Games -> Steam -> steamapps should be collapsed in favor of common/GameA/GameB
            ranked_names = [n.name for n in res.largest_folders]
            self.assertIn("common", ranked_names)
            self.assertNotIn("Games", ranked_names)
            self.assertNotIn("Steam", ranked_names)

            # Categories sum exactly to total_bytes (no double counting)
            cat_sum = sum(c.size_bytes for c in res.categories)
            self.assertEqual(cat_sum, res.total_bytes)
            cat_keys = {c.key for c in res.categories}
            self.assertTrue({"games", "downloads", "caches"}.issubset(cat_keys))

    def test_scan_cancellation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "file.bin").write_bytes(b"x" * 1024)
            ev = threading.Event()
            ev.set()
            res = scan_directory(root, cancel_event=ev)
            self.assertTrue(res.cancelled)


if __name__ == "__main__":
    unittest.main()
