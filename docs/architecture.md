# Components and boundaries

- `runtime.py` locates user data, reads preferences and checks the CLI version. `sessions.py` reads SQLite in read-only mode and parses JSONL events. It checks an existing local Codex app server over a verified Unix socket when it owns the writer lock.
- `gui.py` and `cli.py` share the selector, forecast and plan store. Both defer task registration until requested.
- `engine.py` writes JSON plans through atomic replacement. Each batch gets a persistent systemd timer and a short-lived worker. Only a verified session may reach `codex exec resume`. Client output is discarded. A random marker identifies the resulting turn.
- `tools/deploy.py` installs only the runtime file list. The test harness creates a temporary home, mock executable, mock systemctl, SQLite database and synthetic rollouts.

The included SVG consists of original geometric primitives. No third-party icons, fonts, libraries or Codex binaries are bundled. Python (PSF), GTK 3 and PyGObject (LGPL), websockets (BSD-3-Clause on the tested system), librsvg and systemd are supplied by the host. Their licenses remain separate. Test screenshots show the application using system UI rendering.

## Native compatibility in CLI 0.180.0

The [launch exclusion rules](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/tui/src/daemon_startup.rs) distinguish config overrides from dedicated flags. [Startup orchestration](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/tui/src/startup_orchestration.rs) handles discovery and elevated access. See the [CLI reference](https://developers.openai.com/codex/cli/reference/) and [App Server protocol](https://developers.openai.com/codex/app-server/).

The [writer guard](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/rollout/src/writer_lock.rs) and [local thread store](https://github.com/openai/codex/tree/rust-v0.180.0/codex-rs/thread-store/src/local) retain exclusive ownership. The manager probes the existing lock without deleting it. It matches the device and inode in procfs, daemon PID record, boot ID, process start ticks, executable, Unix socket ownership and kernel peer credentials. The server binary must match the CLI binary. Read-only thread metadata and the last turn must agree with the original ID, path, model, reasoning effort and local session evidence. The manager checks the binding and file signature again before launch.

[Remote exec](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/exec/src/remote.rs) resumes by UUID through the owning server. [Local exec](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/exec/src/lib.rs) inherits thread permissions without launch overrides. A foreign writer cannot be transferred by this protocol. A temporary watch may wake the ordinary scheduler on lock release or a new turn. It cannot send prompts. A durable claim prevents duplicate launches after an uncertain exit. A successful check cannot rule out competing user input after the check.
