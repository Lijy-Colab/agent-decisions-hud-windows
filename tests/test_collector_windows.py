import concurrent.futures
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import collector


class CollectorWindowsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="agent-hud-测试 # ")
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def write_session(self, session_id="manual", source="cli", text="请修复这个问题"):
        path = self.root / "sessions" / f"{session_id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {"type": "session_meta", "payload": {"id": session_id, "source": source}},
            {"type": "event_msg", "timestamp": "2026-12-20T02:00:00Z",
             "payload": {"type": "agent_message", "message": "我建议采用方案 A"}},
            {"type": "event_msg", "timestamp": "2026-12-20T02:00:01Z",
             "payload": {"type": "user_message", "message": text}},
        ]
        path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows), encoding="utf-8")

    def write_history(self, thread_id="manual", version=1):
        path = self.root / f"thread_history_{version}.sqlite"
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("CREATE TABLE thread_items (thread_id TEXT, item_type TEXT, created_at_ms INTEGER, item_json TEXT, rollout_ordinal INTEGER)")
            connection.executemany("INSERT INTO thread_items VALUES (?, ?, ?, ?, ?)", [
                (thread_id, "agentMessage", 1797732000000, json.dumps({"text": "我建议采用方案 A"}), 1),
                (thread_id, "userMessage", 1797732001000, json.dumps({"content": [{"type": "text", "text": "请修复这个问题"}]}), 2),
            ])
        return path

    def test_windows_cache_location_and_macos_location(self):
        with mock.patch.object(collector.sys, "platform", "win32"), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}):
            self.assertEqual(collector.application_support_directory("AgentDecisionsHUD", "LOCALAPPDATA"), str(self.root / "AgentDecisionsHUD"))
        with mock.patch.object(collector.sys, "platform", "darwin"):
            self.assertEqual(collector.application_support_directory("AgentDecisionsHUD"), os.path.expanduser("~/Library/Application Support/AgentDecisionsHUD"))

    def test_sqlite_uri_handles_windows_profile_characters_readonly(self):
        path = self.root / "账户 # %.sqlite"
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("CREATE TABLE entries (value TEXT)")
            connection.execute("INSERT INTO entries VALUES ('hello')")
        connection = collector.open_database_readonly(path)
        self.addCleanup(connection.close)
        self.assertEqual(connection.execute("SELECT value FROM entries").fetchone()[0], "hello")
        with self.assertRaises(sqlite3.OperationalError):
            connection.execute("INSERT INTO entries VALUES ('write')")

    def test_selects_database_version_numerically(self):
        for name in ("state_9.sqlite", "state_10.sqlite", "state_backup.sqlite"):
            (self.root / name).touch()
        self.assertEqual(collector.latest_codex_database(self.root, "state").name, "state_10.sqlite")

    def test_history_works_without_state_database(self):
        self.write_history()
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root)}):
            records = collector.collect_codex()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["user_input"], "请修复这个问题")
        self.assertEqual(records[0]["prev_reply"], "我建议采用方案 A")

    def test_subagent_history_and_jsonl_are_excluded(self):
        self.write_history("subagent")
        with closing(sqlite3.connect(self.root / "state_5.sqlite")) as connection, connection:
            connection.execute("CREATE TABLE threads (id TEXT, source TEXT, originator TEXT)")
            connection.execute("INSERT INTO threads VALUES (?, ?, ?)", ("subagent", json.dumps({"subagent": {"thread_spawn": {}}}), "codex"))
        self.write_session("subagent", {"subagent": {"thread_spawn": {}}})
        self.write_session("exec", "exec")
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root)}):
            self.assertEqual(collector.collect_codex(), [])

    def test_bad_history_schema_falls_back_to_utf8_jsonl(self):
        with closing(sqlite3.connect(self.root / "thread_history_1.sqlite")) as connection, connection:
            connection.execute("CREATE TABLE unsupported (value TEXT)")
        self.write_session()
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root)}):
            records = collector.collect_codex()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["user_input"], "请修复这个问题")

    def test_path_separator_independent_brain_ids(self):
        self.assertEqual(collector.brain_conversation_id(r"C:\Users\test\brain\session-id\.system_generated\logs\transcript.jsonl"), "session-id")
        self.assertEqual(collector.brain_conversation_id("/Users/test/brain/session-id/.system_generated/logs/transcript.jsonl"), "session-id")

    def test_concurrent_refresh_is_atomic_and_deduplicated(self):
        record = {"agent": "Codex", "session_id": "manual", "date": "2026-12-20",
                  "timestamp": "2026-12-20T10:00:01+08:00", "input_kind": "message",
                  "prev_reply": "", "user_input": "请修复这个问题"}
        def collect():
            time.sleep(0.02)
            return [dict(record)]
        cache = self.root / "records.jsonl"
        with mock.patch.object(collector, "DATA_DIR", str(self.root)), mock.patch.object(collector, "RECORDS_PATH", str(cache)), \
             mock.patch.object(collector, "collect_codex", side_effect=collect), \
             mock.patch.object(collector, "collect_claude_code", return_value=[]), \
             mock.patch.object(collector, "collect_antigravity", return_value=[]), \
             mock.patch.object(collector, "collect_orca", return_value=[]):
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: collector.refresh_records(), range(4)))
        self.assertEqual(sum(added for _, added in results), 1)
        saved = [json.loads(line) for line in cache.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["user_input"], "请修复这个问题")
        self.assertEqual(list(self.root.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
