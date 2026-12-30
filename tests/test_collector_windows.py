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

    def refresh_fixture(self, records):
        with mock.patch.object(collector, "DATA_DIR", str(self.root)), \
             mock.patch.object(collector, "RECORDS_PATH", str(self.root / "records.jsonl")), \
             mock.patch.object(collector, "collect_codex", return_value=records), \
             mock.patch.object(collector, "collect_claude_code", return_value=[]), \
             mock.patch.object(collector, "collect_antigravity", return_value=[]), \
             mock.patch.object(collector, "collect_orca", return_value=[]):
            return collector.refresh_records()

    def human_record(self, *, session="one", timestamp="2026-12-20T10:00:00+08:00", text="继续", event_id=None):
        return {"agent": "Codex", "session_id": session, "date": timestamp[:10],
                "timestamp": timestamp, "input_kind": "message", "prev_reply": "",
                "user_input": text, "source_event_id": event_id}

    def test_repeated_human_inputs_survive_same_day_and_session_boundaries(self):
        records = [
            self.human_record(),
            self.human_record(timestamp="2026-12-20T10:01:00+08:00"),
            self.human_record(session="two"),
        ]
        saved, added = self.refresh_fixture(records)
        self.assertEqual((len(saved), added), (3, 3))
        saved, added = self.refresh_fixture(records)
        self.assertEqual((len(saved), added), (3, 0))

    def test_source_ids_keep_distinct_events_and_deduplicate_inherited_history(self):
        records = [
            self.human_record(event_id="input-a"),
            self.human_record(event_id="input-b"),
            self.human_record(session="fork", event_id="input-a"),
        ]
        saved, added = self.refresh_fixture(records)
        self.assertEqual((len(saved), added), (2, 2))

    def test_codex_same_timestamp_different_sessions_survive(self):
        path = self.write_history("one")
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("INSERT INTO thread_items SELECT 'two', item_type, created_at_ms, item_json, rollout_ordinal FROM thread_items WHERE thread_id='one'")
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root)}):
            records = collector.collect_codex()
        self.assertEqual(len(records), 2)
        self.assertEqual({record["session_id"] for record in records}, {"one", "two"})

    def test_codex_reused_item_ids_are_scoped_to_turn_and_forks_deduplicate(self):
        path = self.write_history("one")
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("ALTER TABLE thread_items ADD COLUMN item_id TEXT")
            connection.execute("ALTER TABLE thread_items ADD COLUMN turn_id TEXT")
            connection.execute("UPDATE thread_items SET item_id='user-1', turn_id='turn-one' WHERE item_type='userMessage'")
            connection.execute("INSERT INTO thread_items SELECT 'two',item_type,created_at_ms,item_json,rollout_ordinal,item_id,'turn-two' FROM thread_items WHERE thread_id='one'")
            connection.execute("INSERT INTO thread_items SELECT 'fork',item_type,created_at_ms,item_json,rollout_ordinal,item_id,turn_id FROM thread_items WHERE thread_id='one'")
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root)}):
            records = collector.collect_codex()
        self.assertEqual(len(records), 2)
        self.assertEqual({record["source_event_id"] for record in records}, {
            "turn:turn-one:item:user-1", "turn:turn-two:item:user-1",
        })

    def test_classifier_uses_word_boundaries_and_explicit_disagreement(self):
        previous = "I recommend option A."
        for text in ("add a different feature", "actually, keep the current version", "a different approach"):
            self.assertEqual(collector.classify_decision(previous, text, "message"), "no_rec", text)
        for text in ("ok", "a", "1", "同意", "好的"):
            self.assertEqual(collector.classify_decision(previous, text, "message"), "agreed", text)
        for text in ("不同意", "不要这个方案", "I disagree"):
            self.assertEqual(collector.classify_decision(previous, text, "message"), "went_against", text)

    def test_popup_options_match_selected_ids_and_unknown_answers_stay_unclassified(self):
        previous = json.dumps({"questions": [{"options": [
            {"id": "keep", "label": "Keep it (Recommended)"},
            {"id": "change", "label": "Change it"},
        ]}]})
        for answer, expected in (("keep", "agreed"), ("change", "went_against"), ("explain this", "no_rec")):
            response = json.dumps({"selectedOptionId": answer})
            self.assertEqual(collector.classify_decision(previous, response, "popup_answer"), expected)
        reply = json.dumps([{"question": "Choose the Recommended approach", "answer": "explain first"}])
        self.assertEqual(collector.classify_decision("I recommend option A.", reply, "popup_answer"), "no_rec")

    def test_legacy_cache_reclassifies_and_recovers_previously_discarded_inputs(self):
        legacy = self.human_record(text="add a different feature")
        legacy.update(id=5, label="agreed", prev_reply="I recommend option A.")
        legacy.pop("source_event_id")
        historical = self.human_record(session="expired", timestamp="2026-12-19T10:00:00+08:00")
        historical.update(id=4, label="no_rec")
        cache = self.root / "records.jsonl"
        cache.write_text("\n".join(json.dumps(record) for record in (legacy, historical)), encoding="utf-8")
        fresh = dict(legacy, source_event_id="restored-id")
        recovered = self.human_record(timestamp="2026-12-20T10:02:00+08:00", text="add a different feature", event_id="another-id")
        saved, added = self.refresh_fixture([fresh, recovered])
        self.assertEqual((len(saved), added), (3, 1))
        migrated = next(record for record in saved if record.get("source_event_id") == "restored-id")
        self.assertEqual(migrated["id"], 5)
        self.assertEqual(migrated["label"], "no_rec")
        self.assertTrue(all(record["classification_version"] == collector.CLASSIFICATION_VERSION for record in saved))
        self.assertTrue(any(record["session_id"] == "expired" for record in saved))

    def test_millisecond_timestamps_remain_distinct(self):
        first = collector.iso_to_local("2026-12-20T02:00:00.001Z")[1]
        second = collector.iso_to_local("2026-12-20T02:00:00.002Z")[1]
        self.assertNotEqual(first, second)
        saved, _ = self.refresh_fixture([
            self.human_record(timestamp=first), self.human_record(timestamp=second),
        ])
        self.assertEqual(len(saved), 2)

    def test_revised_source_event_updates_existing_cached_input(self):
        original = self.human_record(event_id="one-input", text="继续")
        saved, _ = self.refresh_fixture([original])
        revised = dict(original, user_input="继续运行测试")
        updated, added = self.refresh_fixture([revised])
        self.assertEqual((len(updated), added), (1, 0))
        self.assertEqual(updated[0]["id"], saved[0]["id"])
        self.assertEqual(updated[0]["user_input"], "继续运行测试")

    def test_codex_warm_cache_reads_only_changed_threads_and_observes_wal(self):
        path = self.write_history("one")
        with closing(sqlite3.connect(path)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("ALTER TABLE thread_items ADD COLUMN updated_at_ordinal INTEGER DEFAULT 0")
            writer.commit()
            with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root)}), \
                 mock.patch.object(collector, "read_codex_history_thread", wraps=collector.read_codex_history_thread) as read:
                initial = collector.collect_codex()
                self.assertEqual(read.call_count, 1)
                collector.collect_codex()
                self.assertEqual(read.call_count, 1)
                writer.execute("UPDATE thread_items SET item_json=?, updated_at_ordinal=3 WHERE item_type='userMessage'", (
                    json.dumps({"content": [{"type": "text", "text": "继续运行测试"}]}),
                ))
                writer.commit()
                updated = collector.collect_codex()
                self.assertEqual(read.call_count, 2)
                self.assertNotEqual(initial[0]["user_input"], updated[0]["user_input"])
                self.assertEqual(updated[0]["user_input"], "继续运行测试")


if __name__ == "__main__":
    unittest.main()
