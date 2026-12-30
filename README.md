# Agent Decisions HUD for Windows

Windows 桌面悬浮窗与本地仪表盘，统计你每天与 Codex、Claude Code、Antigravity、Orca 交互时的有效决策。

基于 [YangJL2003/agent-decisions-hud](https://github.com/YangJL2003/agent-decisions-hud) 的 MIT 许可版本适配。复用原项目的数据采集、分类规则和网页仪表盘，使用 Python/Tkinter 实现 Windows 桌面界面。原版 macOS 说明保存在 [README.macos.md](README.macos.md)。

![Windows 悬浮窗，使用示例数据](assets/windows-hud.png)

## 功能

- 可拖动、可置顶的紧凑悬浮窗，显示今日决策数、14 天堆叠趋势和各 Agent 的数量。
- Windows 通知区域图标，提供显示、隐藏、打开仪表盘和退出入口。
- 本地网页仪表盘，提供时间和 Agent 筛选、明暗主题、最近决策与 PNG 导出。
- Windows 日志与缓存路径、UTF-8 中文文本、只读 SQLite 数据库兼容。
- 开机启动可在界面中启用，安装时默认关闭。
- Python 标准库实现，无需安装 pip 依赖。

## 安装

需要 Windows 10/11 与 Python 3.10 或更高版本。Python 安装时需要包含 Tcl/Tk，可先运行 `python -m tkinter` 检查。

在 PowerShell 中运行。

```powershell
git clone https://github.com/Lijy-Colab/agent-decisions-hud-windows.git
cd agent-decisions-hud-windows
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

安装到当前用户的 `%LOCALAPPDATA%\Programs\AgentDecisionsHUD`，并创建快捷方式。之后可从开始菜单打开 **Agent Decisions HUD**。

直接从源码启动。

```powershell
python .\src\windows_hud.py
```

单独启动网页服务。

```powershell
python .\src\server.py
```

默认仪表盘地址为 `http://127.0.0.1:8790`。悬浮窗和服务共享同一个端口，已有兼容服务时，悬浮窗会连接到它。

## 数据与统计口径

数据采集读取本机的 Agent 会话文件和只读数据库。缓存默认位于 `%LOCALAPPDATA%\AgentDecisionsHUD`，服务监听 `127.0.0.1`。

沿用原项目的三类决策。

| 类别 | 含义 |
| --- | --- |
| No recommendation | 没有 Agent 推荐时主动发出的指令或选择 |
| Went against | 拒绝或替换 Agent 的建议 |
| Agreed | 接受 Agent 的建议 |

分类使用规则和关键词。结果是估计值，会受 Agent 版本、日志保留情况和表达方式影响。缺少某个 Agent 的本地日志时，其计数为零。Windows 上主要验证 Codex 的数据库及会话格式，其他 Agent 需要对应的日志存在才能采集。

可以使用环境变量调整本地路径和端口。

```powershell
$env:AGENT_HUD_PORT = '8791'
$env:AGENT_HUD_DATA_DIR = "$env:LOCALAPPDATA\AgentDecisionsHUD-custom"
python .\src\windows_hud.py
```

## 卸载

在仓库目录中运行。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1
```

需要一并清除统计缓存时，显式指定 `-PurgeData`。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1 -PurgeData
```

## 验证

```powershell
python -m unittest discover -s tests -v
python .\src\windows_hud.py --smoke-test
```

## 来源与许可

原作者与贡献者的 MIT 许可证见 [LICENSE](LICENSE)。Windows 适配由 [Lijy-Colab](https://github.com/Lijy-Colab) 维护。
