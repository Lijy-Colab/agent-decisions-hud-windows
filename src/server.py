#!/usr/bin/env python3
"""
Localhost dashboard server for Agent Decisions HUD (http://127.0.0.1:8790).
100% local, zero telemetry, zero external dependencies.
"""
import json
import os
import sys
import threading
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collector
import autonomy

HOST = "127.0.0.1"
PORT = int(os.environ.get("AGENT_HUD_PORT", "8790"))
LOCAL_TZ = datetime.now().astimezone().tzinfo
AGENTS = ["Claude Code", "Antigravity", "Codex", "Orca"]

STATE_LOCK = threading.Lock()
REFRESH_LOCK = threading.Lock()
CACHED_STATS = None
APP_VERSION = "1.1.0-windows"


def build_stats(records, autonomy_stats=None):
    today_iso = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d")
    eff_dates = [r["date"] for r in records if r.get("label") != "skip" and r.get("date")]
    if autonomy_stats:
        eff_dates.extend(autonomy_stats.get("daily", {}))
    d0 = date.fromisoformat(min(eff_dates)) if eff_dates else date.fromisoformat(today_iso)
    d1 = max(date.fromisoformat(max(eff_dates)), date.fromisoformat(today_iso)) if eff_dates else date.fromisoformat(today_iso)

    days = []
    cur = d0
    while cur <= d1:
        days.append(cur.isoformat())
        cur += timedelta(days=1)

    daily = {d: {a: [0, 0, 0, 0] for a in AGENTS} for d in days}
    lbl_idx = {"no_rec": 0, "went_against": 1, "agreed": 2, "skip": 3}

    recent_decisions = []
    for r in records:
        d = r.get("date")
        a = r.get("agent")
        l = r.get("label", "no_rec")
        if d in daily and a in daily[d]:
            daily[d][a][lbl_idx.get(l, 0)] += 1
        if l != "skip":
            recent_decisions.append({
                "ts": r.get("timestamp", ""),
                "date": d,
                "agent": a,
                "kind": r.get("input_kind", "message"),
                "label": l,
                "text": (r.get("user_input") or "").replace("\n", " ")[:120],
            })

    recent_decisions = recent_decisions[-30:][::-1]
    today_counts = {a: daily[today_iso][a] for a in AGENTS}
    today_eff = sum(c[0] + c[1] + c[2] for c in today_counts.values())

    stats = {
        "updated_at": datetime.now(LOCAL_TZ).isoformat(timespec="seconds"),
        "today": today_iso,
        "today_summary": {
            "eff": today_eff,
            "no_rec": sum(c[0] for c in today_counts.values()),
            "went_against": sum(c[1] for c in today_counts.values()),
            "agreed": sum(c[2] for c in today_counts.values()),
            "by_agent": {a: today_counts[a][0] + today_counts[a][1] + today_counts[a][2] for a in AGENTS},
        },
        "agents": AGENTS,
        "days": days,
        "daily": daily,
        "total_records": len(records),
        "recent": recent_decisions,
    }
    if autonomy_stats is not None:
        stats["autonomy"] = autonomy_stats
    return stats


def load_cached_records_fast():
    recs = []
    if os.path.exists(collector.RECORDS_PATH):
        with open(collector.RECORDS_PATH, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    recs.append(json.loads(line))
                except Exception:
                    continue
    return recs


def do_refresh():
    global CACHED_STATS
    with REFRESH_LOCK:
        recs, added = collector.refresh_records()
        try:
            auto_stats = autonomy.refresh_stats()
        except Exception:
            auto_stats = autonomy.load_cached_stats()
            auto_stats["available"] = False
            auto_stats["error"] = "Automatic activity could not be refreshed."
        stats = build_stats(recs, auto_stats)
        stats["newly_added"] = added
        with STATE_LOCK:
            CACHED_STATS = stats
        return stats


def background_loop(stop_event):
    while not stop_event.wait(90):
        try:
            do_refresh()
        except Exception:
            pass


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Daily Effective Decisions — Coding Agents HUD</title>
<style>
  :root {
    --bg: #f8f9fb; --card: #ffffff; --muted: #eef0f4; --fg: #181a1f; --sub: #5f6368;
    --border: #e4e7ec; --hover: #e9edf3; --popover: #18181b; --popover-fg: #fafafa;
    --axis: #5f6368; --grid: #eaecf0;
  }
  [data-theme="dark"] {
    --bg: #111317; --card: #191c22; --muted: #22262e; --fg: #f3f4f6; --sub: #9ca3af;
    --border: #2a2f3a; --hover: #2d3340; --popover: #0b0d10; --popover-fg: #f9fafb;
    --axis: #6b7280; --grid: #252932;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, "SF Pro Display", "Helvetica Neue", Arial, sans-serif;
    background: var(--bg); color: var(--fg); line-height: 1.45; -webkit-font-smoothing: antialiased;
  }
  .app { max-width: 1080px; margin: 0 auto; padding: 22px 24px 36px; }
  .top-bar { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 16px; }
  .title { font-size: 22px; font-weight: 700; letter-spacing: -0.02em; }
  .subtitle { font-size: 13px; color: var(--sub); margin-top: 2px; }
  .top-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .today-badge {
    display: inline-flex; align-items: center; gap: 6px;
    background: rgba(26,115,232,0.12); color: #1a73e8;
    font-size: 12.5px; font-weight: 600; padding: 5px 11px; border-radius: 999px;
  }
  [data-theme="dark"] .today-badge { background: rgba(138,180,248,0.16); color: #8ab4f8; }
  .live-dot { width: 7px; height: 7px; border-radius: 50%; background: #22c55e; display: inline-block; }
  .btn {
    border: 1px solid var(--border); background: var(--card); color: var(--fg);
    font-size: 12px; font-weight: 500; padding: 6px 11px; border-radius: 8px;
    cursor: pointer; font-family: inherit; transition: background 0.12s;
  }
  .btn:hover { background: var(--hover); }
  .btn-primary { background: #1a73e8; color: #fff; border-color: #1a73e8; }
  .btn-primary:hover { background: #1557b0; }
  .controls { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 16px; align-items: center; }
  .seg-group { display: inline-flex; background: var(--muted); border: 1px solid var(--border); border-radius: 9px; padding: 2px; gap: 2px; }
  .seg-btn {
    border: none; background: transparent; color: var(--sub); font-size: 12px; font-weight: 500;
    padding: 5px 10px; border-radius: 7px; cursor: pointer; font-family: inherit;
  }
  .seg-btn:hover { color: var(--fg); background: var(--hover); }
  .seg-btn.active { background: var(--card); color: var(--fg); font-weight: 600; box-shadow: 0 1px 2px rgba(0,0,0,0.08); }
  .kpis { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-bottom: 16px; }
  @media (max-width: 720px) { .kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  .kpi { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 13px 15px; }
  .kpi-label { font-size: 11.5px; color: var(--sub); margin-bottom: 4px; }
  .kpi-val { font-size: 24px; font-weight: 700; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; }
  .kpi-sub { font-size: 11.5px; color: var(--sub); margin-top: 2px; font-variant-numeric: tabular-nums; }
  .panel { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px 18px; margin-bottom: 16px; }
  .legend { display: flex; flex-wrap: wrap; gap: 16px; margin-bottom: 12px; font-size: 12.5px; }
  .legend-item { display: inline-flex; align-items: center; gap: 6px; }
  .swatch { width: 11px; height: 11px; border-radius: 2px; display: inline-block; }
  svg.bar-svg { width: 100%; height: auto; display: block; overflow: visible; }
  .section-title { font-size: 13.5px; font-weight: 600; margin-bottom: 10px; display: flex; justify-content: space-between; align-items: center; }
  .table-wrap { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 12.5px; font-variant-numeric: tabular-nums; }
  th { text-align: right; font-weight: 600; color: var(--sub); padding: 6px 8px; border-bottom: 1px solid var(--border); white-space: nowrap; }
  th:first-child, td:first-child { text-align: left; }
  td { text-align: right; padding: 7px 8px; border-bottom: 1px solid var(--border); white-space: nowrap; }
  tr:last-child td { border-bottom: none; font-weight: 600; }
  .pill { display: inline-flex; align-items: center; gap: 6px; font-weight: 600; }
  .dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
  .mini-bar { display: inline-flex; height: 7px; width: 72px; border-radius: 3px; overflow: hidden; background: var(--muted); vertical-align: middle; }
  .recent-list { display: flex; flex-direction: column; gap: 6px; max-height: 220px; overflow-y: auto; }
  .recent-item { display: flex; align-items: center; gap: 8px; font-size: 12px; padding: 6px 8px; border-radius: 7px; background: var(--bg); }
  .tag { font-size: 10.5px; font-weight: 600; padding: 2px 6px; border-radius: 5px; white-space: nowrap; }
  .tag-no_rec { background: rgba(26,115,232,0.14); color: #1a73e8; }
  .tag-went_against { background: rgba(138,180,248,0.22); color: #2563eb; }
  .tag-agreed { background: rgba(156,163,175,0.22); color: var(--sub); }
  [data-theme="dark"] .tag-no_rec { color: #60a5fa; }
  [data-theme="dark"] .tag-went_against { color: #93c5fd; }
  .recent-txt { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; }
  .recent-ts { color: var(--sub); font-size: 11px; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .tooltip {
    position: fixed; pointer-events: none; background: var(--popover); color: var(--popover-fg);
    border: 1px solid rgba(255,255,255,0.12); border-radius: 8px; padding: 8px 10px;
    font-size: 11.5px; box-shadow: 0 8px 24px rgba(0,0,0,0.3); z-index: 999; display: none; min-width: 180px;
  }
  .tt-date { font-weight: 700; margin-bottom: 4px; }
  .tt-row { display: flex; justify-content: space-between; gap: 14px; font-variant-numeric: tabular-nums; }
  .tt-div { border-top: 1px solid rgba(255,255,255,0.14); margin: 4px 0; }
  .empty-state { text-align: center; padding: 48px 20px; color: var(--sub); font-size: 13.5px; }

  /* ===== COMPACT FLOATING HUD MODE (?hud=1) ===== */
  body.hud-mode { overflow: hidden; background: var(--bg); width: 100%; }
  .hud { padding: 10px 12px 10px; display: flex; flex-direction: column; gap: 7px; height: 100vh; width: 100%; justify-content: space-between; }
  .hud-top { display: flex; justify-content: space-between; align-items: center; min-width: 0; }
  .hud-big { display: flex; align-items: baseline; gap: 6px; min-width: 0; }
  .hud-num { font-size: 28px; font-weight: 800; letter-spacing: -0.03em; font-variant-numeric: tabular-nums; line-height: 1; }
  .hud-lbl { font-size: 11.5px; color: var(--sub); font-weight: 500; white-space: nowrap; }
  .hud-btns { display: flex; gap: 4px; flex-shrink: 0; }
  .hud-btn { border: 1px solid var(--border); background: var(--card); color: var(--sub); font-size: 11px; padding: 3px 7px; border-radius: 6px; cursor: pointer; font-family: inherit; }
  .hud-btn:hover { color: var(--fg); background: var(--hover); }
  .hud-meta { display: flex; justify-content: space-between; font-size: 11px; color: var(--sub); font-variant-numeric: tabular-nums; }
  .hud-chart { background: var(--card); border: 1px solid var(--border); border-radius: 9px; padding: 7px 8px 5px; width: 100%; }
  .hud-agents { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 4px; width: 100%; }
  .hud-pill { background: var(--card); border: 1px solid var(--border); border-radius: 7px; padding: 4px 3px; text-align: center; font-variant-numeric: tabular-nums; min-width: 0; overflow: hidden; }
  .hud-pill-name { font-size: 9.5px; color: var(--sub); display: flex; align-items: center; justify-content: center; gap: 3px; white-space: nowrap; }
  .hud-pill-val { font-size: 12px; font-weight: 700; margin-top: 1px; white-space: nowrap; }
  .hud-pill-sub { font-size: 9px; font-weight: 400; color: var(--sub); display: block; line-height: 1.1; }
</style>
</head>
<body>
<div id="root"><div class="empty-state">Scanning local coding agent sessions…</div></div>
<div class="tooltip" id="tooltip"></div>

<script>
const IS_HUD = new URLSearchParams(location.search).get("hud") === "1";
const DECISION_COLORS = { no_rec: "#1A73E8", went_against: "#8AB4F8", agreed: "#C5C9CE" };
const AGENT_COLORS = { "Claude Code": "#D97757", "Antigravity": "#1A73E8", "Codex": "#10A37F", "Orca": "#8B5CF6" };
const AGENT_SHORT = { "Claude Code": "Claude", "Antigravity": "AGY", "Codex": "Codex", "Orca": "Orca" };

let DATA = null;
let state = { agent: "ALL", range: "all", mode: "decision" };

function applyTheme(t) {
  if (t === "system") {
    const dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
  } else {
    document.documentElement.setAttribute("data-theme", t);
  }
}
applyTheme(localStorage.getItem("hud_theme") || "system");
if (window.matchMedia) {
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if ((localStorage.getItem("hud_theme") || "system") === "system") applyTheme("system");
  });
}

function fmtDate(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  const ms = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  return `${ms[m-1]} ${d}`;
}

function getVisibleDays() {
  let days = DATA.days.slice();
  if (state.range === "14") days = days.slice(-14);
  else if (state.range === "30") days = days.slice(-30);
  else if (state.range === "60") days = days.slice(-60);
  return days;
}

function getAutonomySummary(days) {
  const data = DATA.autonomy;
  if (!data || !data.available || !["ALL", "Codex"].includes(state.agent)) return null;
  const summary = { actions: 0, human_inputs: 0, runs: 0, successful: 0, failed: 0, unknown: 0, max_actions_per_run: 0, by_kind: {} };
  for (const day of days) {
    const row = data.daily[day] || {};
    for (const key of ["actions", "human_inputs", "runs", "successful", "failed", "unknown"]) {
      summary[key] += Number(row[key] || 0);
    }
    summary.max_actions_per_run = Math.max(summary.max_actions_per_run, row.max_actions_per_run || 0);
    for (const [kind, count] of Object.entries(row.by_kind || {})) {
      summary.by_kind[kind] = (summary.by_kind[kind] || 0) + count;
    }
  }
  summary.actions_per_input = summary.human_inputs ? summary.actions / summary.human_inputs : null;
  return summary;
}

function renderAutonomy(days) {
  const summary = getAutonomySummary(days);
  const heading = '<div class="section-title"><span>Codex autonomous activity</span><span style="font-size:11.5px;font-weight:400;color:var(--sub)">Selected date range</span></div>';
  if (!summary) {
    const message = !["ALL", "Codex"].includes(state.agent)
      ? 'Automatic activity currently covers Codex. Select All Agents or Codex to view it.'
      : 'Automatic activity is unavailable or still indexing local Codex history.';
    return `<div class="panel" id="autonomy-panel">${heading}<div class="subtitle">${message}</div></div>`;
  }
  const width = 960, height = 180, left = 40, right = 12, top = 12, bottom = 28;
  const plotHeight = height - top - bottom;
  const rows = days.map(day => ({ day, ...(DATA.autonomy.daily[day] || {}) }));
  const maximum = Math.max(1, ...rows.map(row => Number(row.actions || 0)));
  const step = (width - left - right) / Math.max(1, rows.length);
  const barWidth = Math.max(1, Math.min(24, step * 0.72));
  let chart = `<svg class="bar-svg" viewBox="0 0 ${width} ${height}" aria-label="Daily Codex autonomous actions">`;
  for (const fraction of [0, 0.5, 1]) {
    const y = top + plotHeight * (1 - fraction);
    chart += `<line x1="${left}" y1="${y}" x2="${width-right}" y2="${y}" stroke="var(--grid)"/><text x="2" y="${y+4}" font-size="11" fill="var(--sub)">${Math.round(maximum*fraction)}</text>`;
  }
  rows.forEach((row, index) => {
    let accumulated = 0;
    for (const [key, color] of [["successful", "#22a06b"], ["failed", "#d95050"], ["unknown", "#8b99ac"]]) {
      const value = Number(row[key] || 0);
      const barHeight = value / maximum * plotHeight;
      if (barHeight) {
        const x = left + index * step + (step - barWidth) / 2;
        const y = top + plotHeight - (accumulated + value) / maximum * plotHeight;
        chart += `<rect x="${x}" y="${y}" width="${barWidth}" height="${barHeight}" fill="${color}"><title>${row.day}: ${value} ${key}</title></rect>`;
      }
      accumulated += value;
    }
  });
  const ticks = [...new Set([0, Math.floor((rows.length-1)/2), rows.length-1])];
  for (const index of ticks) {
    const x = left + index * step + step / 2;
    chart += `<text x="${x}" y="${height-6}" text-anchor="middle" font-size="11" fill="var(--sub)">${fmtDate(rows[index].day)}</text>`;
  }
  chart += '</svg>';
  const names = { command: 'Commands', file_change: 'File changes', web_search: 'Web searches', tool: 'Tool calls', subagent: 'Subagent activity', image_view: 'Image views' };
  const breakdown = Object.entries(summary.by_kind).sort((a, b) => b[1] - a[1]).map(([kind, count]) =>
    `<span class="legend-item">${names[kind] || 'Other actions'} <strong>${Number(count).toLocaleString()}</strong></span>`
  ).join('');
  return `<div class="panel" id="autonomy-panel">${heading}
    <div class="subtitle" style="margin-bottom:14px">Observed actions in Codex and linked subagents. Runs are estimated segments between real human inputs.</div>
    <div class="kpis">
      <div class="kpi"><div class="kpi-label">Auto actions</div><div class="kpi-val">${summary.actions.toLocaleString()}</div><div class="kpi-sub">Observed execution events</div></div>
      <div class="kpi"><div class="kpi-label">Human inputs</div><div class="kpi-val">${summary.human_inputs.toLocaleString()}</div><div class="kpi-sub">Includes task initiation and follow-ups</div></div>
      <div class="kpi"><div class="kpi-label">Autonomous runs</div><div class="kpi-val">${summary.runs.toLocaleString()}</div><div class="kpi-sub">Largest segment ${summary.max_actions_per_run.toLocaleString()} actions</div></div>
      <div class="kpi"><div class="kpi-label">Actions per input</div><div class="kpi-val">${summary.actions_per_input === null ? '—' : summary.actions_per_input.toFixed(1)}</div><div class="kpi-sub">Actions divided by human inputs</div></div>
    </div>
    <div class="legend"><span class="legend-item"><span class="swatch" style="background:#22a06b"></span>Reported successful ${summary.successful.toLocaleString()}</span><span class="legend-item"><span class="swatch" style="background:#d95050"></span>Failed ${summary.failed.toLocaleString()}</span><span class="legend-item"><span class="swatch" style="background:#8b99ac"></span>Unknown outcome ${summary.unknown.toLocaleString()}</span></div>
    ${chart}<div class="legend" style="margin-top:12px;margin-bottom:0">${breakdown}</div>
  </div>`;
}

async function fetchStats() {
  const res = await fetch("/api/stats");
  DATA = await res.json();
  render();
}

async function triggerRefresh() {
  const btn = document.getElementById("refresh-btn");
  if (btn) btn.textContent = IS_HUD ? "…" : "Syncing…";
  try {
    const res = await fetch("/api/refresh", { method: "POST" });
    DATA = await res.json();
    render();
  } finally {
    const b2 = document.getElementById("refresh-btn");
    if (b2) b2.textContent = IS_HUD ? "↻" : "↻ Refresh";
  }
}

function export4x5Png() {
  if (!DATA) return;
  const days = getVisibleDays();
  const selAgents = state.agent === "ALL" ? DATA.agents : [state.agent];
  const W = 1600, H = 2000;
  const c = document.createElement("canvas");
  c.width = W; c.height = H;
  const ctx = c.getContext("2d");

  ctx.fillStyle = "#FBFBFB";
  ctx.fillRect(0, 0, W, H);
  ctx.fillStyle = "#1F2328";
  ctx.font = "700 62px -apple-system, BlinkMacSystemFont, Helvetica Neue, Arial, sans-serif";
  ctx.fillText("Daily effective decisions", 124, 188);

  const scope = state.agent === "ALL" ? "Claude Code, Antigravity, Codex & Orca" : state.agent;
  const yr = days[days.length - 1].slice(0, 4);
  ctx.fillStyle = "#5F6368";
  ctx.font = "400 36px -apple-system, BlinkMacSystemFont, Helvetica Neue, Arial, sans-serif";
  ctx.fillText(`${scope}, ${fmtDate(days[0])} – ${fmtDate(days[days.length-1])}, ${yr}`, 124, 282);
  const autoSummary = getAutonomySummary(days);
  if (autoSummary) {
    ctx.font = "400 28px Segoe UI, Arial, sans-serif";
    ctx.fillText(`Codex: ${autoSummary.actions.toLocaleString()} auto actions · ${autoSummary.runs.toLocaleString()} runs · ${autoSummary.human_inputs.toLocaleString()} human inputs`, 124, 336);
  }

  const drawSw = (x, y, col, lbl) => {
    ctx.fillStyle = col; ctx.fillRect(x, y, 34, 34);
    ctx.fillStyle = "#1F2328";
    ctx.font = "400 38px -apple-system, BlinkMacSystemFont, Helvetica Neue, Arial, sans-serif";
    ctx.fillText(lbl, x + 52, y + 30);
  };
  drawSw(124, 382, DECISION_COLORS.no_rec, "No agent recommendation");
  drawSw(784, 382, DECISION_COLORS.went_against, "Went against the agent");
  drawSw(124, 464, "#DADCE0", "Agreed with the agent");

  ctx.fillStyle = "#1F2328";
  ctx.font = "500 39px -apple-system, BlinkMacSystemFont, Helvetica Neue, Arial, sans-serif";
  ctx.fillText("Decisions", 124, 604);

  const series = days.map(d => {
    let nr=0, wa=0, ag=0;
    for (const a of selAgents) { const [c0,c1,c2] = DATA.daily[d][a]; nr+=c0; wa+=c1; ag+=c2; }
    return { d, nr, wa, ag, tot: nr+wa+ag };
  });

  const maxV = Math.max(10, ...series.map(s => s.tot));
  const step = maxV <= 25 ? 5 : maxV <= 70 ? 10 : maxV <= 120 ? 20 : 30;
  const yMax = Math.ceil(maxV / step) * step;

  const padL = 124, plotL = 244, plotR = W - 124, plotT = 712, plotB = 1810;
  const plotW = plotR - plotL, plotH = plotB - plotT;

  for (let yv = 0; yv <= yMax; yv += step) {
    const y = plotB - (yv / yMax) * plotH;
    ctx.strokeStyle = yv === 0 ? "#5F6368" : "#E6E8EB";
    ctx.lineWidth = yv === 0 ? 4.4 : 2.4;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(plotR, y); ctx.stroke();
    ctx.fillStyle = "#5F6368";
    ctx.font = "400 38px -apple-system, BlinkMacSystemFont, Helvetica Neue, Arial, sans-serif";
    ctx.fillText(String(yv), padL + 4, y - 16);
  }

  const slot = plotW / series.length;
  const bw = Math.max(4, slot * 0.74);
  const gap = 3.2;
  series.forEach((s, i) => {
    const x = plotL + i * slot + (slot - bw) / 2;
    const segs = [[s.nr, DECISION_COLORS.no_rec], [s.wa, DECISION_COLORS.went_against], [s.ag, "#DADCE0"]].filter(z => z[0] > 0);
    let acc = 0;
    segs.forEach(([v, col], k) => {
      const yb = plotB - (acc / yMax) * plotH;
      const yt = plotB - ((acc + v) / yMax) * plotH;
      let h = yb - yt;
      if (k > 0 && h > gap + 2) h -= gap;
      if (h > 1) { ctx.fillStyle = col; ctx.fillRect(x, yt, bw, h); }
      acc += v;
    });
  });

  const tickN = Math.min(5, series.length);
  const stepI = Math.max(1, Math.floor((series.length - 1) / Math.max(1, tickN - 1)));
  ctx.fillStyle = "#5F6368";
  ctx.font = "400 37px -apple-system, BlinkMacSystemFont, Helvetica Neue, Arial, sans-serif";
  ctx.textAlign = "center";
  for (let i = 0; i < series.length; i += stepI) {
    if (i > series.length - 1 - stepI * 0.4 && i !== series.length - 1) continue;
    ctx.fillText(fmtDate(series[i].d), plotL + i * slot + slot / 2, plotB + 60);
  }
  ctx.textAlign = "right";
  ctx.fillText(fmtDate(series[series.length - 1].d), plotR, plotB + 60);
  ctx.textAlign = "left";

  const totNR = series.reduce((a,b)=>a+b.nr,0), totWA = series.reduce((a,b)=>a+b.wa,0), totAG = series.reduce((a,b)=>a+b.ag,0);
  const totE = totNR + totWA + totAG, act = series.filter(s=>s.tot>0).length;
  const recT = totWA + totAG, agP = recT ? Math.round(100*totAG/recT) : 0;
  ctx.fillStyle = "#80868B";
  ctx.font = "400 27px -apple-system, BlinkMacSystemFont, Helvetica Neue, Arial, sans-serif";
  ctx.fillText(`${totE.toLocaleString()} effective decisions (${act} active days)  ·  No rec ${(100*totNR/Math.max(1,totE)).toFixed(1)}%  ·  Against ${totWA}  ·  Agreed ${totAG} (${agP}% of recs)`, 124, 1940);

  const a = document.createElement("a");
  a.download = `daily-effective-decisions-${state.agent.toLowerCase().replace(/\s+/g,'-')}-${state.range}.png`;
  a.href = c.toDataURL("image/png");
  a.click();
}

function renderHud() {
  document.body.classList.add("hud-mode");
  const t = DATA.today_summary;
  const last14 = DATA.days.slice(-14).map(d => {
    let nr=0, wa=0, ag=0;
    for (const a of DATA.agents) { const c = DATA.daily[d][a]; nr+=c[0]; wa+=c[1]; ag+=c[2]; }
    return { d, nr, wa, ag, tot: nr+wa+ag };
  });
  let totalAll = 0, activeAll = 0, agAll = 0, waAll = 0;
  for (const d of DATA.days) {
    let dayT = 0;
    for (const a of DATA.agents) { const c = DATA.daily[d][a]; dayT += c[0]+c[1]+c[2]; waAll += c[1]; agAll += c[2]; }
    if (dayT > 0) activeAll++;
    totalAll += dayT;
  }
  const avgAll = activeAll ? (totalAll / activeAll).toFixed(1) : "0.0";
  const max14 = Math.max(10, ...last14.map(s => s.tot));

  const W = 310, H = 74, padB = 14, padT = 4, plotH = H - padB - padT;
  const slot = W / Math.max(1, last14.length), bw = Math.max(6, Math.min(20, slot * 0.68));
  let bars = "";
  last14.forEach((s, i) => {
    const x = i * slot + (slot - bw) / 2;
    const segs = [[s.nr, DECISION_COLORS.no_rec], [s.wa, DECISION_COLORS.went_against], [s.ag, DECISION_COLORS.agreed]].filter(z => z[0] > 0);
    let acc = 0;
    segs.forEach(([v, col]) => {
      const yb = padT + plotH - (acc / max14) * plotH;
      const yt = padT + plotH - ((acc + v) / max14) * plotH;
      bars += `<rect x="${x.toFixed(1)}" y="${yt.toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, yb-yt).toFixed(1)}" rx="1.2" fill="${col}"/>`;
      acc += v;
    });
    if (i === 0) {
      bars += `<text x="2" y="${H - 1}" text-anchor="start" font-size="8.5" fill="var(--sub)">${fmtDate(s.d)}</text>`;
    } else if (i === Math.floor(last14.length / 2) && last14.length > 4) {
      bars += `<text x="${(x + bw/2).toFixed(1)}" y="${H - 1}" text-anchor="middle" font-size="8.5" fill="var(--sub)">${fmtDate(s.d)}</text>`;
    } else if (i === last14.length - 1 && last14.length > 1) {
      bars += `<text x="${W - 2}" y="${H - 1}" text-anchor="end" font-size="8.5" fill="var(--sub)">${fmtDate(s.d)}</text>`;
    }
    bars += `<rect class="hud-hit" data-i="${i}" x="${(i*slot).toFixed(1)}" y="0" width="${slot.toFixed(1)}" height="${H}" fill="transparent"/>`;
  });

  const pills = DATA.agents.map(a => {
    let totA = 0;
    for (const d of DATA.days) { const c = DATA.daily[d][a]; totA += c[0]+c[1]+c[2]; }
    const tdA = t.by_agent[a] || 0;
    return `<div class="hud-pill">
      <div class="hud-pill-name"><span class="dot" style="background:${AGENT_COLORS[a]};width:6px;height:6px;flex-shrink:0"></span>${AGENT_SHORT[a]}</div>
      <div class="hud-pill-val">${tdA}<span class="hud-pill-sub">${totA.toLocaleString()} tot</span></div>
    </div>`;
  }).join("");

  document.getElementById("root").innerHTML = `<div class="hud">
    <div class="hud-top">
      <div class="hud-big">
        <span class="hud-num">${t.eff}</span>
        <span class="hud-lbl">decisions today</span>
      </div>
      <div class="hud-btns">
        <button class="hud-btn" id="refresh-btn" onclick="triggerRefresh()" title="Sync transcripts">↻</button>
        <button class="hud-btn" onclick="window.open('/','_blank')" title="Open full dashboard">↗</button>
      </div>
    </div>
    <div class="hud-meta">
      <span>All-time: <b>${totalAll.toLocaleString()}</b> (${avgAll}/d)</span>
      <span>Agree: <b>${(waAll+agAll) ? Math.round(100*agAll/(waAll+agAll)) : 0}%</b></span>
    </div>
    <div class="hud-chart">
      <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">${bars}</svg>
    </div>
    <div class="hud-agents">${pills}</div>
  </div>`;

  const tt = document.getElementById("tooltip");
  document.querySelectorAll(".hud-hit").forEach(el => {
    el.addEventListener("mousemove", e => {
      const s = last14[Number(el.dataset.i)];
      tt.innerHTML = `<div class="tt-date">${s.d} · ${s.tot}</div>
        <div class="tt-row"><span>No rec</span><span>${s.nr}</span></div>
        <div class="tt-row"><span>Against</span><span>${s.wa}</span></div>
        <div class="tt-row"><span>Agreed</span><span>${s.ag}</span></div>`;
      tt.style.display = "block";
      tt.style.left = Math.min(window.innerWidth - 150, e.clientX + 10) + "px";
      tt.style.top = Math.max(6, e.clientY - 75) + "px";
    });
    el.addEventListener("mouseleave", () => tt.style.display = "none");
  });
}

function renderFull() {
  const days = getVisibleDays();
  const selAgents = state.agent === "ALL" ? DATA.agents : [state.agent];

  let sumNR=0, sumWA=0, sumAG=0, sumSk=0, activeDays=0, peakV=0, peakD="";
  const series = days.map(d => {
    let nr=0, wa=0, ag=0, sk=0;
    const perAgent = {};
    for (const a of selAgents) {
      const [c0,c1,c2,c3] = DATA.daily[d][a];
      nr+=c0; wa+=c1; ag+=c2; sk+=c3;
      perAgent[a] = c0+c1+c2;
    }
    const tot = nr+wa+ag;
    sumNR+=nr; sumWA+=wa; sumAG+=ag; sumSk+=sk;
    if (tot > 0) activeDays++;
    if (tot > peakV) { peakV = tot; peakD = d; }
    return { d, nr, wa, ag, sk, tot, perAgent };
  });

  const eff = sumNR+sumWA+sumAG, raw = eff+sumSk, recT = sumWA+sumAG;
  const agreePct = recT ? (100*sumAG/recT).toFixed(1) : "—";
  const avgAct = activeDays ? (eff/activeDays).toFixed(1) : "0.0";
  const t = DATA.today_summary;
  const yr = days[days.length - 1].slice(0, 4);

  const W = 960, H = 310, padL = 40, padR = 12, padT = 18, padB = 28;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const maxVal = Math.max(10, ...series.map(s => s.tot));
  const niceStep = maxVal <= 20 ? 5 : maxVal <= 60 ? 10 : maxVal <= 120 ? 20 : 30;
  const yMax = Math.ceil(maxVal / niceStep) * niceStep;

  let svg = `<svg class="bar-svg" viewBox="0 0 ${W} ${H}">`;
  for (let yv = 0; yv <= yMax; yv += niceStep) {
    const y = padT + plotH - (yv / yMax) * plotH;
    svg += `<line x1="${padL}" y1="${y}" x2="${W-padR}" y2="${y}" stroke="${yv===0?'var(--axis)':'var(--grid)'}" stroke-width="${yv===0?1.6:1}"/>`;
    svg += `<text x="2" y="${y-3}" font-size="11" fill="var(--sub)">${yv}</text>`;
  }

  const slot = plotW / Math.max(1, series.length);
  const bw = Math.max(2.5, Math.min(20, slot * 0.72));
  series.forEach((s, i) => {
    const x = padL + i * slot + (slot - bw) / 2;
    const segs = state.mode === "decision"
      ? [[s.nr, DECISION_COLORS.no_rec], [s.wa, DECISION_COLORS.went_against], [s.ag, DECISION_COLORS.agreed]]
      : DATA.agents.map(a => [s.perAgent[a] || 0, AGENT_COLORS[a]]);
    let acc = 0;
    segs.filter(z => z[0] > 0).forEach(([v, col], k) => {
      const yb = padT + plotH - (acc / yMax) * plotH;
      const yt = padT + plotH - ((acc + v) / yMax) * plotH;
      let h = yb - yt;
      if (k > 0 && h > 2) h -= 1;
      if (h > 0.3) svg += `<rect x="${x.toFixed(2)}" y="${yt.toFixed(2)}" width="${bw.toFixed(2)}" height="${h.toFixed(2)}" fill="${col}"/>`;
      acc += v;
    });
    svg += `<rect class="bar-hit" data-idx="${i}" x="${(padL+i*slot).toFixed(2)}" y="${padT}" width="${slot.toFixed(2)}" height="${plotH}" fill="transparent" style="cursor:pointer"/>`;
  });

  const tickCount = Math.min(7, Math.max(2, Math.floor(series.length / 18) + 2));
  const stepIdx = Math.max(1, Math.floor((series.length - 1) / Math.max(1, tickCount - 1)));
  const ticks = [];
  for (let i = 0; i < series.length; i += stepIdx) ticks.push(i);
  if (ticks[ticks.length - 1] !== series.length - 1) {
    if (series.length - 1 - ticks[ticks.length - 1] < series.length * 0.08) ticks.pop();
    ticks.push(series.length - 1);
  }
  ticks.forEach(i => {
    const cx = padL + i * slot + slot / 2;
    svg += `<text x="${cx.toFixed(1)}" y="${H-6}" text-anchor="middle" font-size="11" fill="var(--sub)">${fmtDate(series[i].d)}</text>`;
  });
  svg += `</svg>`;

  const legendHtml = state.mode === "decision"
    ? `<span class="legend-item"><span class="swatch" style="background:${DECISION_COLORS.no_rec}"></span>No agent recommendation</span>
       <span class="legend-item"><span class="swatch" style="background:${DECISION_COLORS.went_against}"></span>Went against the agent</span>
       <span class="legend-item"><span class="swatch" style="background:${DECISION_COLORS.agreed}"></span>Agreed with the agent</span>`
    : DATA.agents.map(a => `<span class="legend-item"><span class="swatch" style="background:${AGENT_COLORS[a]}"></span>${a}</span>`).join("");

  let tRows = [], g = { raw:0, eff:0, nr:0, wa:0, ag:0 }, gDays = new Set();
  for (const a of DATA.agents) {
    let nr=0, wa=0, ag=0, sk=0, act=0, pk=0;
    for (const d of days) {
      const [c0,c1,c2,c3] = DATA.daily[d][a];
      nr+=c0; wa+=c1; ag+=c2; sk+=c3;
      const totA = c0+c1+c2;
      if (totA > 0) { act++; gDays.add(d); if (totA > pk) pk = totA; }
    }
    const effA = nr+wa+ag, rawA = effA+sk, recA = wa+ag;
    g.raw+=rawA; g.eff+=effA; g.nr+=nr; g.wa+=wa; g.ag+=ag;
    const agR = recA ? `${(100*ag/recA).toFixed(1)}%` : "—";
    tRows.push(`<tr>
      <td><span class="pill"><span class="dot" style="background:${AGENT_COLORS[a]}"></span>${a}</span></td>
      <td>${effA.toLocaleString()}</td><td>${rawA.toLocaleString()}</td>
      <td>${nr.toLocaleString()}</td><td>${wa}</td><td>${ag}</td><td>${agR}</td>
      <td>${act}</td><td>${act?(effA/act).toFixed(1):"—"}</td><td>${pk||"—"}</td>
      <td><span class="mini-bar"><span style="width:${effA?100*nr/effA:0}%;background:${DECISION_COLORS.no_rec}"></span><span style="width:${effA?100*wa/effA:0}%;background:${DECISION_COLORS.went_against}"></span><span style="width:${effA?100*ag/effA:0}%;background:${DECISION_COLORS.agreed}"></span></span></td>
    </tr>`);
  }
  const gRec = g.wa + g.ag;
  tRows.push(`<tr>
    <td>Total (All 4)</td><td>${g.eff.toLocaleString()}</td><td>${g.raw.toLocaleString()}</td>
    <td>${g.nr.toLocaleString()}</td><td>${g.wa}</td><td>${g.ag}</td><td>${gRec?(100*g.ag/gRec).toFixed(1)+"%":"—"}</td>
    <td>${gDays.size}</td><td>${gDays.size?(g.eff/gDays.size).toFixed(1):"—"}</td><td>—</td><td></td>
  </tr>`);

  const recentHtml = (DATA.recent || []).slice(0, 15).map(r => `
    <div class="recent-item">
      <span class="dot" style="background:${AGENT_COLORS[r.agent]};flex-shrink:0"></span>
      <span class="tag tag-${r.label}">${r.label === "no_rec" ? "No rec" : r.label === "went_against" ? "Against" : "Agreed"}</span>
      <span class="recent-txt">${r.text.replace(/</g,"&lt;")}</span>
      <span class="recent-ts">${r.ts.slice(5,16).replace("T"," ")}</span>
    </div>
  `).join("") || `<div class="empty-state" style="padding:16px">No sessions detected yet. Start using Claude Code, Codex, Antigravity, or Orca and click Refresh.</div>`;

  const curTheme = document.documentElement.getAttribute("data-theme") || "light";

  document.getElementById("root").innerHTML = `<div class="app">
    <div class="top-bar">
      <div>
        <div class="title">Human decisions &amp; agent activity</div>
        <div class="subtitle">${state.agent === "ALL" ? "All 4 coding agents (Desktop + CLI + Side Chats)" : state.agent} · ${fmtDate(days[0])} to ${fmtDate(days[days.length-1])}, ${yr} · 100% Local · Updated ${DATA.updated_at.slice(11,19)}</div>
      </div>
      <div class="top-actions">
        <span class="today-badge"><span class="live-dot"></span>Today: ${t.eff}</span>
        <button class="btn" id="refresh-btn" onclick="triggerRefresh()">↻ Refresh</button>
        <button class="btn btn-primary" onclick="export4x5Png()">↓ Export 4:5 PNG</button>
        <button class="btn" onclick="toggleTheme()">${curTheme === "dark" ? "☀ Light" : "☾ Dark"}</button>
      </div>
    </div>

    <div class="controls">
      <div class="seg-group" id="agent-filter">
        ${["ALL", ...DATA.agents].map(a => `<button class="seg-btn ${state.agent===a?'active':''}" data-agent="${a}">${a==="ALL"?"All Agents":a}</button>`).join("")}
      </div>
      <div class="seg-group" id="range-filter">
        ${[["all","All Time"],["60","60d"],["30","30d"],["14","14d"]].map(([v,l]) => `<button class="seg-btn ${state.range===v?'active':''}" data-range="${v}">${l}</button>`).join("")}
      </div>
      <div class="seg-group" id="mode-filter">
        <button class="seg-btn ${state.mode==="decision"?'active':''}" data-mode="decision">Decision Split</button>
        <button class="seg-btn ${state.mode==="agent"?'active':''}" data-mode="agent">By Agent</button>
      </div>
    </div>

    <div class="kpis">
      <div class="kpi"><div class="kpi-label">Effective decisions</div><div class="kpi-val">${eff.toLocaleString()}</div><div class="kpi-sub">${raw?(100*eff/raw).toFixed(1):0}% of ${raw.toLocaleString()} inputs</div></div>
      <div class="kpi"><div class="kpi-label">Daily pace (active)</div><div class="kpi-val">${avgAct}<span style="font-size:13px;font-weight:500;opacity:0.7"> /day</span></div><div class="kpi-sub">${activeDays} active days · Peak ${peakV} (${peakD?fmtDate(peakD):"—"})</div></div>
      <div class="kpi"><div class="kpi-label">No recommendation</div><div class="kpi-val">${eff?(100*sumNR/eff).toFixed(1):0}%</div><div class="kpi-sub">${sumNR.toLocaleString()} proactive decisions</div></div>
      <div class="kpi"><div class="kpi-label">Agreed vs. against</div><div class="kpi-val">${agreePct}%</div><div class="kpi-sub">${sumAG} agreed · ${sumWA} against (${recT} recs)</div></div>
    </div>

    ${renderAutonomy(days)}

    <div class="panel"><div class="section-title"><span>Human effective decisions</span></div><div class="legend">${legendHtml}</div>${svg}</div>

    <div class="panel">
      <div class="section-title"><span>Per-Agent Breakdown</span><span style="font-size:11.5px;font-weight:400;color:var(--sub)">Includes Desktop, CLI, Popups, /goal & Side Chats</span></div>
      <div class="table-wrap"><table>
        <thead><tr><th>Agent</th><th>Decisions</th><th>Raw</th><th>No Rec</th><th>Against</th><th>Agreed</th><th>Agree %</th><th>Days</th><th>Avg/d</th><th>Peak</th><th>Split</th></tr></thead>
        <tbody>${tRows.join("")}</tbody>
      </table></div>
    </div>

    <div class="panel">
      <div class="section-title"><span>Latest Effective Decisions</span><span style="font-size:11.5px;font-weight:400;color:var(--sub)">Auto-syncs every 90s</span></div>
      <div class="recent-list">${recentHtml}</div>
    </div>
  </div>`;

  document.querySelectorAll("#agent-filter .seg-btn").forEach(b => b.onclick = () => { state.agent = b.dataset.agent; render(); });
  document.querySelectorAll("#range-filter .seg-btn").forEach(b => b.onclick = () => { state.range = b.dataset.range; render(); });
  document.querySelectorAll("#mode-filter .seg-btn").forEach(b => b.onclick = () => { state.mode = b.dataset.mode; render(); });

  const tt = document.getElementById("tooltip");
  document.querySelectorAll(".bar-hit").forEach(el => {
    el.addEventListener("mousemove", e => {
      const s = series[Number(el.dataset.idx)];
      const aRows = DATA.agents.filter(a => (s.perAgent[a]||0)>0).map(a =>
        `<div class="tt-row"><span><span class="dot" style="background:${AGENT_COLORS[a]};margin-right:5px"></span>${a}</span><span>${s.perAgent[a]}</span></div>`
      ).join("");
      tt.innerHTML = `<div class="tt-date">${s.d} · ${s.tot} decisions</div>
        <div class="tt-row"><span>No recommendation</span><span>${s.nr}</span></div>
        <div class="tt-row"><span>Went against</span><span>${s.wa}</span></div>
        <div class="tt-row"><span>Agreed</span><span>${s.ag}</span></div>
        <div class="tt-row" style="opacity:0.7"><span>Skipped</span><span>${s.sk}</span></div>
        ${aRows ? '<div class="tt-div"></div>' + aRows : ''}`;
      tt.style.display = "block";
      tt.style.left = Math.min(window.innerWidth - 210, e.clientX + 14) + "px";
      tt.style.top = Math.max(8, e.clientY - 115) + "px";
    });
    el.addEventListener("mouseleave", () => tt.style.display = "none");
  });
}

function toggleTheme() {
  const cur = document.documentElement.getAttribute("data-theme") || "light";
  const nxt = cur === "dark" ? "light" : "dark";
  localStorage.setItem("hud_theme", nxt);
  applyTheme(nxt);
  render();
}

function render() {
  if (!DATA) return;
  if (IS_HUD) renderHud();
  else renderFull();
}

fetchStats();
setInterval(fetchStats, 60000);
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _send(self, code, body, content_type="text/html; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, HTML_PAGE, "text/html; charset=utf-8")
        elif path == "/api/stats":
            with STATE_LOCK:
                stats = CACHED_STATS
            if stats is None:
                stats = build_stats(load_cached_records_fast(), autonomy.load_cached_stats())
            self._send(200, json.dumps(stats, ensure_ascii=False), "application/json; charset=utf-8")
        elif path == "/health":
            self._send(200, json.dumps({
                "ok": True,
                "app": "agent-decisions-hud",
                "version": APP_VERSION,
                "platform": sys.platform,
            }), "application/json")
        else:
            self._send(404, "Not found", "text/plain")

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/refresh":
            try:
                stats = do_refresh()
            except Exception:
                self._send(500, '{"error":"Refresh failed. Check local transcript access."}', "application/json")
                return
            self._send(200, json.dumps(stats, ensure_ascii=False), "application/json; charset=utf-8")
        else:
            self._send(404, "Not found", "text/plain")


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler):
        self.stop_event = threading.Event()
        super().__init__(address, handler)

    def server_close(self):
        self.stop_event.set()
        super().server_close()


def start_server(port=None):
    """Bind a loopback server. The caller owns its serving thread and lifetime."""
    global CACHED_STATS
    httpd = DashboardServer((HOST, PORT if port is None else port), Handler)
    CACHED_STATS = build_stats(load_cached_records_fast(), autonomy.load_cached_stats())
    threading.Thread(target=do_refresh, daemon=True).start()
    threading.Thread(target=background_loop, args=(httpd.stop_event,), daemon=True).start()
    return httpd


def main():
    httpd = start_server()
    print(f"AgentDecisionsHUD listening on http://{HOST}:{httpd.server_port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
