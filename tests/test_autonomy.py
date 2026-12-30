from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import autonomy
import collector


class AutonomyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="hud-auto-测试 # ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.history = self.root / "thread_history_1.sqlite"
        self.state = self.root / "state_5.sqlite"
        self.tick = int(datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp() * 1000)
        self.ordinal = 0
        with closing(sqlite3.connect(self.history)) as connection, connection:
            connection.execute("""CREATE TABLE thread_items (
                thread_id TEXT, turn_id TEXT, item_id TEXT, rollout_ordinal INTEGER,
                created_at_ms INTEGER, item_json TEXT, item_type TEXT,
                updated_at_ordinal INTEGER, started_at_ms INTEGER
            )""")
        with closing(sqlite3.connect(self.state)) as connection, connection:
            connection.execute("CREATE TABLE threads (id TEXT, source TEXT, originator TEXT)")
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(collector, "DATA_DIR", str(self.root / "cache")).start()
        mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root)}).start()

    def thread(self, thread_id="root", source="vscode"):
        if isinstance(source, dict):
            source = json.dumps(source)
        with closing(sqlite3.connect(self.state)) as connection, connection:
            connection.execute("INSERT INTO threads VALUES (?, ?, 'codex')", (thread_id, source))

    def event(self, event_id, event_type, offset, thread_id="root", turn_id="turn-1", **payload):
        self.ordinal += 1
        with closing(sqlite3.connect(self.history)) as connection, connection:
            connection.execute("INSERT INTO thread_items VALUES (?,?,?,?,?,?,?,?,?)", (
                thread_id, turn_id, event_id, self.ordinal, self.tick + offset,
                json.dumps({"id": event_id, "type": event_type, **payload}),
                event_type, self.ordinal, self.tick + offset,
            ))

    def test_observed_actions_outcomes_and_run(self):
        self.thread()
        self.event("u1", "userMessage", 0)
        self.event("c1", "commandExecution", 1, status="completed", exitCode=0)
        self.event("c2", "commandExecution", 2, status="completed", exitCode=1)
        self.event("f1", "fileChange", 3, status="completed")
        self.event("w1", "webSearch", 4)
        stats = autonomy.refresh_stats()
        summary = stats["today_summary"]
        self.assertTrue(stats["available"])
        self.assertEqual((summary["actions"], summary["human_inputs"], summary["runs"]), (4, 1, 1))
        self.assertEqual((summary["successful"], summary["failed"], summary["unknown"]), (2, 1, 1))
        self.assertEqual(summary["max_actions_per_run"], 4)
        self.assertEqual(summary["actions_per_input"], 4.0)
        self.assertEqual(summary["by_kind"]["command"], 2)

    def test_repeated_inputs_create_separate_execution_segments(self):
        self.thread()
        self.event("u1", "userMessage", 0, content=[{"text": "继续"}])
        self.event("c1", "commandExecution", 1, status="completed", exitCode=0)
        self.event("u2", "userMessage", 2, content=[{"text": "继续"}])
        self.event("c2", "commandExecution", 3, status="completed", exitCode=0)
        summary = autonomy.refresh_stats()["today_summary"]
        self.assertEqual((summary["human_inputs"], summary["runs"], summary["max_actions_per_run"]), (2, 2, 1))

    def test_subagent_actions_link_to_parent_without_human_prompt(self):
        self.thread()
        self.thread("child", {"subagent": {"thread_spawn": {"parent_thread_id": "root"}}})
        self.event("u1", "userMessage", 0)
        self.event("spawn-started", "subAgentActivity", 1, kind="started")
        self.event("child-prompt", "userMessage", 2, thread_id="child")
        self.event("child-command", "commandExecution", 3, thread_id="child", status="completed", exitCode=0)
        self.event("spawn-completed", "subAgentActivity", 4, kind="completed")
        self.event("wait", "collabAgentToolCall", 4, tool="wait", status="completed")
        summary = autonomy.refresh_stats()["today_summary"]
        self.assertEqual((summary["actions"], summary["human_inputs"], summary["runs"]), (2, 1, 1))
        self.assertEqual(summary["max_actions_per_run"], 2)
        self.assertEqual(summary["by_kind"]["subagent"], 1)

    def test_automated_exec_sessions_are_excluded(self):
        self.thread("exec", "exec")
        self.event("u1", "userMessage", 0, thread_id="exec")
        self.event("c1", "commandExecution", 1, thread_id="exec", status="completed", exitCode=0)
        stats = autonomy.refresh_stats()
        self.assertTrue(stats["available"])
        self.assertEqual(stats["totals"]["actions"], 0)
        self.assertEqual(stats["totals"]["human_inputs"], 0)

    def test_missing_origin_database_preserves_cache_as_unavailable(self):
        self.thread()
        self.event("u1", "userMessage", 0)
        self.event("c1", "commandExecution", 1, status="completed", exitCode=0)
        self.assertEqual(autonomy.refresh_stats()["totals"]["actions"], 1)
        self.state.unlink()
        stats = autonomy.refresh_stats()
        self.assertFalse(stats["available"])
        self.assertEqual(stats["totals"]["actions"], 1)
        self.assertIn("error", stats)

    def test_unknown_session_origins_are_excluded(self):
        self.thread()
        self.event("u1", "userMessage", 0)
        self.event("c1", "commandExecution", 1, status="completed", exitCode=0)
        self.event("unknown-prompt", "userMessage", 2, thread_id="unindexed")
        self.event("unknown-command", "commandExecution", 3, thread_id="unindexed")
        self.thread("no-source", None)
        self.event("no-source-prompt", "userMessage", 4, thread_id="no-source")
        self.event("no-source-command", "commandExecution", 5, thread_id="no-source")
        stats = autonomy.refresh_stats()
        self.assertEqual((stats["totals"]["actions"], stats["totals"]["human_inputs"]), (1, 1))

    def test_incremental_scan_and_mutable_action_status(self):
        self.thread()
        self.event("u1", "userMessage", 0)
        self.event("c1", "commandExecution", 1, status="inProgress")
        self.assertEqual(autonomy.refresh_stats()["totals"]["unknown"], 1)
        self.assertEqual(autonomy.refresh_stats()["cache"]["scanned_threads"], 0)
        with closing(sqlite3.connect(self.history)) as connection, connection:
            connection.execute("UPDATE thread_items SET item_json=?, updated_at_ordinal=20 WHERE item_id='c1'", (
                json.dumps({"status": "completed", "exitCode": 0}),
            ))
        stats = autonomy.refresh_stats()
        self.assertEqual(stats["cache"]["scanned_threads"], 1)
        self.assertEqual((stats["totals"]["actions"], stats["totals"]["successful"], stats["totals"]["unknown"]), (1, 1, 0))

    def test_fork_inherited_events_count_once(self):
        self.thread()
        self.thread("fork")
        for thread_id in ("root", "fork"):
            self.event("shared-input", "userMessage", 0, thread_id=thread_id)
            self.event("shared-command", "commandExecution", 1, thread_id=thread_id, status="completed", exitCode=0)
        self.event("new-input", "userMessage", 2, thread_id="fork")
        self.event("new-command", "commandExecution", 3, thread_id="fork", status="completed", exitCode=0)
        summary = autonomy.refresh_stats()["totals"]
        self.assertEqual((summary["human_inputs"], summary["actions"], summary["runs"]), (2, 2, 2))

    def test_private_contents_are_not_in_structural_cache(self):
        self.thread()
        marker = "PRIVATE-CONTENT-SHOULD-NOT-BE-CACHED"
        self.event("u1", "userMessage", 0, content=[{"text": marker}])
        self.event("c1", "commandExecution", 1, command=marker, aggregatedOutput=marker, status="completed", exitCode=0)
        self.event("reasoning", "reasoning", 2, content=marker)
        self.assertEqual(autonomy.refresh_stats()["totals"]["actions"], 1)
        for path in (self.root / "cache").glob("autonomy.sqlite*"):
            self.assertNotIn(marker.encode(), path.read_bytes())

    def test_missing_source_retains_cache_with_unavailable_flag(self):
        self.thread()
        self.event("u1", "userMessage", 0)
        self.event("c1", "commandExecution", 1, status="completed", exitCode=0)
        autonomy.refresh_stats()
        self.history.unlink()
        stats = autonomy.refresh_stats()
        self.assertFalse(stats["available"])
        self.assertEqual(stats["totals"]["actions"], 1)
        self.assertIn("unavailable", stats["error"])

    def test_cached_startup_never_scans_sources(self):
        self.thread()
        self.event("u1", "userMessage", 0)
        self.event("c1", "commandExecution", 1, status="cancelled", exitCode=1)
        autonomy.refresh_stats()
        with mock.patch.object(collector, "latest_codex_database", side_effect=AssertionError("Source scan")):
            stats = autonomy.load_cached_stats()
        self.assertEqual(stats["totals"]["unknown"], 1)
        self.assertEqual(stats["totals"]["successful"], 0)

    def test_input_without_actions_is_not_an_execution_run(self):
        self.thread()
        self.event("u1", "userMessage", 0)
        self.event("ask", "mcpToolCall", 1, tool="request_user_input_async", status="completed")
        summary = autonomy.refresh_stats()["totals"]
        self.assertEqual((summary["human_inputs"], summary["actions"], summary["runs"]), (1, 0, 0))

    def test_cross_midnight_run_is_counted_on_first_action_date(self):
        self.thread()
        self.tick = int(datetime.now().replace(hour=23, minute=59, second=59, microsecond=0).timestamp() * 1000)
        self.event("u1", "userMessage", 0)
        self.event("c1", "commandExecution", 1, status="completed", exitCode=0)
        self.event("c2", "commandExecution", 2000, status="completed", exitCode=0)
        stats = autonomy.refresh_stats()
        days = sorted(stats["daily"])
        self.assertEqual(len(days), 2)
        self.assertEqual([stats["daily"][day]["runs"] for day in days], [1, 0])
        self.assertEqual(stats["daily"][days[0]]["max_actions_per_run"], 2)
        self.assertEqual(sum(row["runs"] for row in stats["daily"].values()), stats["totals"]["runs"])

    def test_short_user_ids_are_namespaced_by_turn_even_at_same_timestamp(self):
        self.thread()
        self.event("user-0", "userMessage", 0, turn_id="turn-a")
        self.event("user-0", "userMessage", 0, turn_id="turn-b")
        self.event("command-0", "commandExecution", 1, turn_id="turn-a", status="completed", exitCode=0)
        self.event("command-0", "commandExecution", 2, turn_id="turn-b", status="completed", exitCode=0)
        summary = autonomy.refresh_stats()["totals"]
        self.assertEqual(summary["human_inputs"], 2)
        self.assertEqual(summary["actions"], 2)
        self.assertEqual(summary["runs"], 2)

    def test_new_input_boundary_wins_over_old_action_turn(self):
        self.thread()
        self.event("u1", "userMessage", 0, turn_id="turn-a")
        self.event("c1", "commandExecution", 1, turn_id="turn-a", status="completed", exitCode=0)
        self.event("u2", "userMessage", 2, turn_id="turn-b")
        self.event("c2", "commandExecution", 3, turn_id="turn-a", status="completed", exitCode=0)
        summary = autonomy.refresh_stats()["totals"]
        self.assertEqual(summary["runs"], 2)
        self.assertEqual(summary["max_actions_per_run"], 1)


if __name__ == "__main__":
    unittest.main()
