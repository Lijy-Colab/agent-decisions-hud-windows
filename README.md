# Agent Decisions HUD (macOS)

A lightweight, **100% local** macOS floating HUD, menu bar counter, and `localhost` dashboard that tracks your **daily effective decisions** across all your coding agents — inspired by [Wenhao Chai's post](https://x.com/wenhaocha1/status/2107276372141826439).

Supports:
- **Claude Code** (Desktop App + CLI + `~/.claude/history.jsonl` fallback + `btw:` side questions + `AskUserQuestion` popups + `/goal`)
- **Antigravity** (Desktop App + CLI + `@[Quote]` Side Chats + `ask_question` popups)
- **Codex** (Desktop App + CLI + Side Chats + `request_user_input` popups)
- **Orca** (Domain DB + `agy-sessions`)

---

## One-Line Install (macOS 13+, Zero Gatekeeper Popups)

Compiles the tiny native Swift app locally on your Mac in ~3 seconds — no unsigned download quarantine, no Electron bloat (~45 MB total RAM), no API keys, zero network uploads.

```bash
curl -fsSL https://raw.githubusercontent.com/YangJL2003/agent-decisions-hud/main/install.sh | bash
```

> **Requirements:** macOS 13.0+ with Xcode Command Line Tools (`xcode-select --install`) and `python3` (standard library only, zero `pip install`).

Or clone and install locally:

```bash
git clone https://github.com/YangJL2003/agent-decisions-hud.git
cd agent-decisions-hud
./install.sh
```

---

## What It Measures

Following the **Daily effective decisions** definition:

- **Effective decision**: any human input that changes what happens next (instructions, approvals like `"ok"` / `"1"`, choices, rejections, corrections, rules, `/goal`, popup answers, and questions that take a stance).
- **Excluded (`skip`)**: status checks, pure information questions without a stance, empty acknowledgments, resends, plus automated/non-human traffic (subagents, `sdk-cli`, `codex exec`, heartbeats, scheduled tasks, forked transcript duplicates).
- **3-way stacked split** (bottom → top):
  1. **No agent recommendation** (Blue `#1A73E8`) — proactive / unprompted decisions
  2. **Went against the agent** (Light Blue `#8AB4F8`) — agent recommended a specific option and you rejected/replaced it
  3. **Agreed with the agent** (Grey `#DADCE0`) — agent recommended a specific option and you accepted it

---

## Features

- **Always-on-Top Floating HUD**: Compact corner widget (`390×264`) showing today's decision count, 14-day stacked sparkline, and per-agent breakdown across all macOS Spaces.
- **Menu Bar Live Counter (`◆ <today>`)**: Click to show/hide the HUD, toggle **Compact HUD / Full Panel (`920×700`)**, toggle **Always on Top**, toggle **Launch at Login**, or open the full dashboard in your browser.
- **Permanent Localhost Dashboard (`http://127.0.0.1:8790`)**: Interactive filters by agent, time range (`All Time / 60d / 30d / 14d`), `Decision Split` vs. `By Agent` view, dark/light mode, live 90s background sync, and **one-click 1600×2000 (4:5) PNG export**.
- **100% Local & Private**: Reads only your local transcripts and stores a local cache in `~/Library/Application Support/AgentDecisionsHUD/records.jsonl`. Nothing ever leaves your machine.

---

## Uninstall

```bash
curl -fsSL https://raw.githubusercontent.com/YangJL2003/agent-decisions-hud/main/uninstall.sh | bash
```

Pass `--purge-data` if you also want to delete `~/Library/Application Support/AgentDecisionsHUD/`.

---

## 中文简要说明

一行命令在本地编译安装（约 3 秒，Apple Silicon / Intel 均适用，**不触发 macOS 无法验证开发者拦截**，纯本地运行、无需 API Key、不上传任何数据）：

```bash
curl -fsSL https://raw.githubusercontent.com/YangJL2003/agent-decisions-hud/main/install.sh | bash
```

安装完成后会自动打开右上角置顶悬浮窗和菜单栏计数（`◆ 今日数`），完整面板地址为 `http://127.0.0.1:8790`，支持一键导出 4:5 卡片 PNG、明暗主题切换与开机自启。

## License

MIT
