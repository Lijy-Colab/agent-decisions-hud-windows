# Agent Decisions HUD for Windows

[English](README.md) | 简体中文

Windows 桌面悬浮窗与本地仪表盘，统计人工有效决策与 Agent 自主执行活动。当前版本为 **1.1.0-windows**。

基于 [YangJL2003/agent-decisions-hud](https://github.com/YangJL2003/agent-decisions-hud) 的 MIT 许可版本适配。复用原项目的数据采集、分类规则和网页仪表盘，使用 Python/Tkinter 实现 Windows 桌面界面。原版 macOS 说明保存在 [README.macos.md](README.macos.md)。

![Windows 悬浮窗，使用示例数据](assets/windows-hud.png)

## 功能

- 可拖动、可置顶的紧凑悬浮窗，显示今日决策数、14 天堆叠趋势和各 Agent 的数量。
- Human / Auto 双计数与图表切换，显示 Codex 自主动作、连续执行段和人类输入。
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

### 自主执行统计

自主执行统计当前覆盖 **Codex 的本地 SQLite 会话历史**，需要状态数据库提供会话来源元数据。仅有 JSONL 日志的 CLI 安装或来源元数据缺失时，会显示不可用提示。来源不明的会话跳过统计。人工有效决策仍覆盖上面的四种 Agent。

| 指标 | 口径 |
| --- | --- |
| Auto actions | 记录命令执行、文件变更、网页搜索、工具调用和子代理启动等可观察动作 |
| Human inputs | 主任务中的真实人类输入，包括最初的任务指令和后续输入 |
| Autonomous runs | 按主任务的人类输入划分连续执行段，至少包含一个动作才计数 |
| Actions per input | 所选日期内的自主动作数除以人类输入数，零输入时显示空值 |
| Reported outcomes | 按工具状态与退出码显示成功、失败和结果未知 |

连续执行段采用输入边界估计，跨午夜的执行段归入首次动作的本地日期。关联子代理的执行动作归入所属主任务，子代理收到的调度提示不计成人工输入。自动运行与定时任务的独立会话不计入这一组人工任务指标。动作数与执行状态用于描述执行过程，任务是否达成目标仍需结合实际产出判断。

网页中的自主执行面板跟随日期筛选，来源标签为 Codex。选择其他 Agent 时显示覆盖范围提示。PNG 导出包含所选范围的 Codex 自主执行摘要。

### 1.1 统计修正与缓存

- 使用会话与事件身份去重，同一天不同事件中的“继续”“可以”等输入分别保留。
- 修正英文短答案的前缀误判，并对旧缓存重新应用分类规则。
- 升级时从可用日志补回原先被合并的输入，历史统计可能随之变化。
- 自主动作使用独立的本地 SQLite 缓存，按会话更新标记增量读取，保留执行事件后续的状态变化。
- 人工输入采集在程序运行期间复用未改变的 Codex 会话，检测更新序号以兼容 SQLite WAL 写入。

首次建立自主执行索引需要读取现有历史。后续刷新只重新读取有变化的会话。缓存位于同一数据目录中的 `autonomy.sqlite`。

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
