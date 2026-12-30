import json
from pathlib import Path
import sys
import threading
import unittest
from unittest import mock
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import server


class DashboardTests(unittest.TestCase):
    def test_autonomy_only_dates_are_available_to_filters(self):
        today = server.datetime.now(server.LOCAL_TZ).date()
        earlier = (today - server.timedelta(days=2)).isoformat()
        auto_stats = {"available": True, "daily": {earlier: {"actions": 4}}}
        stats = server.build_stats([], auto_stats)
        self.assertEqual(stats["days"][0], earlier)
        self.assertEqual(stats["autonomy"]["daily"][earlier]["actions"], 4)
        self.assertEqual(stats["daily"][earlier]["Codex"], [0, 0, 0, 0])
        self.assertEqual(stats["today_summary"]["eff"], 0)

    def test_auto_refresh_failure_marks_availability(self):
        previous = server.CACHED_STATS
        cached = {"available": True, "daily": {}}
        try:
            with mock.patch.object(server.collector, "refresh_records", return_value=([], 0)), \
                 mock.patch.object(server.autonomy, "refresh_stats", side_effect=OSError("source unavailable")), \
                 mock.patch.object(server.autonomy, "load_cached_stats", return_value=cached):
                stats = server.do_refresh()
            self.assertFalse(stats["autonomy"]["available"])
            self.assertEqual(stats["today_summary"]["eff"], 0)
            self.assertIn("error", stats["autonomy"])
        finally:
            server.CACHED_STATS = previous

    def test_counts_and_unicode_through_http(self):
        today = server.datetime.now(server.LOCAL_TZ).date().isoformat()
        records = [
            {"date": today, "agent": "Codex", "label": label, "user_input": "请修复窗口"}
            for label in ("no_rec", "went_against", "agreed", "skip")
        ]
        previous = server.CACHED_STATS
        server.CACHED_STATS = server.build_stats(records)
        httpd = server.DashboardServer(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{httpd.server_port}"
            with urlopen(base + "/health", timeout=5) as response:
                self.assertEqual(json.load(response)["app"], "agent-decisions-hud")
            with urlopen(base + "/api/stats", timeout=5) as response:
                stats = json.load(response)
            self.assertEqual(stats["today_summary"]["eff"], 3)
            self.assertEqual(stats["today_summary"]["by_agent"]["Codex"], 3)
            self.assertEqual(stats["recent"][0]["text"], "请修复窗口")
            with urlopen(base, timeout=5) as response:
                self.assertIn("<html", response.read().decode("utf-8"))
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
            server.CACHED_STATS = previous


if __name__ == "__main__":
    unittest.main()
