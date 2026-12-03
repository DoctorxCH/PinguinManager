"""Tests for optimizer (ZRAM, boot stats, power profile, safe cache cleanup)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pinguin_manager.optimizer import (
    _clear_dir_contents,
    get_power_state,
    read_boot_stats,
    read_zram_stats,
    scan_cleanup_items,
)


class TestOptimizer(unittest.TestCase):
    def test_clear_dir_contents_keeps_parent_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "sub"
            sub.mkdir()
            (sub / "a.bin").write_bytes(b"x" * 2048)
            (root / "b.bin").write_bytes(b"y" * 1024)

            freed = _clear_dir_contents(root)
            self.assertEqual(freed, 3072)
            self.assertTrue(root.is_dir())
            self.assertEqual(list(root.iterdir()), [])

    def test_system_telemetry_readers(self) -> None:
        zram = read_zram_stats()
        self.assertIsInstance(zram.active, bool)
        power = get_power_state()
        self.assertIsInstance(power.available_profiles, list)
        boot = read_boot_stats()
        self.assertTrue(boot.total_time)
        items = scan_cleanup_items()
        self.assertGreaterEqual(len(items), 3)

    def test_locale_parity(self) -> None:
        loc_dir = Path(__file__).resolve().parents[1] / "src" / "pinguin_manager" / "locales"
        de = set(json.loads((loc_dir / "de.json").read_text(encoding="utf-8")).keys())
        en = set(json.loads((loc_dir / "en.json").read_text(encoding="utf-8")).keys())
        self.assertEqual(de, en)


if __name__ == "__main__":
    unittest.main()
