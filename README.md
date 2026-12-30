# Agent Decisions HUD for Windows

English | [简体中文](README.zh-CN.md)

A Windows floating HUD and local dashboard for tracking human effective decisions and observed agent activity. The current version is **1.1.0-windows**.

This Windows port is based on [YangJL2003/agent-decisions-hud](https://github.com/YangJL2003/agent-decisions-hud) and distributed under the MIT license. It reuses the original collectors, classification rules, and web dashboard, with a Windows desktop interface built using Python and Tkinter. The original macOS documentation is available in [README.macos.md](README.macos.md).

![Windows floating HUD showing demo data](assets/windows-hud.png)

## Features

- A draggable floating HUD with an always-on-top option, today's decision count, a 14-day stacked chart, and per-agent counts.
- Human / Auto counters and chart switching for Codex actions, continuous execution segments, and human inputs.
- A Windows notification-area icon with controls to show or hide the HUD, open the dashboard, and quit.
- A local web dashboard with date and agent filters, light and dark themes, recent decisions, and PNG export.
- Windows log and cache paths, UTF-8 text handling, and read-only SQLite access.
- Optional launch at Windows sign-in, disabled by default and configurable from the tray menu.
- Python standard library implementation with no pip dependencies.

## Installation

Requires Windows 10 or 11 and Python 3.10 or newer with Tcl/Tk. Run `python -m tkinter` to check that Tkinter is available.

Run these commands in PowerShell.

```powershell
git clone https://github.com/Lijy-Colab/agent-decisions-hud-windows.git
cd agent-decisions-hud-windows
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

The installer copies the application to `%LOCALAPPDATA%\Programs\AgentDecisionsHUD` and creates shortcuts. Launch **Agent Decisions HUD** from the Start menu after installation.

To run the desktop HUD directly from source, use the following command.

```powershell
python .\src\windows_hud.py
```

To run the web server independently, use the following command.

```powershell
python .\src\server.py
```

The dashboard defaults to `http://127.0.0.1:8790`. The HUD and dashboard share a port. If a compatible service is already running on that port, the HUD connects to it.

## Data and counting rules

The collectors read local agent session files and open session databases in read-only mode. The cache defaults to `%LOCALAPPDATA%\AgentDecisionsHUD`, and the service binds to `127.0.0.1`.

Human effective decisions use the original project's three categories.

| Category | Meaning |
| --- | --- |
| No recommendation | A proactive instruction or choice without an agent recommendation |
| Went against | A rejection or replacement of the agent's recommendation |
| Agreed | Acceptance of the agent's recommendation |

Classification uses rules and keywords. Counts are estimates and depend on agent versions, log retention, and wording. An agent with no available local logs has a count of zero. Live verification on Windows has focused on Codex databases and session formats. The other collectors require logs from their corresponding clients.

### Autonomous activity

Autonomous activity currently covers **Codex's local SQLite session history**. It also requires session-origin metadata from the Codex state database. Installations with only CLI JSONL logs, or with missing origin metadata, show an unavailable message. Sessions with unknown origins are excluded from these metrics. Human effective-decision collection continues to cover the four supported agents.

| Metric | Definition |
| --- | --- |
| Auto actions | Observed command executions, file changes, web searches, tool calls, and subagent starts |
| Human inputs | Real human inputs in the main task, including the initial instruction and follow-up inputs |
| Autonomous runs | Continuous execution segments divided by human inputs in the main task, counted only when they contain at least one action |
| Actions per input | Autonomous actions divided by human inputs in the selected date range, shown as a dash when there are no human inputs |
| Reported outcomes | Successful, failed, or unknown outcomes based on tool status and exit codes |

Runs are estimated from input boundaries. A run spanning midnight is attributed to the local date of its first action. Actions from linked subagents are assigned to the main task, and the prompts sent to those subagents do not count as human inputs. Standalone automated and scheduled sessions are excluded from these human-task metrics. Action counts and reported outcomes describe execution activity. Whether the task achieved its goal requires checking its actual results.

The dashboard's autonomous-activity panel follows the date filter and identifies Codex as its source. Selecting another agent displays a coverage message. PNG exports include a Codex autonomous-activity summary for the selected range.

### Version 1.1 counting fixes and caching

- Deduplication uses session and event identities, preserving separate events containing repeated inputs such as "continue" or "okay" on the same day.
- Short English acceptance answers use corrected matching rules, and existing cached records are reclassified.
- On upgrade, available logs are scanned to recover inputs that earlier versions merged. Historical counts may change as a result.
- Autonomous activity uses a separate local SQLite cache. Per-thread update markers support incremental reads and subsequent changes to execution status.
- During a running session, human-input collection reuses unchanged Codex threads and checks update ordinals to detect SQLite WAL writes.

The first autonomous-activity index reads the existing history. Subsequent refreshes reread changed threads. The cache is stored as `autonomy.sqlite` in the same data directory.

Use environment variables to change the port or cache location.

```powershell
$env:AGENT_HUD_PORT = '8791'
$env:AGENT_HUD_DATA_DIR = "$env:LOCALAPPDATA\AgentDecisionsHUD-custom"
python .\src\windows_hud.py
```

## Uninstallation

Run this command from the repository directory.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1
```

To also remove the statistics cache and preferences, explicitly add `-PurgeData`.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1 -PurgeData
```

## Verification

```powershell
python -m unittest discover -s tests -v
python .\src\windows_hud.py --smoke-test
```

## Attribution and license

The original authors' and contributors' MIT license is included in [LICENSE](LICENSE). The Windows port is maintained by [Lijy-Colab](https://github.com/Lijy-Colab).
