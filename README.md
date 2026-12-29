<p align="center"><img src="assets/icon.svg" width="84" alt="Codex Resume Manager"></p>
<h1 align="center">Codex Resume Manager</h1>

[![Release](https://img.shields.io/github/v/release/yunguihe4-hash/codex-resume-manager)](https://github.com/yunguihe4-hash/codex-resume-manager/releases/latest)
[![MIT](https://img.shields.io/badge/license-MIT-087766)](LICENSE)
[![Linux](https://img.shields.io/badge/Linux-systemd-17416a)](docs/installation.md)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab)](docs/installation.md)
[![CI](https://github.com/yunguihe4-hash/codex-resume-manager/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/yunguihe4-hash/codex-resume-manager/actions/workflows/ci.yml)

**English** · [简体中文](README.zh-CN.md)

When a usage limit interrupts a Codex CLI task, select the existing session and schedule a check for later. Close the window and let a user-level systemd timer handle the wait. Review the outcome in the task manager or from a terminal.

Independent third-party software. No affiliation with or endorsement by OpenAI. Scheduling does not increase, change or bypass official usage limits.

![GTK session browser and live schedule preview, synthetic projects](assets/screenshots/main.png)

## Quick start

Use a Linux desktop with a systemd user session, Python 3.11+, GTK 3, PyGObject, SVG support, Python websockets and an already configured Codex CLI. The UI and operational messages are in Simplified Chinese. **Version 1.0.0 accepts codex-cli 0.180.0 only** and needs a compatible local session database. Check `codex --version` first.

On Ubuntu 24.04 or Linux Mint 22, install any missing distribution packages once.

```bash
sudo apt install git python3-venv python3-gi python3-websockets gir1.2-gtk-3.0 librsvg2-common xdg-user-dirs fonts-noto-cjk
```

Run as your desktop user.

```bash
git clone https://github.com/yunguihe4-hash/codex-resume-manager.git
cd codex-resume-manager
bash install.sh
~/.local/bin/codex-resume
```

Open **Codex Resume Manager** from the application menu or trust the desktop launcher if prompted. Installation creates no jobs. In **配置续跑**, select sessions, choose a mode and inspect **查看计划摘要**. Confirm **创建续跑计划** only after reviewing permissions and paths. Use **计划管理** for status, logs and cancellation.

## Choosing a schedule

- **Once** makes at most one resume attempt per session. Use it for an overnight check after a known reset.
- **Loop** waits again only when the new turn belongs to this batch and ends with another confirmed quota error. Useful for a longer task that may span several windows.
- **Parallel work** runs independent projects together. Shared or nested directories are serialized. Declare shared external outputs explicitly.

The reader looks for a terminal quota error and considers reset timestamps, exhausted quota windows and supported English “try again” dates. The latest valid boundary wins. With a 10-minute buffer, an 08:00 reset becomes an 08:10 check. When unknown, the fallback runs without that buffer. Manual and fixed checks still respect known limits. [Scheduling rules](docs/scheduling.md)

```mermaid
flowchart TD
  A["Preview and confirm"] --> B["Wait for systemd timer"]
  B --> C{"Confirmed quota stop and safe session?"}
  C -->|No| D["Log and stop"]
  C -->|Yes| E{"Reset still pending?"}
  E -->|Yes| B
  E -->|No| F["Lock workspace and attempt resume"]
  F --> G{"Loop and new quota stop?"}
  G -->|No| D
  G -->|Safe retry| B
```

### Desktop gallery

Captured directly from GTK with synthetic projects and a mock scheduler. Open a screenshot for full size.

| Selection | Once | Loop |
| --- | --- | --- |
| ![Selection](assets/screenshots/selection.png) | ![Once](assets/screenshots/once.png) | ![Loop](assets/screenshots/loop.png) |
| Date and time | Preview | Batches |
| ![Calendar](assets/screenshots/calendar.png) | ![Preview](assets/screenshots/preview.png) | ![Tasks](assets/screenshots/tasks.png) |

## Command line

`codex-resume` or `codex-resume gui` opens the desktop app. Set `SESSION_ID` to an ID from `sessions` and `BATCH` to the batch ID returned by `schedule`. **Preview is read-only for scheduling. Schedule registers a real timer immediately.** Choose exactly one selector and at most one first-check option. Use `codex-resume schedule --help` for syntax.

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

| Option | Meaning and defaults |
| --- | --- |
| `--sessions N` | Latest N main sessions |
| `--projects N` | All main sessions in the N latest working directories |
| `--ids LIST` | Full UUIDs separated by commas or spaces, deduplicated |
| `--wait H` | Wait from confirmation, default 5 hours |
| `--auto` | Use reset plus buffer, otherwise fallback |
| `--at "YYYY-MM-DD HH:MM"` | Future local time, 24-hour clock |
| `--loop` | Retry on fresh quota failures, off by default |
| `--buffer M` | 0–10080 minutes, default 5, for auto and subsequent resets |
| `--fallback H` | 0.001–8760 hours, default 5, same range as wait |
| `--parallel N` | Concurrency per batch, default 1, capped at selection size |
| `--output PATH` | Repeat for shared paths. Forces serial execution |
| `cancel BATCH --stop` | Also stop this client. Server interruption requires proven turn ownership |

The GUI can also override the model ID. By default it inherits the session model. [Configuration and usage](docs/usage.md)

## Privacy and compatibility

The manager reads local session metadata and rollout events. It keeps plan names, paths, IDs, locks and timing logs on this machine. It does not read credential files, add telemetry or send logs anywhere. Resuming starts Codex with a [continuation instruction](src/prompt.txt). Codex can use the network, consume quota and change files under the session's existing permissions. Review trusted workspaces and avoid concurrent manual edits.

Tests use synthetic data, a mock CLI and simulated systemctl. CLI version and help were checked locally on Linux Mint 22.1 with Python 3.12. No live account or quota reset was exercised for this release. Private database, socket and event formats may change. Unsupported states, active sessions, completed turns, cancellations and unrelated errors are skipped. Without a compatible local daemon, only narrowly matched permission profiles work. [Security](SECURITY.md)

## Maintenance and FAQ

From the checkout, run `bash update.sh` for a fast-forward update or `bash uninstall.sh` to remove the app. Cancel active plans first for removal. Both preserve configuration, history and Codex files.

- **Empty list?** Check `CODEX_HOME`, the database schema and whether the session is a main user thread.
- **No wake-up?** Check `systemctl --user list-timers --all`. Closing the GUI is safe. Logout or suspend can delay work.
- **Skipped?** Inspect `codex-resume log "$BATCH"`. A missing reset for a weekly limit stops automatic retries.

[Installation](docs/installation.md) · [Troubleshooting](docs/troubleshooting.md) · [Architecture](docs/architecture.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)
