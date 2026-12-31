# 回归测试与复现

所有测试仅用合成会话。基础测试需要 GTK、Xvfb、xauth 和运行依赖。基础套件使用临时 HOME、模拟 CLI 和模拟 systemctl，检查生成的单元，并用 GTK 重开计划。其余测试分开运行。

```bash
bash tests/run.sh
for mode in faults matrix unattended; do /usr/bin/python3 -B tests/test_suite.py "--$mode"; done
```

以下测试需要可用的真实 systemd 用户会话。使用独立临时目录、合成客户端与随机 cr-sim- 单元。timers 会模拟测试 worker 崩溃。请在测试用户下运行。

```bash
/usr/bin/python3 -B tests/test_suite.py
/usr/bin/python3 -B tests/test_suite.py --live
/usr/bin/python3 -B tests/test_suite.py --timers
xvfb-run -a -s "-screen 0 1800x1100x24" /usr/bin/python3 -B tests/test_suite.py --gui
```

原生集成测试需 tmux 和 Linux 原生 0.180.0 可执行文件。在独立 HOME 与 CODEX_HOME 中启用同版本官方服务，以本机回环端点返回模拟 Responses 与 HTTP 429。测试用合成启动提示，不向现有终端发送按键。测试结束只关闭自己创建的隔离终端和测试服务。调度时钟仅在测试进程内推进。

```bash
for mode in {A..P}; do /usr/bin/python3 -B tests/native.py "$mode"; done
for mode in A B C E F G H I K L O; do /usr/bin/python3 -B tests/native.py "$mode" --cold; done
for mode in A B D N; do /usr/bin/python3 -B tests/native.py "$mode" --cold --drift; done
for option in manual detach stop again; do /usr/bin/python3 -B tests/native.py A "--$option"; done
/usr/bin/python3 -B tests/native.py D --again
```

| 范围 | 核验内容 |
|---|---|
| 01–08 启动与恢复 | 16 种命令组合，真实 PTY、进程、写锁、服务归属。检查同一 UUID、原始提示出现在恢复请求、原目录、模型、推理强度、沙箱和审批前后一致。另测终端退出、服务退出、默认权限变化。 |
| 09–14 时间与次数 | 指定时间、自动窗口、延迟、提前唤醒、循环多轮、有效单次、再次拒绝、人工接管。真实 CLI 的 429 与后续允许请求均由本地端点产生。 |
| 15–20 资源 | 批次独立、全局限流、批内并行、重复唤醒、会话互斥、工作目录及嵌套共享路径冲突。 |
| 21–25 控制 | 取消后续、停止本轮、彻停、同批单独停止、恢复、保留手动进程。另测官方远程定向中止后原终端与写锁保持。 |
| 26–30 安装与后台 | GTK 关闭、重开、历史、用户级定时器、崩溃恢复、旧字段兼容、安装更新卸载。 |

未实测真实在线额度刷新、实际在线模型执行、真实作业调度平台、跨机器路径互斥、所有发行版和其他 CLI 版本。测试中的权限核验基于真实 CLI 记录的生效策略，未以破坏性命令探测权限边界。
