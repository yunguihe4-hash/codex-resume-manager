# English quick start

Codex Resume Manager is an independent Linux scheduler for existing Codex CLI sessions. Install the [desktop dependencies](../README.md) and log in with the native official CLI 0.180.0. From this repository run `bash install.sh`, then `~/.local/bin/codex-resume gui`. The GUI is in Chinese.

Start Codex normally with `codex` in a trusted project. After a quota interruption, select sessions by title and directory, set a time or automatic reset plus a delay, and preview before confirming. A verified shared writer can stay open. An independent writer, including the tested sandbox and approval overrides via `-c`, requires a normal exit once all work has stopped. Never remove locks. Avoid unsandboxed access and unattended approvals unless you understand the risks. The tool cannot extend quota. The [retry policy](scheduling.md) is tested with simulated quota responses.

```bash
~/.local/bin/codex-resume sessions
~/.local/bin/codex-resume preview --sessions 1 --auto --buffer 5
~/.local/bin/codex-resume schedule --ids "$session_id" --auto --buffer 5
~/.local/bin/codex-resume plans
~/.local/bin/codex-resume log "$batch_id"
~/.local/bin/codex-resume cancel "$batch_id"
```

Set the variables to IDs from your own lists. Preview and schedule evaluate selectors separately. Prefer fixed IDs. Alternatives include `--at "YYYY-MM-DD HH:MM"` in local time or `--wait HOURS`. Use `--loop` to continue across new quota interruptions, `--fallback HOURS` for unknown resets outside the boundary retry period, `--parallel N` for batch capacity and repeated `--output PATH` for shared writes. Keep user services running. The GUI supports per-session cancellation, stopping and restoration. A stop is withheld if running tools or client ownership cannot be ruled out or verified.

Copy [the sample](../examples/config.json) to `~/.config/codex-resume-manager/config.json` only if desired. Use absolute paths for optional `codex_home` and `codex`. Environment variables `CODEX_HOME` and `CODEX_BIN` take priority. Set global capacity in the GUI. See [upgrade and removal](installation.md) and [security](../SECURITY.md).
