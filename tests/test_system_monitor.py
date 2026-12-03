"""Tests for SystemMonitor, formatting, and safe process termination."""

import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pinguin_manager.formatting import format_bytes, format_rate, format_uptime
from pinguin_manager.system_monitor import (
    SystemMonitor,
    get_system_summary,
    terminate_process,
)


class TestSystemMonitor(unittest.TestCase):
    def test_formatting_helpers(self) -> None:
        self.assertEqual(format_bytes(512), "512 B")
        self.assertEqual(format_bytes(1024 ** 3), "1.0 GB")
        self.assertEqual(format_rate(2048), "2.0 KB/s")
        self.assertEqual(format_uptime(3661), "01:01:01")
        self.assertEqual(format_uptime(90061), "1:01:01:01")

    def test_sample_performance_and_processes(self) -> None:
        mon = SystemMonitor(history_len=10)
        perf = mon.sample_performance()
        self.assertGreater(perf.mem_total, 0)
        self.assertGreaterEqual(perf.cpu_cores_logical, 1)
        self.assertEqual(len(mon.cpu_history), 10)

        procs = mon.sample_processes()
        pids = {p.pid for p in procs}
        self.assertIn(os.getpid(), pids)

    def test_system_summary(self) -> None:
        summary = get_system_summary()
        self.assertTrue(summary.hostname)
        self.assertGreater(summary.mem_total_bytes, 0)

    def test_terminate_child_process(self) -> None:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            ok, status = terminate_process(child.pid, force=False)
            self.assertTrue(ok)
            self.assertEqual(status, "ok")
            rc = child.wait(timeout=5)
            self.assertNotEqual(rc, 0)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()

        # Missing PID should report missing cleanly
        ok2, status2 = terminate_process(9999999, force=False)
        self.assertFalse(ok2)
        self.assertIn(status2, ("missing", "denied"))


if __name__ == "__main__":
    unittest.main()
