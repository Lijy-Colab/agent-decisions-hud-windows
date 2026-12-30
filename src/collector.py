#!/usr/bin/env python3
"""
Local-only incremental collector for Agent Decisions HUD.
Reads local session transcripts for Claude Code, Codex, Antigravity, and Orca,
deduplicates entries, filters out automated/subagent traffic, and classifies each
human input into: no_rec | went_against | agreed | skip.
100% local: no network calls, no external dependencies.
"""
import glob
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone

LOCAL_TZ = datetime.now().astimezone().tzinfo


def application_support_directory(app_name, windows_variable="APPDATA"):
    if sys.platform == "win32":
        fallback = os.path.join(os.path.expanduser("~"), "AppData", "Local" if windows_variable == "LOCALAPPDATA" else "Roaming")
        return os.path.join(os.environ.get(windows_variable) or fallback, app_name)
    return os.path.expanduser(f"~/Library/Application Support/{app_name}")


DATA_DIR = os.environ.get("AGENT_HUD_DATA_DIR") or application_support_directory(
    "AgentDecisionsHUD", "LOCALAPPDATA"
)
RECORDS_PATH = os.path.join(DATA_DIR, "records.jsonl")
REFRESH_LOCK = threading.Lock()
CLASSIFICATION_VERSION = 2


def open_database_readonly(path):
    # as_uri escapes #, ?, spaces and non-ASCII Windows profile names.
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)


def latest_codex_database(root, prefix):
    paths = []
    for path in Path(root).glob(f"{prefix}_*.sqlite"):
        version = path.stem.removeprefix(prefix + "_")
        if version.isdigit():
            paths.append((int(version), path))
    return max(paths, default=(0, None), key=lambda item: item[0])[1]


def automated_codex_session(source, originator):
    if source in ("exec", "automation", "scheduled_task") or originator in ("codex_exec", "codex_python_sdk"):
        return True
    if isinstance(source, str):
        try:
            source = json.loads(source)
        except (ValueError, TypeError):
            return False
    return isinstance(source, dict) and any(key in source for key in ("subagent", "automation", "scheduled_task"))


def brain_conversation_id(filepath):
    match = re.search(r"[\\/]brain[\\/]([^\\/]+)", str(filepath))
    return match.group(1) if match else Path(filepath).parent.name


SYS_REM_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
LOCAL_CMD_RE = re.compile(r"<local-command-[a-z-]+>.*?</local-command-[a-z-]+>", re.DOTALL)
TASK_NOTIF_RE = re.compile(r"<task-notification>.*?</task-notification>", re.DOTALL)
BROWSER_CTX_RE = re.compile(r"<in-app-browser-context[^>]*>.*?</in-app-browser-context>", re.DOTALL)

AUTO_TAG_PREFIXES = (
    "<command-name>",
    "<command-message>",
    "<local-command",
    "<task-notification>",
    "<bash-input>",
    "<bash-stdout>",
    "<bash-stderr>",
    "<side-sessions-event>",
    "<scheduled-task",
    "<cross-session-message",
    "<heartbeat>",
)

SKIP_EXACT = {
    "hi", "hello", "hey", "ok?", "done?", "?", "？", "thanks", "thank you", "thx", "got it",
    "谢谢", "感谢", "收到", "知道了", "好的知道了", "明白", "了解了",
    "try again", "retry", "ping", "test", "status", "status?", "update?", "progress?",
    "还没结束？", "还没结束?", "好了吗", "好了吗？", "结束了吗", "结束了吗？",
    "进度呢", "进度呢？", "进展如何", "进展如何？", "怎么样了", "怎么样了？", "做完了吗", "做完了吗？",
}

PURE_Q_PAT = re.compile(
    r"^(这是什么|这是啥|啥意思|什么意思|为什么|为啥|怎么回事|区别在哪|在哪|在哪里|介绍一下|讲解|解释一下|用人话解释|原理是什么|"
    r"what is |what are |what does |why is |why does |where is |how does |how do |explain |can you explain )",
    re.IGNORECASE,
)

STANCE_PAT = re.compile(
    r"(能不能|能否|可以.*吗|是不是不太|难道是对的|不要|别用|改成|换成|加上|去掉|修复|帮我|请你|请把|必须|需要|建议|我认为|我觉得|"
    r"走方案|选|启动|执行|继续|实现|生成|创建|提交|推送|删除|关闭|打开|优化|重构|加上|移掉|"
    r"\b(fix|change|switch|use|add|remove|delete|create|build|implement|run|update|make|don't|do not|please|let's|instead|prefer|rather|should we)\b)",
    re.IGNORECASE,
)

REC_PAT = re.compile(
    r"(\(Recommended\)|推荐方案|我推荐|推荐选|我建议|建议采用|建议选|建议优先|优先推荐|推荐你|建议走|"
    r"\b(I suggest|I recommend|recommended option|my recommendation|I'd recommend|I'd suggest|best option is|prefer option)\b)",
    re.IGNORECASE,
)

AGREE_PAT = re.compile(
    r"^(?:(?:ok|okay|yes|yep|yeah|sure|good|sounds good|lgtm|option 1|option a|go ahead|proceed|approved?|do it|agreed|let's do (?:that|it|this))\b|"
    r"[1a][\s.!。！]*$|同意|可以|好的|好(?=$|[\s，。！,!.])|行(?=$|[\s，。！,!.])|允许|批准|按你说的|就按这个|采用|接受|走推荐|走方案\s*[a1]|方案\s*[a1]|就选推荐|选推荐|按推荐)",
    re.IGNORECASE,
)

AGAINST_PAT = re.compile(
    r"(不用|不要|不同意|不接受|不采纳|拒绝|反对|不行|我坚持|不推荐|别用|改用|换成|换方案|走方案\s*[b2c3d4]|方案\s*[b2c3d4]|"
    r"\b(instead|don't|do not|reject|no,|nope|rather|option [b2c3d4]|not that|override|disagree)\b)",
    re.IGNORECASE,
)


def norm_hash(text):
    s = (text or "").strip()
    if s.endswith(" [truncated]"):
        s = s[:-12].strip()
    s = re.sub(r"\s+", " ", s)[:500]
    return hashlib.sha1(s.encode("utf-8", "ignore")).hexdigest()[:16]


def make_key(agent, timestamp, user_input, session_id="", source_event_id=None):
    if source_event_id:
        return f"{agent}|event:{source_event_id}|{timestamp or ''}"
    text = re.sub(r"\s+", " ", (user_input or "")).strip()
    digest = hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()
    # A stable event ID plus its timestamp survives a fork's inherited history.
    # Without one, retain session identity so simultaneous real inputs survive.
    return f"{agent}|session:{session_id}|{timestamp or ''}|{digest}"


def record_key(record):
    return make_key(record["agent"], record["timestamp"], record["user_input"],
                    record.get("session_id", ""), record.get("source_event_id"))


def legacy_record_key(record):
    return (record["agent"], record.get("session_id", ""),
            record["timestamp"][:19], norm_hash(record["user_input"]))


def iso_to_local(iso_str):
    if not iso_str:
        return None, None
    s = str(iso_str).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ldt = dt.astimezone(LOCAL_TZ)
        return ldt.strftime("%Y-%m-%d"), ldt.isoformat()
    except Exception:
        return None, None


def ms_to_local(ms):
    if not ms:
        return None, None
    try:
        ts = float(ms)
        if ts > 1e12:
            ts /= 1000.0
        ldt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(LOCAL_TZ)
        return ldt.strftime("%Y-%m-%d"), ldt.isoformat()
    except Exception:
        return None, None


def clean_snippet(text, limit=900):
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if len(text) <= limit:
        return text
    h = limit // 3
    return text[:h] + " ... " + text[-(limit - h - 5):]


def json_payload(text):
    """Read a structured question/reply embedded in a transcript wrapper."""
    start = re.search(r"[\[{]", text or "")
    if start:
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start.start():])
            return value
        except (ValueError, TypeError):
            pass
    return None


def popup_choices(prev_reply, user_input):
    context = json_payload(prev_reply)
    response = json_payload(user_input)
    questions = context.get("questions", []) if isinstance(context, dict) else []
    options = [option for question in questions if isinstance(question, dict)
               for option in question.get("options", []) if isinstance(option, dict)]
    replies = response if isinstance(response, list) else [response]
    answers = []
    for reply in replies:
        if isinstance(reply, dict):
            selected = reply.get("selectedOptionId", reply.get("option_id", reply.get("answer")))
            answers.extend(selected if isinstance(selected, list) else [selected])
    if not answers and response is None:
        answers = [re.sub(r"^A1:\s*", "", user_input).strip()]
    labels = {str(option.get("id", option.get("label", ""))): str(option.get("label", ""))
              for option in options}
    recommended = {key for key, label in labels.items() if "(Recommended)" in label}
    recommended.update(label for label in labels.values() if "(Recommended)" in label)
    known = set(labels) | set(labels.values())
    chosen = [str(answer).strip() for answer in answers if isinstance(answer, (str, int))]
    if chosen and all(answer in recommended for answer in chosen):
        return "agreed"
    if recommended and chosen and all(answer in known for answer in chosen):
        return "went_against"
    if chosen and all("(Recommended)" in answer for answer in chosen):
        return "agreed"
    return None


def classify_decision(prev_reply, user_input, input_kind):
    u = (user_input or "").strip()
    p = (prev_reply or "").strip()
    u_low = u.lower().strip()

    if input_kind == "goal":
        return "no_rec"
    if u_low in SKIP_EXACT or (len(u) <= 1 and u not in ("1", "2", "3", "4", "a", "b", "c", "A", "B", "C", "好", "行", "可")):
        return "skip"
    if PURE_Q_PAT.search(u) and not STANCE_PAT.search(u):
        return "skip"
    if u.endswith(("?", "？")) and len(u) < 42 and not STANCE_PAT.search(u) and not AGREE_PAT.search(u):
        return "skip"

    if input_kind == "popup_answer":
        selected = popup_choices(p, u)
        if selected:
            return selected
        # Free-form answers need their own explicit stance. An unmarked answer
        # does not establish that the user rejected a recommended option.
        if json_payload(u) is not None:
            return "no_rec"

    has_rec = bool(REC_PAT.search(p))
    if has_rec:
        if AGAINST_PAT.search(u):
            return "went_against"
        if AGREE_PAT.search(u):
            return "agreed"
    return "no_rec"


def collect_claude_code():
    records = []
    seen_uuids = set()
    seen_ts = set()
    seen_askq = set()
    seen_sids = set()

    for f in sorted(glob.glob(os.path.expanduser("~/.claude/projects/*/*.jsonl"))):
        ep = None
        rows = []
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        o = json.loads(line)
                    except Exception:
                        continue
                    if ep is None and o.get("entrypoint"):
                        ep = o["entrypoint"]
                    rows.append(o)
        except Exception:
            continue
        if ep == "sdk-cli":
            continue

        sid = os.path.basename(f).replace(".jsonl", "")
        seen_sids.add(sid)
        last_assistant = ""
        askq_prompts = {}

        for o in rows:
            t = o.get("type")
            if t == "assistant":
                c = o.get("message", {}).get("content")
                parts = []
                if isinstance(c, list):
                    for b in c:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "text" and b.get("text"):
                            parts.append(b["text"])
                        elif b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion":
                            tid = b.get("id")
                            qs = (b.get("input") or {}).get("questions") or []
                            if tid:
                                askq_prompts[tid] = json.dumps({"questions": qs}, ensure_ascii=False)
                elif isinstance(c, str):
                    parts.append(c)
                j = "\n".join(parts).strip()
                if j:
                    last_assistant = j
                continue

            if t != "user" or o.get("isMeta"):
                continue
            day, ts_local = iso_to_local(o.get("timestamp"))
            if not day:
                continue
            uid = o.get("uuid")
            c = o.get("message", {}).get("content")

            if isinstance(c, list):
                for b in c:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        tc = str(b.get("content", ""))
                        if any(m in tc for m in ("The user answered:", "Your questions have been answered:", "User has answered your questions:")):
                            tid = b.get("tool_use_id") or (day, ts_local[:16], norm_hash(tc))
                            if tid not in seen_askq:
                                seen_askq.add(tid)
                                prev_ctx = (askq_prompts.get(b.get("tool_use_id"), "") + "\n---\n" + last_assistant).strip()
                                records.append({
                                    "agent": "Claude Code",
                                    "session_id": sid,
                                    "date": day,
                                    "timestamp": ts_local,
                                    "input_kind": "popup_answer",
                                    "source_event_id": str(b.get("tool_use_id") or uid or "") or None,
                                    "prev_reply": clean_snippet(prev_ctx, 1000),
                                    "user_input": tc[:700],
                                })
                raw_txt = "\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text").strip()
            elif isinstance(c, str):
                raw_txt = c.strip()
            else:
                raw_txt = ""

            if not raw_txt:
                continue

            is_goal = False
            if "<command-name>/goal</command-name>" in raw_txt:
                is_goal = True
                m = re.search(r"<command-args>(.*?)</command-args>", raw_txt, re.DOTALL)
                cleaned = f"/goal {(m.group(1).strip() if m else '')}".strip()
            else:
                if raw_txt.startswith(AUTO_TAG_PREFIXES):
                    continue
                cleaned = TASK_NOTIF_RE.sub("", LOCAL_CMD_RE.sub("", SYS_REM_RE.sub("", raw_txt))).strip()
                if not cleaned or cleaned.startswith(AUTO_TAG_PREFIXES):
                    continue

            if (
                cleaned.startswith("This session is being continued from a previous conversation")
                or cleaned.startswith("<artifact-content-authored-by-others/>")
                or cleaned.startswith("[Request interrupted by user")
            ):
                continue

            if uid and uid in seen_uuids:
                continue
            hk = make_key("Claude Code", ts_local, cleaned[:700], sid, uid)
            if hk in seen_ts:
                continue
            if uid:
                seen_uuids.add(uid)
            seen_ts.add(hk)
            records.append({
                "agent": "Claude Code",
                "session_id": sid,
                "date": day,
                "timestamp": ts_local,
                "input_kind": "goal" if is_goal else "message",
                "source_event_id": uid,
                "prev_reply": clean_snippet(last_assistant, 900),
                "user_input": cleaned[:700],
            })

    # Fallback: CLI sessions pruned after 30 days still preserved in ~/.claude/history.jsonl
    hist_p = os.path.expanduser("~/.claude/history.jsonl")
    if os.path.exists(hist_p):
        cc_ts_prefix = {(r["timestamp"][:16], r["user_input"][:40]) for r in records}
        try:
            with open(hist_p, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        o = json.loads(line)
                    except Exception:
                        continue
                    sid = o.get("sessionId")
                    if not sid or sid in seen_sids:
                        continue
                    disp = (o.get("display") or "").strip()
                    if not disp:
                        continue
                    is_goal = disp.startswith("/goal")
                    if disp.startswith("/") and not is_goal:
                        continue
                    day, ts_local = ms_to_local(o.get("timestamp"))
                    if not day:
                        continue
                    if (ts_local[:16], disp[:40]) in cc_ts_prefix:
                        continue
                    hk = make_key("Claude Code", ts_local, disp[:700], sid)
                    if hk in seen_ts:
                        continue
                    seen_ts.add(hk)
                    records.append({
                        "agent": "Claude Code",
                        "session_id": sid,
                        "date": day,
                        "timestamp": ts_local,
                        "input_kind": "goal" if is_goal else "cli_history",
                        "prev_reply": "",
                        "user_input": disp[:700],
                    })
        except Exception:
            pass

    return records


CODEX_HISTORY_CACHE = {}


def read_codex_history_thread(connection, thread_id, order_column, event_column, turn_column="NULL"):
    rows = connection.execute(
        f"SELECT item_type, created_at_ms, item_json, {event_column}, {turn_column} FROM thread_items "
        "WHERE thread_id=? AND item_type IN ('userMessage','agentMessage') "
        f"ORDER BY {order_column} ASC",
        (thread_id,),
    )
    records = []
    last_agent = ""
    for item_type, created_ms, item_json, item_id, turn_id in rows:
        try:
            obj = json.loads(item_json)
        except (ValueError, TypeError):
            continue
        if not isinstance(obj, dict):
            continue
        content = obj.get("content") or []
        if isinstance(content, str):
            text = content
        else:
            text = "\n".join(
                block.get("text", "") for block in content
                if isinstance(block, dict) and block.get("type") in ("text", "input_text", "output_text")
            )
        if item_type == "agentMessage":
            last_agent = (obj.get("text") or text or last_agent).strip()
            continue
        text = BROWSER_CTX_RE.sub("", text).strip()
        if not text or text.startswith("<heartbeat>"):
            continue
        day, timestamp = ms_to_local(created_ms)
        if not day:
            continue
        source_event_id = obj.get("id") or item_id
        if source_event_id and turn_id:
            source_event_id = f"turn:{turn_id}:item:{source_event_id}"
        records.append({
            "agent": "Codex", "session_id": thread_id,
            "date": day, "timestamp": timestamp,
            "input_kind": "popup_answer" if text.startswith("<send_user_message_question_reply>") else "message",
            "source_event_id": source_event_id,
            "prev_reply": clean_snippet(last_agent, 900),
            "user_input": text[:700],
        })
    return records


def collect_codex():
    records = []
    root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    cx_db = latest_codex_database(root, "state")
    th_db = latest_codex_database(root, "thread_history")
    seen_keys = set()
    history_tids = set()
    excluded_tids = set()

    # The state index and transcript history can arrive independently.
    if cx_db is not None:
        try:
            with closing(open_database_readonly(cx_db)) as connection:
                columns = {row[1] for row in connection.execute("PRAGMA table_info(threads)")}
                source_column = "source" if "source" in columns else "NULL"
                origin_column = "originator" if "originator" in columns else "NULL"
                for tid, source, originator in connection.execute(
                    f"SELECT id, {source_column}, {origin_column} FROM threads"
                ):
                    if automated_codex_session(source, originator):
                        excluded_tids.add(tid)
        except (sqlite3.Error, OSError):
            pass

    if th_db is not None:
        try:
            with closing(open_database_readonly(th_db)) as connection:
                columns = {row[1] for row in connection.execute("PRAGMA table_info(thread_items)")}
                order_column = "rollout_ordinal" if "rollout_ordinal" in columns else "created_at_ms"
                event_column = "item_id" if "item_id" in columns else "NULL"
                turn_column = "turn_id" if "turn_id" in columns else "NULL"
                # updated_at_ordinal changes for in-place event revisions, including
                # SQLite WAL writes. A file modification-time cache would miss them.
                update_column = "updated_at_ordinal" if "updated_at_ordinal" in columns else None
                if update_column:
                    human_threads = {row[0] for row in connection.execute(
                        "SELECT DISTINCT thread_id FROM thread_items WHERE item_type='userMessage'"
                    )}
                    # The update-page index can cover this query without loading
                    # large tool result JSON just to inspect a thread's signature.
                    thread_signatures = connection.execute(
                        f"SELECT thread_id, COUNT(*), MAX({update_column}) "
                        "FROM thread_items GROUP BY thread_id"
                    ).fetchall()
                else:
                    thread_signatures = [(row[0], None, None) for row in connection.execute(
                        "SELECT DISTINCT thread_id FROM thread_items WHERE item_type='userMessage'"
                    )]
                    human_threads = {row[0] for row in thread_signatures}
                for tid, row_count, revision in sorted(thread_signatures):
                    if tid in excluded_tids or tid not in human_threads:
                        continue
                    signature = (row_count, revision)
                    cache_key = (str(th_db.resolve()), tid)
                    cached = CODEX_HISTORY_CACHE.get(cache_key)
                    if update_column and cached and cached[0] == signature:
                        thread_records = cached[1]
                    else:
                        thread_records = read_codex_history_thread(connection, tid, order_column, event_column, turn_column)
                        if update_column:
                            CODEX_HISTORY_CACHE[cache_key] = (signature, thread_records)
                    for record in thread_records:
                        key = record_key(record)
                        if key not in seen_keys:
                            seen_keys.add(key)
                            records.append(dict(record))
                    history_tids.add(tid)
        except (sqlite3.Error, OSError):
            pass

    # Standalone CLI installations may have JSONL sessions and no history DB.
    for filepath in sorted((root / "sessions").rglob("*.jsonl")):
        basename = filepath.stem
        parts = basename.split("-")
        tid = "-".join(parts[-5:]) if len(parts) >= 5 else basename
        if tid in history_tids or tid in excluded_tids:
            continue
        last_agent = ""
        try:
            with filepath.open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict):
                        continue
                    payload = row.get("payload") or {}
                    if not isinstance(payload, dict):
                        continue
                    if row.get("type") == "session_meta":
                        tid = payload.get("id") or tid
                        if tid in history_tids or tid in excluded_tids or automated_codex_session(
                            payload.get("source"), payload.get("originator")
                        ):
                            break
                    elif row.get("type") == "event_msg":
                        event_type = payload.get("type")
                        if event_type == "agent_message" and payload.get("message"):
                            last_agent = str(payload["message"]).strip()
                        elif event_type == "user_message" and payload.get("message"):
                            text = BROWSER_CTX_RE.sub("", str(payload["message"])).strip()
                            if not text or text.startswith("<heartbeat>"):
                                continue
                            day, timestamp = iso_to_local(row.get("timestamp"))
                            if not day:
                                continue
                            source_event_id = payload.get("id") or row.get("id")
                            key = make_key("Codex", timestamp, text[:700], tid, source_event_id)
                            if key in seen_keys:
                                continue
                            seen_keys.add(key)
                            records.append({
                                "agent": "Codex", "session_id": tid,
                                "date": day, "timestamp": timestamp,
                                "input_kind": "popup_answer" if text.startswith("<send_user_message_question_reply>") else "message",
                                "source_event_id": source_event_id,
                                "prev_reply": clean_snippet(last_agent, 900),
                                "user_input": text[:700],
                            })
        except OSError:
            continue

    return records


def parse_agy_transcript(filepath, agent_name, seen_keys, default_kind="message"):
    out = []
    cid = brain_conversation_id(filepath)
    steps = []
    try:
        with open(filepath, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    steps.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return out

    last_assistant = ""
    pending_askq = None

    for o in steps:
        t = o.get("type")
        if t == "PLANNER_RESPONSE":
            resp = o.get("response") or o.get("content") or ""
            if isinstance(resp, str) and resp.strip():
                last_assistant = resp.strip()
            for tc in o.get("tool_calls") or []:
                name = tc.get("name")
                args = tc.get("args") or tc.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {}
                if name == "notify_user" and args.get("Message"):
                    last_assistant = str(args["Message"]).strip()
                elif name == "ask_question":
                    qs = args.get("questions") or []
                    if isinstance(qs, str):
                        try:
                            qs = json.loads(qs)
                        except Exception:
                            qs = []
                    pending_askq = "\n".join(
                        f"Q: {q.get('question','')} | Options: {q.get('options',[])}"
                        for q in qs if isinstance(q, dict)
                    )
        elif t == "GENERIC" and pending_askq:
            content = str(o.get("content") or "")
            if re.search(r"\nA1:\s*", content):
                ans = "A1: " + content.split("\nA1:", 1)[1].strip()
                day, ts_local = iso_to_local(o.get("created_at"))
                if day:
                    source_event_id = str(o.get("id") or "") or None
                    hk = make_key(agent_name, ts_local, ans[:700], cid, source_event_id)
                    if hk not in seen_keys:
                        seen_keys.add(hk)
                        out.append({
                            "agent": agent_name,
                            "session_id": cid,
                            "date": day,
                            "timestamp": ts_local,
                            "input_kind": "popup_answer",
                            "source_event_id": source_event_id,
                            "prev_reply": clean_snippet((pending_askq + "\n---\n" + last_assistant).strip(), 1000),
                            "user_input": ans[:700],
                        })
                pending_askq = None
        elif t == "USER_INPUT" and o.get("source") == "USER_EXPLICIT":
            pending_askq = None
            raw = str(o.get("content") or "")
            m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", raw, re.DOTALL)
            txt = re.sub(r"^\s*<USER_REQUEST>\s*", "", (m.group(1) if m else raw)).strip()
            if not txt or txt.startswith(("Continue work from the prior Orca session", "The saved chat history below provides context")):
                continue
            day, ts_local = iso_to_local(o.get("created_at"))
            if not day:
                continue
            source_event_id = str(o.get("id") or "") or None
            hk = make_key(agent_name, ts_local, txt[:700], cid, source_event_id)
            if hk in seen_keys:
                continue
            seen_keys.add(hk)
            out.append({
                "agent": agent_name,
                "session_id": cid,
                "date": day,
                "timestamp": ts_local,
                "input_kind": "goal" if txt.startswith("/goal") else default_kind,
                "source_event_id": source_event_id,
                "prev_reply": clean_snippet(last_assistant, 900),
                "user_input": txt[:700],
            })
    return out


def parse_agy_db_fallback(db_path, agent_name, cid, seen_keys):
    out = []
    try:
        con = open_database_readonly(db_path)
        try:
            if con.execute("SELECT COUNT(*) FROM parent_references").fetchone()[0] > 0:
                con.close()
                return out
        except Exception:
            pass
        rows = con.execute("SELECT idx, metadata, step_payload FROM steps WHERE step_type = 14 ORDER BY idx ASC").fetchall()
        con.close()
    except Exception:
        return out
    fb_ldt = datetime.fromtimestamp(os.path.getmtime(db_path), tz=timezone.utc).astimezone(LOCAL_TZ)
    for idx, meta, pay in rows:
        p_txt = pay.decode("utf-8", errors="ignore") if isinstance(pay, bytes) else str(pay)
        m = re.search(r"[0-9a-f]{32}\s*[^\w\u4e00-\u9fff]*(.+)", p_txt, re.DOTALL)
        raw = m.group(1) if m else p_txt
        clean = re.sub(r"\s+", " ", re.sub(r"[^\x20-\x7e\u4e00-\u9fff\n\r\t，。？！：；、（）【】《》“”‘’]+", " ", raw)).strip()
        if not clean:
            continue
        m_txt = meta.decode("utf-8", errors="ignore") if isinstance(meta, bytes) else str(meta)
        ts_m = re.search(r"20\d\d-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", m_txt)
        dt = datetime.fromisoformat(ts_m.group(0)).replace(tzinfo=timezone.utc).astimezone(LOCAL_TZ) if ts_m else fb_ldt
        day, ts_local = dt.strftime("%Y-%m-%d"), dt.isoformat(timespec="seconds")
        source_event_id = f"{cid}:step:{idx}"
        hk = make_key(agent_name, ts_local, clean[:700], cid, source_event_id)
        if hk in seen_keys:
            continue
        seen_keys.add(hk)
        out.append({
            "agent": agent_name,
            "session_id": cid,
            "date": day,
            "timestamp": ts_local,
            "input_kind": "cli_db" if agent_name == "Antigravity" else "message",
            "source_event_id": source_event_id,
            "prev_reply": "",
            "user_input": clean[:700],
        })
    return out


def collect_antigravity():
    records = []
    seen_keys = set()
    seen_cids = set()

    agy_db = os.path.expanduser("~/.gemini/antigravity/conversation_summaries.db")
    sum_meta = {}
    parents = {}
    if os.path.exists(agy_db):
        try:
            con = open_database_readonly(agy_db)
            parents = dict(con.execute("SELECT conversation_id, parent_id FROM conversation_parents").fetchall())
            sum_meta = {r[0]: (r[1], r[2]) for r in con.execute("SELECT conversation_id, parent_conversation_id, agent_name FROM conversation_summaries").fetchall()}
            con.close()
        except Exception:
            pass

    for pattern in [
        "~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl",
        "~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript.jsonl",
    ]:
        for f in sorted(glob.glob(os.path.expanduser(pattern))):
            cid = brain_conversation_id(f)
            seen_cids.add(cid)
            # Exclude automated subagents, keep root conversations + human Side Chats
            if cid in sum_meta and sum_meta[cid][1]:
                continue
            is_side = bool(parents.get(cid) or (cid in sum_meta and sum_meta[cid][0]))
            records.extend(parse_agy_transcript(f, "Antigravity", seen_keys, default_kind="side_chat" if is_side else "message"))

    for db in sorted(glob.glob(os.path.expanduser("~/.gemini/antigravity-cli/conversations/*.db"))):
        cid = os.path.basename(db).replace(".db", "")
        if cid not in seen_cids:
            records.extend(parse_agy_db_fallback(db, "Antigravity", cid, seen_keys))

    return records


def collect_orca():
    records = []
    seen_item_ids = set()
    seen_keys = set()
    seen_cids = set()

    orca_root = application_support_directory("orca")
    orca_db = os.path.join(orca_root, "agent-session-domain.db")
    if os.path.exists(orca_db):
        try:
            con = open_database_readonly(orca_db)
            for (sid, rec_j) in con.execute("SELECT session_id, record_json FROM agent_session_records"):
                try:
                    rec = json.loads(rec_j)
                    hc = rec.get("providerHandleChain") or []
                    if hc and hc[-1].get("handle", {}).get("nativeId"):
                        seen_cids.add(hc[-1]["handle"]["nativeId"])
                except Exception:
                    pass
                rows = con.execute(
                    "SELECT kind, message_role, payload_json FROM journal_items WHERE session_id=? AND kind IN ('message','question') ORDER BY sequence ASC, ordinal ASC",
                    (sid,),
                ).fetchall()
                last_assistant = ""
                for kind, role, pj in rows:
                    try:
                        p = json.loads(pj)
                    except Exception:
                        continue
                    iid = p.get("itemId")
                    body = p.get("body") or {}
                    if kind == "message" and role == "assistant":
                        txt = "\n".join(b.get("text", "") for b in (body.get("blocks") or []) if isinstance(b, dict) and b.get("type") == "text").strip()
                        if txt:
                            last_assistant = txt
                    elif kind == "message" and role == "user":
                        if iid and iid in seen_item_ids:
                            continue
                        if iid:
                            seen_item_ids.add(iid)
                        txt = "\n".join(b.get("text", "") for b in (body.get("blocks") or []) if isinstance(b, dict) and b.get("type") == "text").strip()
                        if not txt or txt.startswith(("Continue work from the prior Orca session", "The saved chat history below provides context")):
                            continue
                        obs = p.get("observedAt")
                        if not obs and iid and iid.startswith("orca:"):
                            try:
                                obs = int(iid.split(":")[1].split("-")[0])
                            except Exception:
                                obs = None
                        day, ts_local = ms_to_local(obs)
                        if not day:
                            continue
                        hk = make_key("Orca", ts_local, txt[:700], sid, iid)
                        if hk in seen_keys:
                            continue
                        seen_keys.add(hk)
                        records.append({
                            "agent": "Orca",
                            "session_id": sid,
                            "date": day,
                            "timestamp": ts_local,
                            "input_kind": "message",
                            "source_event_id": iid,
                            "prev_reply": clean_snippet(last_assistant, 900),
                            "user_input": txt[:700],
                        })
            con.close()
        except Exception:
            pass

    for f in sorted(glob.glob(os.path.join(orca_root, "agy-sessions", "*", "brain", "*", ".system_generated", "logs", "transcript.jsonl"))):
        cid = brain_conversation_id(f)
        if cid in seen_cids:
            continue
        seen_cids.add(cid)
        records.extend(parse_agy_transcript(f, "Orca", seen_keys))

    for db in sorted(glob.glob(os.path.join(orca_root, "agy-sessions", "*", "conversations", "*.db"))):
        cid = os.path.basename(db).replace(".db", "")
        if cid in seen_cids:
            continue
        records.extend(parse_agy_db_fallback(db, "Orca", cid, seen_keys))

    return records


def refresh_records():
    with REFRESH_LOCK:
        os.makedirs(DATA_DIR, exist_ok=True)
        existing = {}
        legacy_aliases = {}
        max_id = -1
        changed = False

        if os.path.exists(RECORDS_PATH):
            with open(RECORDS_PATH, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(record, dict) or not all(
                        isinstance(record.get(field), str)
                        for field in ("agent", "timestamp", "date", "user_input")
                    ):
                        continue
                    key = record_key(record)
                    existing[key] = record
                    if not record.get("source_event_id"):
                        legacy_aliases.setdefault(legacy_record_key(record), []).append(key)
                    if isinstance(record.get("id"), int):
                        max_id = max(max_id, record["id"])

        fresh = collect_claude_code() + collect_codex() + collect_antigravity() + collect_orca()
        added = 0
        for incoming in fresh:
            record = dict(incoming)
            key = record_key(record)
            previous = existing.get(key)
            if previous is None:
                # Upgrade the one legacy cached event matching this source event.
                # Further identical messages remain distinct by time or event ID.
                candidates = legacy_aliases.get(legacy_record_key(record), [])
                for old_key in candidates:
                    old = existing.get(old_key)
                    if old is not None and old["user_input"] == record["user_input"]:
                        previous = existing.pop(old_key)
                        break
            if previous is None:
                max_id += 1
                record["id"] = max_id
                added += 1
            else:
                record = dict(previous, **record)
            existing[key] = record
            if record != previous:
                changed = True

        # Existing events whose source files have expired retain their history,
        # and receive the current classifier just like newly collected events.
        for record in existing.values():
            label = classify_decision(
                record.get("prev_reply", ""), record["user_input"],
                record.get("input_kind", "message"),
            )
            if record.get("label") != label or record.get("classification_version") != CLASSIFICATION_VERSION:
                record["label"] = label
                record["classification_version"] = CLASSIFICATION_VERSION
                changed = True

        all_recs = sorted(existing.values(), key=lambda item: (item["timestamp"], item["agent"], item.get("id", 0)))
        if changed or not os.path.exists(RECORDS_PATH):
            temp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", newline="\n", dir=DATA_DIR,
                    prefix="records-", suffix=".tmp", delete=False,
                ) as output:
                    temp_path = output.name
                    for record in all_recs:
                        output.write(json.dumps(record, ensure_ascii=False) + "\n")
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temp_path, RECORDS_PATH)
            finally:
                if temp_path and os.path.exists(temp_path):
                    os.unlink(temp_path)

        return all_recs, added


if __name__ == "__main__":
    recs, added = refresh_records()
    print(f"Refreshed: total={len(recs)}, newly_added={added}")
