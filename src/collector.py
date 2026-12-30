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
from datetime import datetime, timezone

LOCAL_TZ = datetime.now().astimezone().tzinfo
DATA_DIR = os.environ.get(
    "AGENT_HUD_DATA_DIR",
    os.path.expanduser("~/Library/Application Support/AgentDecisionsHUD"),
)
RECORDS_PATH = os.path.join(DATA_DIR, "records.jsonl")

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
    r"^(ok|okay|yes|yep|yeah|sure|good|sounds good|lgtm|1|a|option 1|option a|go ahead|proceed|approved?|do it|agreed|let's do (that|it|this)|"
    r"同意|可以|好|好的|行|允许|批准|按你说的|就按这个|采用|接受|走推荐|走方案\s*[a1]|方案\s*[a1]|就选推荐|选推荐|按推荐)",
    re.IGNORECASE,
)

AGAINST_PAT = re.compile(
    r"(不用|不要|不采纳|拒绝|反对|不行|我坚持|不推荐|别用|改用|换成|换方案|走方案\s*[b2c3d4]|方案\s*[b2c3d4]|"
    r"\b(instead|don't|do not|reject|no,|nope|rather|option [b2c3d4]|not that|override|disagree)\b)",
    re.IGNORECASE,
)


def norm_hash(text):
    s = (text or "").strip()
    if s.endswith(" [truncated]"):
        s = s[:-12].strip()
    s = re.sub(r"\s+", " ", s)[:500]
    return hashlib.sha1(s.encode("utf-8", "ignore")).hexdigest()[:16]


def make_key(agent, timestamp, user_input):
    return f"{agent}|{(timestamp or '')[:19]}|{norm_hash(user_input)}"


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
        return ldt.strftime("%Y-%m-%d"), ldt.isoformat(timespec="seconds")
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
        return ldt.strftime("%Y-%m-%d"), ldt.isoformat(timespec="seconds")
    except Exception:
        return None, None


def clean_snippet(text, limit=900):
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if len(text) <= limit:
        return text
    h = limit // 3
    return text[:h] + " ... " + text[-(limit - h - 5):]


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

    if input_kind == "popup_answer" and "(Recommended)" in p:
        if "(Recommended)" in u:
            return "agreed"
        return "went_against"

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
            with open(f, errors="replace") as fh:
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
                            ql = [
                                f"Q: {q.get('question','')} | Options: {[opt.get('label','') for opt in (q.get('options') or [])]}"
                                for q in qs
                            ]
                            if tid:
                                askq_prompts[tid] = "\n".join(ql)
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
            hk = (ts_local[:19], norm_hash(cleaned))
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
                "prev_reply": clean_snippet(last_assistant, 900),
                "user_input": cleaned[:700],
            })

    # Fallback: CLI sessions pruned after 30 days still preserved in ~/.claude/history.jsonl
    hist_p = os.path.expanduser("~/.claude/history.jsonl")
    if os.path.exists(hist_p):
        cc_ts_prefix = {(r["timestamp"][:16], r["user_input"][:40]) for r in records}
        try:
            with open(hist_p, errors="replace") as fh:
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
                    hk = (ts_local[:19], norm_hash(disp))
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


def collect_codex():
    records = []
    cx_db = os.path.expanduser("~/.codex/state_5.sqlite")
    th_db = os.path.expanduser("~/.codex/thread_history_1.sqlite")
    seen_keys = set()
    th_tids = set()
    excluded_tids = set()

    if os.path.exists(cx_db) and os.path.exists(th_db):
        try:
            con_s = sqlite3.connect(f"file:{cx_db}?mode=ro", uri=True)
            con_h = sqlite3.connect(f"file:{th_db}?mode=ro", uri=True)

            keep_tids = set()
            known_tids = set()
            for tid, src, orig in con_s.execute("SELECT id, source, originator FROM threads"):
                known_tids.add(tid)
                is_sub = bool(src and src.startswith('{"subagent"'))
                if src == "exec" or is_sub or orig in ("codex_exec", "codex_python_sdk"):
                    excluded_tids.add(tid)
                else:
                    keep_tids.add(tid)

            for (tid,) in con_h.execute("SELECT DISTINCT thread_id FROM thread_items WHERE item_type='userMessage'"):
                th_tids.add(tid)
                if tid not in known_tids:
                    keep_tids.add(tid)

            for tid in sorted(keep_tids):
                rows = con_h.execute(
                    "SELECT item_type, created_at_ms, item_json FROM thread_items WHERE thread_id=? AND item_type IN ('userMessage','agentMessage') ORDER BY rollout_ordinal ASC",
                    (tid,),
                ).fetchall()
                last_agent = ""
                for itype, cms, ij in rows:
                    try:
                        obj = json.loads(ij)
                    except Exception:
                        continue
                    if itype == "agentMessage":
                        txt = obj.get("text", "")
                        if not txt and isinstance(obj.get("content"), list):
                            txt = "\n".join(b.get("text", "") for b in obj["content"] if isinstance(b, dict))
                        if txt and txt.strip():
                            last_agent = txt.strip()
                    elif itype == "userMessage":
                        parts = [b.get("text", "") for b in (obj.get("content") or []) if isinstance(b, dict) and b.get("type") in ("text", "input_text")]
                        txt = BROWSER_CTX_RE.sub("", "\n".join(parts)).strip()
                        if not txt or txt.startswith("<heartbeat>"):
                            continue
                        is_popup = txt.startswith("<send_user_message_question_reply>")
                        day, ts_local = ms_to_local(cms)
                        if not day:
                            continue
                        hk = (ts_local[:19], norm_hash(txt))
                        if hk in seen_keys:
                            continue
                        seen_keys.add(hk)
                        records.append({
                            "agent": "Codex",
                            "session_id": tid,
                            "date": day,
                            "timestamp": ts_local,
                            "input_kind": "popup_answer" if is_popup else "message",
                            "prev_reply": clean_snippet(last_agent, 900),
                            "user_input": txt[:700],
                        })
            con_s.close()
            con_h.close()
        except Exception:
            pass

    # Fallback: plain JSONL sessions (e.g., standalone Codex CLI without SQLite history)
    for f in sorted(glob.glob(os.path.expanduser("~/.codex/sessions/**/*.jsonl"), recursive=True)):
        bn = os.path.basename(f).replace(".jsonl", "")
        parts = bn.split("-")
        tid = "-".join(parts[-5:]) if len(parts) >= 5 else bn
        if tid in th_tids or tid in excluded_tids:
            continue
        last_agent = ""
        try:
            with open(f, errors="replace") as fh:
                for line in fh:
                    try:
                        o = json.loads(line)
                    except Exception:
                        continue
                    t = o.get("type")
                    p = o.get("payload") or {}
                    if t == "session_meta":
                        if p.get("source") == "exec" or isinstance(p.get("source"), dict) or p.get("originator") in ("codex_exec", "codex_python_sdk"):
                            break
                    elif t == "event_msg" and isinstance(p, dict):
                        pt = p.get("type")
                        if pt == "agent_message" and p.get("message"):
                            last_agent = str(p["message"]).strip()
                        elif pt == "user_message" and p.get("message"):
                            txt = BROWSER_CTX_RE.sub("", str(p["message"])).strip()
                            if not txt or txt.startswith("<heartbeat>"):
                                continue
                            day, ts_local = iso_to_local(o.get("timestamp"))
                            if not day:
                                continue
                            hk = (ts_local[:19], norm_hash(txt))
                            if hk in seen_keys:
                                continue
                            seen_keys.add(hk)
                            records.append({
                                "agent": "Codex",
                                "session_id": tid,
                                "date": day,
                                "timestamp": ts_local,
                                "input_kind": "popup_answer" if txt.startswith("<send_user_message_question_reply>") else "message",
                                "prev_reply": clean_snippet(last_agent, 900),
                                "user_input": txt[:700],
                            })
        except Exception:
            continue

    return records


def parse_agy_transcript(filepath, agent_name, seen_keys, default_kind="message"):
    out = []
    cid = filepath.split("/brain/")[1].split("/")[0]
    steps = []
    try:
        with open(filepath, errors="replace") as fh:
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
                    hk = (day, ts_local[:16], norm_hash(ans))
                    if hk not in seen_keys:
                        seen_keys.add(hk)
                        out.append({
                            "agent": agent_name,
                            "session_id": cid,
                            "date": day,
                            "timestamp": ts_local,
                            "input_kind": "popup_answer",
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
            hk = (ts_local[:19], norm_hash(txt))
            if hk in seen_keys:
                continue
            seen_keys.add(hk)
            out.append({
                "agent": agent_name,
                "session_id": cid,
                "date": day,
                "timestamp": ts_local,
                "input_kind": "goal" if txt.startswith("/goal") else default_kind,
                "prev_reply": clean_snippet(last_assistant, 900),
                "user_input": txt[:700],
            })
    return out


def parse_agy_db_fallback(db_path, agent_name, cid, seen_keys):
    out = []
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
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
        hk = (ts_local[:19], norm_hash(clean))
        if hk in seen_keys:
            continue
        seen_keys.add(hk)
        out.append({
            "agent": agent_name,
            "session_id": cid,
            "date": day,
            "timestamp": ts_local,
            "input_kind": "cli_db" if agent_name == "Antigravity" else "message",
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
            con = sqlite3.connect(f"file:{agy_db}?mode=ro&immutable=1", uri=True)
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
            cid = f.split("/brain/")[1].split("/")[0]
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

    orca_db = os.path.expanduser("~/Library/Application Support/orca/agent-session-domain.db")
    if os.path.exists(orca_db):
        try:
            con = sqlite3.connect(f"file:{orca_db}?mode=ro", uri=True)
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
                        hk = (ts_local[:19], norm_hash(txt))
                        if hk in seen_keys:
                            continue
                        seen_keys.add(hk)
                        records.append({
                            "agent": "Orca",
                            "session_id": sid,
                            "date": day,
                            "timestamp": ts_local,
                            "input_kind": "message",
                            "prev_reply": clean_snippet(last_assistant, 900),
                            "user_input": txt[:700],
                        })
            con.close()
        except Exception:
            pass

    existing_dh = {(r["date"], norm_hash(r["user_input"])) for r in records}
    for f in sorted(glob.glob(os.path.expanduser("~/Library/Application Support/orca/agy-sessions/*/brain/*/.system_generated/logs/transcript.jsonl"))):
        cid = f.split("/brain/")[1].split("/")[0]
        seen_cids.add(cid)
        for r in parse_agy_transcript(f, "Orca", seen_keys):
            dh = (r["date"], norm_hash(r["user_input"]))
            if dh not in existing_dh:
                records.append(r)
                existing_dh.add(dh)

    for db in sorted(glob.glob(os.path.expanduser("~/Library/Application Support/orca/agy-sessions/*/conversations/*.db"))):
        cid = os.path.basename(db).replace(".db", "")
        if cid in seen_cids:
            continue
        for r in parse_agy_db_fallback(db, "Orca", cid, seen_keys):
            dh = (r["date"], norm_hash(r["user_input"]))
            if dh not in existing_dh:
                records.append(r)
                existing_dh.add(dh)

    return records


def refresh_records():
    os.makedirs(DATA_DIR, exist_ok=True)
    existing = {}
    existing_day_hash = {}
    max_id = -1

    if os.path.exists(RECORDS_PATH):
        with open(RECORDS_PATH, errors="replace") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                k = make_key(r["agent"], r["timestamp"], r["user_input"])
                existing[k] = r
                existing_day_hash[(r["agent"], r["date"], norm_hash(r["user_input"]))] = r
                if isinstance(r.get("id"), int) and r["id"] > max_id:
                    max_id = r["id"]

    fresh = collect_claude_code() + collect_codex() + collect_antigravity() + collect_orca()
    added = 0
    for r in fresh:
        k = make_key(r["agent"], r["timestamp"], r["user_input"])
        dh = (r["agent"], r["date"], norm_hash(r["user_input"]))
        if k in existing or dh in existing_day_hash:
            continue
        max_id += 1
        r["id"] = max_id
        r["label"] = classify_decision(r.get("prev_reply", ""), r.get("user_input", ""), r.get("input_kind", "message"))
        existing[k] = r
        existing_day_hash[dh] = r
        added += 1

    all_recs = sorted(existing.values(), key=lambda x: (x["timestamp"], x["agent"], x.get("id", 0)))
    if added > 0 or not os.path.exists(RECORDS_PATH):
        tmp = RECORDS_PATH + ".tmp"
        with open(tmp, "w") as out_f:
            for r in all_recs:
                out_f.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, RECORDS_PATH)

    return all_recs, added


if __name__ == "__main__":
    recs, added = refresh_records()
    print(f"Refreshed: total={len(recs)}, newly_added={added}")
