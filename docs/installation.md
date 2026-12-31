# Linux installation

Follow [Quick start](../README.md). Install distribution dependencies with your normal package manager. The three project scripts run as your desktop user. Never use sudo for them. Configure Codex separately and run `codex --version`. The installer checks the executable, systemd user connection, Python, GTK and SVG loader. An unsupported CLI can still open the manager, but scheduling is blocked.

For a release archive, download the .tar.gz and SHA256SUMS into the same directory, then run

```sh
sha256sum -c SHA256SUMS
tar xzf codex-resume-manager-2.0.0.tar.gz
cd codex-resume-manager-2.0.0
bash install.sh
```

| Location | Purpose |
| --- | --- |
| `~/.local/share/codex-resume-manager` | Program, icon, help and a private venv with read-only use of system Python packages |
| `~/.local/bin/codex-resume` | Launcher. Add `~/.local/bin` to PATH if needed |
| `~/.local/share/applications` | Menu entry, also copied to the XDG desktop unless disabled |
| `~/.config/codex-resume-manager/config.json` | Optional preferences, never replaced on upgrade |
| `~/.local/state/codex-resume-manager` | Plans, attempt locks and logs |
| `$XDG_CONFIG_HOME/systemd/user` | Per-batch service and persistent timer. Defaults to `~/.config/systemd/user` |

The default interpreter is `/usr/bin/python3`. Set `CRM_PYTHON` to a compatible system interpreter if needed. The installer does not run pip or change Conda. It refuses an unrelated launcher, including older private deployments. Keep just one scheduler for any given session. Existing v1 public state stays in place. Other private installations are never imported automatically.

Run `bash update.sh` in a tracked checkout. It pulls with `--ff-only` and reinstalls. For archives, extract a newer release and run its installer. Close the GUI and allow running workers to finish first. Pending timers keep their existing paths. Back up local state privately before a major upgrade. To remove, cancel all active batches, wait for workers to exit and run `bash uninstall.sh`. Retained state may contain private information.
