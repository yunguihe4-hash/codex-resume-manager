# Codex Resume Manager

A Linux desktop application for scheduling and automatically resuming Codex CLI sessions interrupted by usage limits. It supports quota reset detection, configurable retry policies, concurrent scheduling, and per-session task management.

## Project overview

Keep using the official Codex CLI in your terminal. Select existing sessions in the manager, review the safety checks and schedule a resume. A systemd user timer runs each batch even after you close the desktop window.

This independent open-source project is unaffiliated with OpenAI. You must install and sign in to the official CLI yourself. **The manager cannot increase your quota or bypass usage limits.** Only the server can confirm that a request is allowed.

## Features

- Browse main sessions by project, directory, title or ID. Select individual sessions or several at once.
- Schedule a single effective resume or repeat after verified quota interruptions.
- Check the original thread, writer lock, working directory, permissions, model and pending decisions before sending a request.
- Coordinate parallel batches and protect shared output paths. Inspect logs and control individual sessions.

## Screenshots

The current desktop interface is available in Simplified Chinese. These screenshots use synthetic sessions.

![Session selection, schedule and concurrency settings](assets/screenshots/loop.png)

<details>
<summary>Preflight report and per-session controls</summary>

![Preflight report for a proposed batch](assets/screenshots/preview.png)

![Scheduled sessions and task controls](assets/screenshots/tasks.png)

</details>

## Requirements

- Linux desktop with procfs, GTK 3, SVG support and a running systemd user manager.
- Python 3.11 or later with venv, PyGObject, SQLite and websockets.
- **Official native Linux Codex CLI 0.180.0**. Scheduling is restricted to this tested version. Use a matching official App Server for a shared session.

The desktop was tested on Linux Mint 22.1 with Python 3.12. On Ubuntu 24.04 or Mint 22, install the desktop dependencies with

```bash
sudo apt install git python3-venv python3-gi python3-websockets gir1.2-gtk-3.0 librsvg2-common xdg-user-dirs fonts-noto-cjk
```

## Installation

Follow the [official CLI instructions](https://developers.openai.com/codex/cli/), sign in and start at least one session in a trusted project. Run the following commands as your desktop user.

```bash
codex --version
systemctl --user status --no-pager
git clone https://github.com/yunguihe4-hash/codex-resume-manager.git
cd codex-resume-manager
bash install.sh
~/.local/bin/codex-resume gui
```

The installer adds the same application to the menu and the XDG desktop where enabled. Some desktops require you to right-click the icon and allow launching. Installation creates no plans. For an archive installation, download the [versioned tarball and SHA256SUMS](https://github.com/yunguihe4-hash/codex-resume-manager/releases/latest) and follow the [verification instructions](docs/installation.md).

## Quick start

1. Run `codex` in the project directory. When a usage limit interrupts work, open the manager.
2. Refresh history on the first tab. Select the affected main sessions. A recent project can include several sessions, so check each full path.
3. Choose single or loop mode, set the first check, and review the delay, concurrency and shared outputs.
4. Open the preflight summary. To leave the terminal open overnight, look for the **green shared-server result**. Confirm the plan and check the next scheduled time on the plans tab.
5. You can close the manager. Keep the computer awake, the network available, the user service running and your login valid. Check the session and results afterward. The manager cannot answer questions or approve actions.

| Preflight result | What to do |
| --- | --- |
| Green, shared server | Leave the original terminal open. The verified official server owns the writer lock. |
| Green, background resume | No conflicting writer was found. The manager can use the official `exec resume` command with the original ID. |
| Orange, exit required | An independent client holds the lock. You can schedule a waiting plan. Once work has stopped, exit Codex normally. The shell can stay open. |
| Blue, busy | A task is active. The manager may skip the session if it is still busy at the first check. |
| Gray, no resume needed | The turn completed or was aborted. |
| Red, uncertain or unsafe | Review the version, service, directory, model, permissions, pending decisions and other plans. Never delete locks or edit history. |

See the [command-line guide](docs/usage.md) for preview, scheduling and log commands.

## Scheduling options

Choose a future local date and time to the minute, a fixed wait from confirmation, or automatic reset detection. A manual time or fixed wait sets the **first check**. If the quota window is still closed, the manager defers the request. Automatic mode adds your selected delay to a known future reset. Without one, it uses the configured fallback from registration.

### Single resume

A lock wait, failed launch or quota rejection before any work leaves the opportunity available. A prompt echo, initialization event or quota metadata alone does not count as work. If Codex produces output or starts a tool before another quota error, the single opportunity is spent. Ambiguous execution records require review.

### Loop resume

A new verified quota interruption can schedule another turn, even after partial work. Normal completion ends the loop. Continuing manually invalidates the old turn. Loop mode can follow a new manual turn that later hits a usage limit.

### Concurrency control

The global limit defaults to four active sessions across all batches. Each batch defaults to one. With a global limit of four, two batches capped at two can each run two sessions. Lowering the global limit leaves active work running.

The same session cannot run twice. Matching or nested working directories and declared shared outputs are mutually exclusive. Enter absolute output paths separated by semicolons in **every** batch that writes to them. The paths apply to all targets in that batch. The manager cannot detect arbitrary external writers.

## Session management

Expand a batch on the plans tab and select sessions or the whole batch. Use the bottom controls or context menu and verify the selection in the confirmation dialog.

| Action | Effect |
| --- | --- |
| Cancel future runs | Remove queued work and future checks while leaving the active turn alone. |
| Stop current run | Request a stop only for a verified manager-owned turn. A loop may still schedule a later check. |
| Stop completely | Cancel future work and request a stop for the selected active turns. |
| Restore plan | Recheck the thread, execution record, permissions, directory and timing. Completed, superseded or ambiguous turns cannot be restarted this way. |

A stop may be withheld if a tool or child process is active or ownership is uncertain. External jobs are never canceled. Use the lock details, plan history and execution log to investigate.

## Launch command compatibility

These results are from isolated runs in trusted projects using the native CLI and matching official server. Tests supplied a synthetic initial prompt and checked the effective sandbox and approval settings. **Workspace** means `workspace-write`. **Full** means `danger-full-access`. An open terminal means the original interactive client stayed running during a successful resume.

| Case | Launch command | Sandbox / approval | Shared server | Keep open | Auto resume | Exit first | Reason | Recommendation | CLI |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A | `codex` | Workspace / on-request | Yes | Yes | Yes | No | Server owns lock | Recommended | 0.180.0 |
| B | `codex --dangerously-bypass-approvals-and-sandbox` | Full / never | Yes | Yes | Yes | No | Server owns lock | Use with care | 0.180.0 |
| C | `codex --sandbox danger-full-access --ask-for-approval never` | Full / never | Yes | Yes | Yes | No | Server owns lock | Only if full access is required | 0.180.0 |
| D | `codex -c 'sandbox_mode="danger-full-access"' -c 'approval_policy="never"'` | Full / never | No | No | After exit | Yes | Independent writer | Use C next time | 0.180.0 |
| E | `codex --cd "$project"` | Workspace / on-request | Yes | Yes | Yes | No | Server owns lock | Check the path | 0.180.0 |
| F | `cd "$project" && codex` | Workspace / on-request | Yes | Yes | Yes | No | Server owns lock | Same as A | 0.180.0 |
| G | `codex` with full access in config | Full / never | Yes | Yes | Yes | No | Server owns lock | Avoid global full access | 0.180.0 |
| H | `codex --cd "$project" --dangerously-bypass-approvals-and-sandbox` | Full / never | Yes | Yes | Yes | No | Server owns lock | Use with care | 0.180.0 |
| I | `codex --cd "$project" --sandbox danger-full-access --ask-for-approval never` | Full / never | Yes | Yes | Yes | No | Server owns lock | Check the path and access | 0.180.0 |
| J | `codex --cd "$project" -c 'sandbox_mode="danger-full-access"' -c 'approval_policy="never"'` | Full / never | No | No | After exit | Yes | Independent writer | Use I next time | 0.180.0 |
| K | `codex --sandbox danger-full-access` | Full / on-request | Yes | Yes | Yes | No | Server owns lock | May require approval | 0.180.0 |
| L | `codex --ask-for-approval never` | Workspace / never | Yes | Yes | Yes | No | Server owns lock | Restricted actions can fail | 0.180.0 |
| M | `codex -c 'sandbox_mode="danger-full-access"'` | Full / on-request | No | No | After exit | Yes | Independent writer | Consider K | 0.180.0 |
| N | `codex -c 'approval_policy="never"'` | Workspace / never | No | No | After exit | Yes | Independent writer | Consider L | 0.180.0 |
| O | `codex -c suppress_unstable_features_warning=true` | Workspace / on-request | Yes | Yes | Yes | No | Accepted Boolean override | Check preflight | 0.180.0 |
| P | `codex --no-daemon` | Workspace / on-request | No | No | After exit | Yes | Server disabled | Use A next time | 0.180.0 |

Case G used top-level `sandbox_mode="danger-full-access"` and `approval_policy="never"` in an isolated `config.toml`. Prefer A for everyday use. Use C only if full access is necessary and you accept the risk.

> **Warning** Disabling sandboxing and approvals lets commands change files outside the project with your user privileges without asking first.

Local settings, organization policies, packaging and server versions can affect these results. Preflight checks actual lock ownership. See the [implementation and source references](docs/architecture.md).

## Quota recovery and retry policy

| After a quota denial | Next action |
| --- | --- |
| A credible future reset, including the same future time | Wait until that reset plus your delay. Honor longer windows. |
| A denial within 15 minutes after a known reset, with no new window | Wait 60, 120, 300 and 600 seconds, then 900 seconds per retry. Schedule at most eight short retries in this sequence. If the latest evidence still has no new window, stop for review. |
| Weekly limit without a credible reset | Stop automatic retries for that session. |
| No usable time outside a reset boundary | Apply the configurable fallback from the denial, normally five hours. |

Sessions with the same quota ID observe a shared deadline. A short retry sets a short wait unless a longer valid restriction is already in force. Details show the previous and latest reset, last call, rejection count, reason, next check and remaining wait. The server can still decline a request. See [timing rules](docs/scheduling.md).

## Troubleshooting

- **Why did a check make no request?** Inspect the wait reason, quota deadline, lock owner, directory and capacity. Independent locks are rechecked adaptively, up to about three minutes apart.
- **Why is history empty?** Check `CODEX_HOME`, login and CLI version. Archived, attached, child and unverified records are filtered out.
- **Why did unattended work stop?** A decision request, network failure, unknown weekly reset or non-quota error can require intervention. See [troubleshooting](docs/troubleshooting.md).

## Security and privacy

Schedule only trusted sessions. The original permissions and model are inherited. Keep logs, configuration, session identifiers and screenshots private. Read the [security policy](SECURITY.md) before enabling unattended execution.

## Upgrade and uninstallation

Close the old GUI and let active workers finish. In a checkout tracking main, run `bash update.sh`. For an archive, install the newer release over the existing version. Existing plans and their saved deadlines stay in place. Review any unusually long fallback saved by an older version. Do not remove execution records.

Version 2 keeps v1 state paths but removes model overrides. Cancel old plans requesting a different model and recreate them with the original model. A legacy plan without reliable turn evidence can stop for review after new activity.

To uninstall, cancel active plans, wait for current runs to finish and run `bash uninstall.sh`. Configuration, history and Codex data are retained. See [installation paths](docs/installation.md).

## Known limitations

Timers cannot wake a powered-off machine. Sleep or logout may delay execution. Local locks cannot coordinate separate machines. A completed turn does not prove the overall task succeeded. Other CLI versions, wrappers, custom providers and arbitrary permission profiles are outside the verified scope.

## Testing

The [regression suite](docs/testing.md) uses real Linux locks, processes, GTK, systemd user timers and the official CLI with an isolated App Server. The model endpoint and HTTP 429 responses are local simulations. Boundary tests advance only a test clock. The suite does not exhaust a live account or guarantee the timing of an online reset.

## License

[MIT](LICENSE)
