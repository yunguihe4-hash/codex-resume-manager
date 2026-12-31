# Codex Resume Manager · Codex 续跑管理器

面向 Linux 的 Codex CLI 自动续跑管理器。照常在终端使用官方 Codex，额度中断后在一个 GTK 窗口选择已有会话，安排定时恢复、多会话并行和无人值守执行。关闭窗口后，用户级 systemd 定时器继续工作。

本项目是第三方独立开源工具，与 OpenAI 无官方隶属关系。使用者须自行安装并登录官方 Codex CLI。工具不增加账户额度，不绕过额度限制。只有确认中断、达到恢复时间并通过安全检查才会尝试提交。账户实际可用额度由服务端决定。

**English** — An independent Linux desktop scheduler for existing Codex CLI sessions. It checks quota interruptions, coordinates parallel batches and resumes the original thread when safe. Requires an authenticated official CLI. No affiliation with OpenAI. See the [English guide](docs/usage.md).

![使用合成会话展示选择、时间与并行设置](assets/screenshots/loop.png)

## 安装

验证环境为 Linux Mint 22.1、Python 3.12、GTK 3 和原生 Linux Codex CLI **0.180.0**。仅此 CLI 版本开放调度。需要 Python 3.11 以上、PyGObject、WebSockets、SQLite、SVG 加载器、Linux procfs、用户级 systemd 和图形桌面。Ubuntu 24.04 或 Mint 22 可安装以下依赖。

```bash
sudo apt install git python3-venv python3-gi python3-websockets gir1.2-gtk-3.0 librsvg2-common xdg-user-dirs fonts-noto-cjk
```

先按[官方 CLI 说明](https://developers.openai.com/codex/cli/)安装并登录，在项目中至少使用一次。以普通桌面用户运行以下命令。

```bash
codex --version
systemctl --user status --no-pager
git clone https://github.com/yunguihe4-hash/codex-resume-manager.git
cd codex-resume-manager
bash install.sh
~/.local/bin/codex-resume gui
```

应用菜单与启用的 XDG 桌面各注册同一个管理器入口。部分桌面须右键选择“允许启动”。安装不创建续跑计划，无需另装启动器。也可以下载 [v2.0.0 源码和校验文件](https://github.com/yunguihe4-hash/codex-resume-manager/releases/tag/v2.0.0)，参见[离线解包与路径](docs/installation.md)。

## 快速入门与过夜续跑

1. 在可信项目目录运行 **`codex`**。让 Codex 正常工作。遇到额度中断后，保留终端，打开 **Codex 续跑管理器**。
2. 在 **配置续跑** 刷新历史。按项目名、工作目录、标题或 ID 搜索，勾选一个或多个主会话。按最近项目选择会包含同一目录下的多个会话，请核对完整路径。
3. 选 **单次续跑** 或 **循环续跑**。推荐自动识别恢复时间，按需设置延迟，核对批次并行数和共享输出。
4. 点 **预检与计划摘要**。如果要保留原终端过夜，确认目标显示绿色 **可保留原终端自动续跑**。确认创建后到 **计划管理** 查看下一次检查时间。无需在原窗口重复发送指令。
5. 可关闭管理器。让电脑保持唤醒、网络可用、用户服务运行和登录有效。执行期间遇到审批或问题仍需人工处理。次日核对日志、会话与实际成果。

![使用合成记录的预检示例](assets/screenshots/preview.png)

| 预检提示 | 如何处理 |
|---|---|
| 🟢 可保留原终端自动续跑 | 官方共享服务持锁且原轮次已结束，通过同一服务恢复。 |
| 🟢 可后台恢复原会话 | 没有冲突写锁，可用官方 exec resume 恢复原 ID。 |
| 🟠 需先退出原 Codex 会话 | 独立进程占有写锁。可以先创建等待计划。确认没有工作正在执行后正常退出该会话，保留 shell 即可。 |
| 🔵 当前正在执行任务 | 不会并发提交。若首次检查时仍在运行，可能跳过，请在中断后复查。 |
| ⚪ 当前无需续跑 | 已完成或已中止，管理器不会自行重开。 |
| 🔴 无法核实或异常 | 检查版本、权限、模型、服务、目录、人工决策和已有计划。不要删锁或修改会话记录。 |

## Codex 启动方式与自动续跑兼容性

以下为可信目录、默认权限起点、原生 CLI 和同版本官方服务的隔离实测。每条命令在测试中另带一个合成初始提示。G 单独使用权限配置文件。表中“工作区”指 `workspace-write`，“完全”指 `danger-full-access`。审批列为会话实际策略。保留终端指原交互进程仍在，且自动请求已成功完成。

| 组 | 启动命令 | 沙箱 / 审批 | 原生共享服务 | 保留原终端 | 自动续跑 | 需先退出 | 原因 | 建议 | CLI |
|---|---|---|---|---|---|---|---|---|---|
| A | `codex` | 工作区 / on-request | 是 | 是 | 是 | 否 | 服务持锁 | 日常首选 | 0.180.0 |
| B | `codex --dangerously-bypass-approvals-and-sandbox` | 完全 / never | 是 | 是 | 是 | 否 | 服务持锁 | 慎用 | 0.180.0 |
| C | `codex --sandbox danger-full-access --ask-for-approval never` | 完全 / never | 是 | 是 | 是 | 否 | 服务持锁 | 确需完全权限时选用 | 0.180.0 |
| D | `codex -c 'sandbox_mode="danger-full-access"' -c 'approval_policy="never"'` | 完全 / never | 否 | 否 | 退出后 | 是 | 权限覆盖，独立持锁 | 下次用 C | 0.180.0 |
| E | `codex --cd "$project"` | 工作区 / on-request | 是 | 是 | 是 | 否 | 服务持锁 | 核对目录 | 0.180.0 |
| F | `cd "$project" && codex` | 工作区 / on-request | 是 | 是 | 是 | 否 | 服务持锁 | 等同 A | 0.180.0 |
| G | 配置文件设置完全权限后 `codex` | 完全 / never | 是 | 是 | 是 | 否 | 服务持锁 | 避免全局放宽 | 0.180.0 |
| H | `codex --cd "$project" --dangerously-bypass-approvals-and-sandbox` | 完全 / never | 是 | 是 | 是 | 否 | 服务持锁 | 慎用 | 0.180.0 |
| I | `codex --cd "$project" --sandbox danger-full-access --ask-for-approval never` | 完全 / never | 是 | 是 | 是 | 否 | 服务持锁 | 核对目录和风险 | 0.180.0 |
| J | `codex --cd "$project" -c 'sandbox_mode="danger-full-access"' -c 'approval_policy="never"'` | 完全 / never | 否 | 否 | 退出后 | 是 | 权限覆盖，独立持锁 | 下次用 I | 0.180.0 |
| K | `codex --sandbox danger-full-access` | 完全 / on-request | 是 | 是 | 是 | 否 | 服务持锁 | 仍可能需审批 | 0.180.0 |
| L | `codex --ask-for-approval never` | 工作区 / never | 是 | 是 | 是 | 否 | 服务持锁 | 越界操作可能失败 | 0.180.0 |
| M | `codex -c 'sandbox_mode="danger-full-access"'` | 完全 / on-request | 否 | 否 | 退出后 | 是 | 独立持锁 | 下次按需用 K | 0.180.0 |
| N | `codex -c 'approval_policy="never"'` | 工作区 / never | 否 | 否 | 退出后 | 是 | 独立持锁 | 下次按需用 L | 0.180.0 |
| O | `codex -c suppress_unstable_features_warning=true` | 工作区 / on-request | 是 | 是 | 是 | 否 | 允许的布尔选项 | 以预检为准 | 0.180.0 |
| P | `codex --no-daemon` | 工作区 / on-request | 否 | 否 | 退出后 | 是 | 显式禁用共享服务 | 下次用 A | 0.180.0 |

G 使用隔离的 `config.toml` 顶层设置 `sandbox_mode="danger-full-access"` 和 `approval_policy="never"`。**关闭沙箱和审批可让命令在当前用户权限内修改项目之外的数据，无需逐次确认。** 普通任务推荐 A，完全权限仅在你理解风险且有明确需求时选 C。已有配置、组织策略、安装方式及服务版本也会影响结果。管理器按实时锁归属判断。详见[源码依据与验证方法](docs/architecture.md)。

## 时间、次数与并行

- **指定日期和时间** 使用本机时区，精确到分钟。选择未来时间。固定等待从确认创建时开始。两者控制首次检查，早于已知恢复时间时先等待，检查不会消耗有效次数。
- **自动识别** 根据额度错误、账户窗口和可识别的时间文字估算，已知未来恢复时间加自定延迟。缺失时使用备用等待。周额度没有可信恢复时间时停止自动尝试。
- **单次有效续跑** 遇锁排队、未启动或请求直接被额度拒绝时保留机会。已有工作后再次耗尽不再自动发起。结果不明时保留执行凭据，避免重复。
- **循环续跑** 仅在再次确认额度中断时安排下一轮。正常完成即结束。手动继续会使旧轮次失效，循环模式可跟踪新一轮的额度中断。详见[调度规则](docs/scheduling.md)。
- **全局最大并行数** 默认 4，保存后所有批次共享。批次上限控制本批同时运行数，默认 1。两个上限为 2 的批次可在全局 4 时各运行两个。降低全局值不会杀掉现有任务。
- **共享输出路径** 填写绝对路径，多条用分号隔开。一个批次的所有目标共用这些路径。相同及嵌套目录互斥。不同批次写入同一外部目录时，两边都要声明。管理器无法发现任意外部程序的写入。

## 只停止指定会话

![合成计划和控制按钮](assets/screenshots/tasks.png)

在 **计划管理** 展开批次，勾选会话或整批，使用底部按钮或右键菜单。确认框列出范围。

| 操作 | 效果 |
|---|---|
| 取消未来续跑 | 取消排队和未来检查，保留本轮。 |
| 停止当前续跑 | 仅中止归属已核实的本轮。循环计划允许后续安全检查。 |
| 彻底停止 | 先取消后续，再请求停止选中的本轮。 |
| 恢复计划 | 复核原轮次、执行凭据、权限、目录和时间后重排。已完成、已手动接管或归属不清时拒绝。 |

有未结束的工具调用、子进程或归属疑点时会保留执行现场。查看 **会话锁详情**、计划、当前状态和执行日志。不会取消外部提交的计算作业。

## 常见问题、升级与卸载

- **到点没执行？** 查看预检和计划日志，检查最新额度时间、工作目录、并行上限及锁。独立持锁时会自适应等待，最长约三分钟复查一次。不要强制结束工作中的 Codex。
- **历史为空？** 检查 `CODEX_HOME`、CLI 版本和登录，先用官方 CLI 创建一次普通会话。归档、附属、子代理和无法确认身份的记录会被过滤。
- **能一直无人值守吗？** 断网、休眠、注销、人工审批、周额度日期缺失、非额度错误均可能阻止执行。完成一轮不代表项目已验收。更多见[排错](docs/troubleshooting.md)。
- **升级** 先关闭旧界面，等当前执行完成。在跟踪 main 的源码目录运行 `bash update.sh`。v1.0.0 的计划、日志、锁、配置路径保留。v2 删除手动换模型入口，要求不同模型的旧计划请取消后用原模型重建。旧计划缺乏轮次依据且出现新活动时停止待核实。
- **卸载** 取消活动计划并等待本轮结束，再运行 `bash uninstall.sh`。保留用户配置、历史记录及 Codex 数据。参见[隐私和执行风险](SECURITY.md)。

## 测试范围与限制

真实 Codex CLI、隔离 PTY、官方原生 App Server、内核文件锁、进程身份、GTK、用户 systemd 和安装脚本已在 Linux 测试。模型响应与 HTTP 429 均由回环端点模拟。时间边界另用进程内测试时钟验证。**没有验证真实在线账户耗尽再刷新**，没有对其他 CLI 版本、非原生包装器、自定义模型提供商或所有权限配置作兼容承诺。见[回归矩阵](docs/testing.md)。MIT 许可证。
