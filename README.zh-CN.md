<p align="center"><img src="assets/icon.svg" width="84" alt="Codex Resume Manager"></p>
<h1 align="center">Codex 续跑管理器</h1>

[![Release](https://img.shields.io/github/v/release/yunguihe4-hash/codex-resume-manager)](https://github.com/yunguihe4-hash/codex-resume-manager/releases/latest)
[![MIT](https://img.shields.io/badge/license-MIT-087766)](LICENSE)
[![Linux](https://img.shields.io/badge/Linux-systemd-17416a)](docs/installation.md)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab)](docs/installation.md)
[![CI](https://github.com/yunguihe4-hash/codex-resume-manager/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/yunguihe4-hash/codex-resume-manager/actions/workflows/ci.yml)

[English](README.md) · **简体中文**

Codex CLI 因额度耗尽中断后，可以选中原会话，预约下一次检查。关闭窗口后，用户级 systemd 定时器继续等待。执行结果可在计划管理页或终端中查看。

本项目是独立的第三方开源工具，与 OpenAI 无官方隶属关系，也未获得其背书。本地调度不会增加、修改或绕过官方使用额度。

![使用模拟项目的会话列表和实时预览](assets/screenshots/main.png)

## 快速安装

需要 Linux 桌面、systemd 用户会话、Python 3.11 及以上、GTK 3、PyGObject、SVG 支持、Python websockets 和已配置好的 Codex CLI。界面及运行消息使用简体中文。**1.0.0 仅允许 codex-cli 0.180.0 执行续跑**，还需本地会话数据库格式兼容。先运行 `codex --version` 确认。

Ubuntu 24.04 或 Linux Mint 22 可先补齐缺少的系统依赖。

```bash
sudo apt install git python3-venv python3-gi python3-websockets gir1.2-gtk-3.0 librsvg2-common xdg-user-dirs fonts-noto-cjk
```

使用日常桌面账户执行以下命令。

```bash
git clone https://github.com/yunguihe4-hash/codex-resume-manager.git
cd codex-resume-manager
bash install.sh
~/.local/bin/codex-resume
```

从应用菜单启动 **Codex 续跑管理器**。若桌面环境提示，可为快捷方式选择“允许启动”。安装过程不创建任务。在 **配置续跑** 中勾选会话、选择模式并点击 **查看计划摘要**。核对权限与工作路径后再确认 **创建续跑计划**。在 **计划管理** 中查看状态、日志或取消任务。

## 如何选择策略

- **单次续跑** 对每个会话最多调用一次，适合等到次日额度恢复后再检查。
- **循环续跑** 仅在确认新轮次属于本批次且再次因额度耗尽中断后继续等待，适合可能跨多个额度周期的任务。
- **多任务并行** 可同时处理独立项目。相同或嵌套目录会串行执行，共用外部文件时请声明共享输出路径。

程序从轮次结束事件确认额度中断，结合错误时间戳、已耗尽的额度窗口及支持的英文 “try again” 时间，选取最晚的可信边界。若 08:00 刷新、延迟 10 分钟，则在 08:10 检查。无法识别时使用备用等待，不叠加延迟。手动和固定时间的首次检查也会遵守已知额度边界。[调度细则](docs/scheduling.md)

```mermaid
flowchart TD
  A["预览并确认计划"] --> B["等待 systemd 定时器"]
  B --> C{"确认额度中断且会话安全可用？"}
  C -->|否| D["记录并停止"]
  C -->|是| E{"仍在等待刷新？"}
  E -->|是| B
  E -->|否| F["锁定目录并尝试续跑"]
  F --> G{"循环模式且再次额度中断？"}
  G -->|否| D
  G -->|是，且可安全重试| B
```

### 界面演示

以下截图直接取自 GTK 窗口，使用虚构项目和模拟调度服务。点击可查看原图。

| 选择目标 | 单次续跑 | 循环续跑 |
| --- | --- | --- |
| ![Selection](assets/screenshots/selection.png) | ![Once](assets/screenshots/once.png) | ![Loop](assets/screenshots/loop.png) |
| 日期时间 | 计划摘要 | 后台任务 |
| ![Calendar](assets/screenshots/calendar.png) | ![Preview](assets/screenshots/preview.png) | ![Tasks](assets/screenshots/tasks.png) |

## 命令行

`codex-resume` 或 `codex-resume gui` 启动桌面程序。请将 `SESSION_ID` 设为 `sessions` 中的完整会话 ID，将 `BATCH` 设为 `schedule` 返回的批次号。**preview 仅预览，schedule 立即登记真实计划。** 三种选择方式必选其一，首次检查方式最多选一种。完整语法见 `codex-resume schedule --help`。

```bash
export PATH="$HOME/.local/bin:$PATH"
codex-resume sessions
codex-resume preview --sessions 3 --auto
codex-resume preview --projects 2 --wait 2.5 --parallel 2
codex-resume preview --ids "$SESSION_ID" --at "2031-01-02 09:30"
codex-resume schedule --ids "$SESSION_ID" --auto --loop --buffer 10 --fallback 5
codex-resume plans
codex-resume log "$BATCH"
codex-resume cancel "$BATCH"
```

| 参数 | 作用与默认值 |
| --- | --- |
| `--sessions N` | 最近 N 个主会话 |
| `--projects N` | 最近 N 个工作目录中的所有主会话 |
| `--ids LIST` | 完整 UUID，以逗号或空格分隔，自动去重 |
| `--wait H` | 从确认开始等待，默认 5 小时 |
| `--auto` | 按刷新时间加延迟，无法识别时用备用等待 |
| `--at "YYYY-MM-DD HH:MM"` | 未来本地时间，24 小时制 |
| `--loop` | 仅在再次额度中断后循环，默认关闭 |
| `--buffer M` | 0–10080 分钟，默认 5，用于自动首次检查及后续刷新 |
| `--fallback H` | 0.001–8760 小时，默认 5，与首次等待范围一致 |
| `--parallel N` | 每批并发数，默认 1，上限为选中数 |
| `--output PATH` | 共享输出路径，可重复指定，强制串行 |
| `cancel BATCH --stop` | 同时停止本批客户端，仅在确认轮次归属后请求远端中止 |

图形界面还允许指定模型 ID，默认沿用原模型。[配置与用法](docs/usage.md)

## 隐私与兼容性

程序在本机读取会话元数据和事件，保存含名称、目录、标识符的计划及锁文件、时间日志。管理器不读取认证文件，不添加遥测，不外发日志。续跑会向 Codex 提交[继续指令](src/prompt.txt)。Codex 会按已有权限运行，可能访问网络、消耗额度并修改文件。仅选择可信项目，避免手动并发操作同一会话。

本版使用模拟数据、模拟 CLI 和模拟 systemctl 测试，在 Linux Mint 22.1、Python 3.12 环境核对了 CLI 版本与帮助信息。未用真实账户触发额度耗尽及恢复。本地数据库、套接字协议、事件格式可能随版本变化。状态不明、已运行、正常完成、用户中止或其他错误均跳过。缺少兼容守护进程时仅支持严格匹配的权限配置。[安全说明](SECURITY.md)

## 维护与常见问题

在源码目录运行 `bash update.sh` 快进更新，或运行 `bash uninstall.sh` 卸载。卸载前请取消活动计划。两种操作均保留配置、历史和 Codex 文件。

- **列表为空**　检查 `CODEX_HOME`、数据库结构和主会话身份。
- **未按时唤醒**　运行 `systemctl --user list-timers --all`。关闭窗口不影响计划，注销和休眠可能推迟执行。
- **会话被跳过**　运行 `codex-resume log "$BATCH"` 查看原因。周额度缺少可靠恢复时间时停止自动尝试。

[安装](docs/installation.md) · [排错](docs/troubleshooting.md) · [架构](docs/architecture.md) · [参与贡献](CONTRIBUTING.md) · [MIT 许可](LICENSE)
