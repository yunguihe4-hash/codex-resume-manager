# Components and boundaries

- `runtime.py` locates user data, reads preferences and checks the CLI version. `sessions.py` reads SQLite in read-only mode and parses JSONL events. It checks an existing local Codex app server via a Unix socket when present.
- `gui.py` and `cli.py` share the selector, forecast and plan store. Both defer task registration until requested.
- `engine.py` writes JSON plans through atomic replacement. Each batch gets a persistent systemd timer and a oneshot worker. Only a verified session may reach `codex exec resume`. Client output is discarded. A random marker identifies the resulting turn.
- `tools/deploy.py` installs only the runtime file list. The test harness creates a temporary home, mock executable, mock systemctl, SQLite database and synthetic rollouts.

The included SVG consists of original geometric primitives. No third-party icons, fonts, libraries or Codex binaries are bundled. Python (PSF), GTK 3 and PyGObject (LGPL), websockets (BSD-3-Clause on the tested system), librsvg and systemd are supplied by the host. Their licenses remain separate. Test screenshots show the application using system UI rendering.
