"""Observed Codex execution metrics, cached locally without transcript contents."""

from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import threading

import collector


SCHEMA_VERSION = 1
IDENTITY_VERSION = 2
LOCK = threading.RLock()
KINDS = {
    "commandExecution": "command",
    "fileChange": "file_change",
    "webSearch": "web_search",
    "mcpToolCall": "tool",
    "subAgentActivity": "subagent",
}
ITEM_TYPES = ("userMessage", *KINDS)
METHOD = "user-input segments"
NOTE = (
    "Codex SQLite events only. Actions are observed operations. Runs group actions "
    "after a root user input, including linked subagents. Each run is attributed "
    "to its first action's local date. Sessions require known origin metadata. "
    "Runs do not verify task completion."
)


def _cache_path():
    return Path(collector.DATA_DIR) / "autonomy.sqlite"


def _empty_counts():
    return {
        "actions": 0, "human_inputs": 0, "runs": 0,
        "successful": 0, "failed": 0, "unknown": 0,
        "max_actions_per_run": 0, "actions_per_input": 0.0,
        "by_kind": {kind: 0 for kind in KINDS.values()},
    }


def _empty_stats():
    now = datetime.now().astimezone()
    return {
        "available": False, "coverage": ["Codex"], "method": METHOD,
        "note": NOTE, "updated_at": now.isoformat(timespec="seconds"),
        "today": now.date().isoformat(), "today_summary": _empty_counts(),
        "daily": {}, "totals": _empty_counts(),
        "by_kind": {kind: 0 for kind in KINDS.values()},
        "cache": {"scanned_threads": 0},
    }


def _connect_cache():
    path = _cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=15)
    connection.execute("PRAGMA journal_mode=WAL")
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, SCHEMA_VERSION):
        connection.close()
        raise sqlite3.DatabaseError("Unsupported autonomy cache version")
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS threads (
            thread_id TEXT PRIMARY KEY, signature TEXT NOT NULL,
            root_id TEXT NOT NULL, human INTEGER NOT NULL, allowed INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events (
            thread_id TEXT NOT NULL, event_id TEXT NOT NULL,
            stamp_ms INTEGER NOT NULL, kind TEXT NOT NULL,
            outcome TEXT NOT NULL, revision INTEGER NOT NULL,
            PRIMARY KEY (thread_id, event_id)
        );
        CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)
    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    connection.commit()
    return connection


def _thread_metadata(root):
    path = collector.latest_codex_database(root, "state")
    if path is None:
        raise sqlite3.DatabaseError("Codex session origin metadata is unavailable")
    with closing(collector.open_database_readonly(path)) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(threads)")}
        if not {"id", "source"}.issubset(columns):
            raise sqlite3.DatabaseError("Codex session origins cannot be identified")
        source = "source"
        origin = "originator" if "originator" in columns else "NULL"
        metadata = {}
        for thread_id, raw_source, originator in connection.execute(
            f"SELECT id, {source}, {origin} FROM threads"
        ):
            parsed = raw_source
            if isinstance(parsed, str):
                try:
                    parsed = json.loads(parsed)
                except ValueError:
                    pass
            child = parsed.get("subagent") if isinstance(parsed, dict) else None
            spawn = child.get("thread_spawn", {}) if isinstance(child, dict) else {}
            parent = spawn.get("parent_thread_id") if isinstance(spawn, dict) else None
            automated = collector.automated_codex_session(raw_source, originator)
            known = bool(parsed) and isinstance(parsed, (str, dict))
            metadata[str(thread_id)] = {
                "parent": str(parent) if parent else None,
                "human": known and not automated,
                "allowed": known and (bool(parent) or not automated),
            }
        return metadata


def _thread_identity(thread_id, metadata):
    own = metadata.get(thread_id, {"parent": None, "human": False, "allowed": False})
    root_id = thread_id
    allowed = own["allowed"]
    visited = set()
    while metadata.get(root_id, {}).get("parent"):
        if root_id in visited:
            return thread_id, False, False
        visited.add(root_id)
        root_id = metadata[root_id]["parent"]
        allowed = allowed and metadata.get(root_id, {}).get("allowed", False)
    return root_id, own["human"], allowed


def _outcome(status, exit_code, has_error):
    state = str(status or "").lower().replace("_", "")
    if state in ("cancelled", "canceled", "interrupted"):
        return "unknown"
    if state in ("failed", "error") or has_error or (exit_code is not None and exit_code != 0):
        return "failed"
    if state in ("completed", "success", "succeeded"):
        return "successful"
    return "unknown"


def _project_thread(connection, thread_id, columns, human):
    placeholders = ",".join("?" for _ in ITEM_TYPES)
    item_id = "item_id" if "item_id" in columns else "CAST(rollout_ordinal AS TEXT)"
    turn_id = "turn_id" if "turn_id" in columns else "NULL"
    revision = "COALESCE(updated_at_ordinal, 0)" if "updated_at_ordinal" in columns else "0"
    stamp = "COALESCE(started_at_ms, created_at_ms)" if "started_at_ms" in columns else "created_at_ms"
    # Project structural fields inside SQLite. Command bodies, results and reasoning
    # never enter this collector or its persistent cache.
    def field(path):
        return f"CASE WHEN json_valid(item_json) THEN json_extract(item_json, '{path}') END"
    sql = f"""SELECT item_type, {item_id}, {turn_id}, {stamp}, {revision},
        {field('$.status')}, {field('$.exitCode')},
        CASE WHEN json_valid(item_json) THEN json_type(item_json, '$.error') END,
        {field('$.kind')}, {field('$.tool')},
        CASE WHEN item_type='userMessage' AND json_valid(item_json)
             THEN substr(json_extract(item_json, '$.content[0].text'), 1, 80) END
        FROM thread_items WHERE thread_id=? AND item_type IN ({placeholders})"""
    events = []
    for event_type, event_id, turn, stamp_ms, update, status, exit_code, error_type, activity, tool, prefix in connection.execute(sql, (thread_id, *ITEM_TYPES)):
        if not event_id or not stamp_ms:
            continue
        if event_type == "userMessage":
            if not human or str(prefix or "").lstrip().startswith(collector.AUTO_TAG_PREFIXES):
                continue
            kind, outcome = "human_input", "unknown"
        else:
            if event_type == "subAgentActivity" and activity != "started":
                continue
            if event_type == "mcpToolCall" and any(
                name in str(tool or "").lower()
                for name in ("request_user_input", "askuserquestion")
            ):
                continue
            kind = KINDS[event_type]
            has_error = error_type not in (None, "null", "false")
            outcome = _outcome(status, exit_code, has_error)
        identity = [event_type, str(turn), str(event_id)] if turn else [event_type, thread_id, str(event_id), int(stamp_ms)]
        events.append((thread_id, json.dumps(identity), int(stamp_ms), kind, outcome, int(update or 0)))
    return events


def _refresh_cache(cache, history, metadata):
    scanned = 0
    with closing(collector.open_database_readonly(history)) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(thread_items)")}
        required = {"thread_id", "created_at_ms", "item_type", "item_json", "rollout_ordinal"}
        if not required.issubset(columns):
            raise sqlite3.DatabaseError("Unsupported Codex history schema")
        revision = "COALESCE(updated_at_ordinal, 0)" if "updated_at_ordinal" in columns else "rollout_ordinal"
        placeholders = ",".join("?" for _ in ITEM_TYPES)
        signatures = connection.execute(f"""
            SELECT thread_id, COUNT(*), MAX(created_at_ms), MAX({revision}), SUM({revision})
            FROM thread_items WHERE item_type IN ({placeholders}) GROUP BY thread_id
        """, ITEM_TYPES).fetchall()
        existing = {row[0]: row[1] for row in cache.execute("SELECT thread_id, signature FROM threads")}
        with cache:
            for thread_id, count, newest, maximum, revision_sum in signatures:
                thread_id = str(thread_id)
                root_id, human, allowed = _thread_identity(thread_id, metadata)
                signature = json.dumps([IDENTITY_VERSION, str(history), count, newest, maximum, revision_sum, root_id, human, allowed])
                if existing.get(thread_id) == signature:
                    continue
                events = _project_thread(connection, thread_id, columns, human) if allowed else []
                cache.execute("DELETE FROM events WHERE thread_id=?", (thread_id,))
                cache.executemany("INSERT INTO events VALUES (?,?,?,?,?,?)", events)
                cache.execute("INSERT OR REPLACE INTO threads VALUES (?,?,?,?,?)", (thread_id, signature, root_id, int(human), int(allowed)))
                scanned += 1
    return scanned


def _summarize(connection):
    stats = _empty_stats()
    metadata = dict(connection.execute("SELECT key, value FROM metadata"))
    stats["available"] = metadata.get("available") == "true"
    stats["updated_at"] = metadata.get("updated_at", stats["updated_at"])
    if metadata.get("error"):
        stats["error"] = metadata["error"]
    rows = connection.execute("""
        SELECT t.root_id, e.event_id, e.stamp_ms, e.kind, e.outcome, e.revision
        FROM events e JOIN threads t ON t.thread_id=e.thread_id WHERE t.allowed=1
        ORDER BY e.stamp_ms, e.revision
    """).fetchall()
    canonical = {}
    boundaries = defaultdict(list)
    turn_boundaries = defaultdict(list)
    event_turns = {}
    # Copied fork histories retain IDs and timestamps. Count the source event
    # once, while keeping its input boundary available in every fork's timeline.
    for root_id, event_id, stamp, kind, outcome, revision in rows:
        key = (event_id, kind)
        try:
            identity = json.loads(event_id)
            turn = identity[1] if isinstance(identity, list) and len(identity) == 3 else None
        except (ValueError, TypeError):
            turn = None
        event_turns[key] = turn
        previous = canonical.get(key)
        if previous is None:
            canonical[key] = (root_id, stamp, kind, outcome, revision)
        elif revision >= previous[4]:
            canonical[key] = (previous[0], previous[1], kind, outcome, revision)
        if kind == "human_input":
            boundaries[root_id].append((stamp, key))
            if turn:
                turn_boundaries[(root_id, turn)].append((stamp, key))
    for values in boundaries.values():
        values.sort(key=lambda value: value[0])
    for values in turn_boundaries.values():
        values.sort(key=lambda value: value[0])
    boundary_stamps = {root_id: [value[0] for value in values] for root_id, values in boundaries.items()}
    turn_stamps = {key: [value[0] for value in values] for key, values in turn_boundaries.items()}
    daily = defaultdict(_empty_counts)
    all_runs = defaultdict(int)
    run_first_day = {}
    for event_key, (root_id, stamp, kind, outcome, revision) in canonical.items():
        try:
            day = datetime.fromtimestamp(stamp / 1000).astimezone().date().isoformat()
        except (OverflowError, OSError, ValueError):
            continue
        row = daily[day]
        total = stats["totals"]
        if kind == "human_input":
            row["human_inputs"] += 1
            total["human_inputs"] += 1
            continue
        row["actions"] += 1
        total["actions"] += 1
        row[outcome] += 1
        total[outcome] += 1
        row["by_kind"][kind] += 1
        total["by_kind"][kind] += 1
        stamps = boundary_stamps.get(root_id, [])
        position = bisect_right(stamps, stamp) - 1
        turn_key = (root_id, event_turns[event_key])
        turn_position = bisect_right(turn_stamps.get(turn_key, []), stamp) - 1
        run_key = None
        if position >= 0:
            run_key = boundaries[root_id][position][1]
            # A new real input always starts a new segment. Turn identity only
            # disambiguates distinct inputs logged at the exact same instant.
            if turn_position >= 0 and turn_stamps[turn_key][turn_position] == stamps[position]:
                run_key = turn_boundaries[turn_key][turn_position][1]
        if run_key is not None:
            all_runs[run_key] += 1
            run_first_day.setdefault(run_key, day)
    for run_key, count in all_runs.items():
        row = daily[run_first_day[run_key]]
        row["runs"] += 1
        row["max_actions_per_run"] = max(row["max_actions_per_run"], count)
    for day, row in daily.items():
        row["actions_per_input"] = round(row["actions"] / row["human_inputs"], 2) if row["human_inputs"] else 0.0
    total = stats["totals"]
    total["runs"] = len(all_runs)
    total["max_actions_per_run"] = max(all_runs.values(), default=0)
    total["actions_per_input"] = round(total["actions"] / total["human_inputs"], 2) if total["human_inputs"] else 0.0
    stats["daily"] = dict(sorted(daily.items()))
    stats["today_summary"] = daily.get(stats["today"], _empty_counts())
    stats["by_kind"] = dict(total["by_kind"])
    return stats


def load_cached_stats():
    """Read the small local structural cache without scanning source logs."""
    with LOCK:
        path = _cache_path()
        if not path.exists():
            return _empty_stats()
        try:
            with closing(collector.open_database_readonly(path)) as connection:
                return _summarize(connection)
        except (sqlite3.Error, OSError):
            stats = _empty_stats()
            stats["error"] = "Autonomy cache could not be read."
            return stats


def refresh_stats():
    """Refresh changed Codex threads and retain previously collected history."""
    with LOCK:
        root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        history = collector.latest_codex_database(root, "thread_history")
        try:
            with closing(_connect_cache()) as cache:
                error = ""
                scanned = 0
                available = False
                if history is None:
                    error = "Codex SQLite history is unavailable. CLI-only JSONL actions are not covered."
                else:
                    try:
                        scanned = _refresh_cache(cache, history, _thread_metadata(root))
                        available = True
                    except (sqlite3.Error, OSError, ValueError, TypeError):
                        error = "Codex event refresh failed. Previous structural statistics were retained."
                with cache:
                    cache.executemany("INSERT OR REPLACE INTO metadata VALUES (?,?)", [
                        ("available", "true" if available else "false"),
                        ("updated_at", datetime.now().astimezone().isoformat(timespec="seconds")),
                        ("error", error),
                    ])
                stats = _summarize(cache)
                stats["cache"]["scanned_threads"] = scanned
                return stats
        except (sqlite3.Error, OSError):
            stats = load_cached_stats()
            stats["available"] = False
            stats["error"] = "Autonomy cache could not be updated."
            return stats
