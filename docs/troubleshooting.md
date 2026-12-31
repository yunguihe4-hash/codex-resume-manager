# Troubleshooting

| Symptom | What to check |
| --- | --- |
| No launcher | Run `~/.local/bin/codex-resume gui` in a desktop terminal. Check GTK, SVG support and XDG desktop settings. Some desktops disable icons. |
| History cannot load | Check `CODEX_HOME`. The reader needs `state_5.sqlite` with compatible threads and session metadata. It skips archived, attached, sub-agent, malformed and mismatched records. Do not edit the database. |
| Unknown state | Wait for rollout writes to finish and refresh. If the format changed, resume manually with the official client. |
| No timer | Inspect `systemctl --user status` and `systemctl --user list-timers --all`. A user manager must be available. |
| Waiting after logout | Check your desktop's user-service lifetime. No persistent login settings are modified by the installer. |
| Rejected just after reset | Check the last and latest reset, denial count and countdown. A new server window takes precedence over short retries. After eight short retries without a new window, check account limits before scheduling again. |
| Five-hour wait | Check the fallback setting, shared quota and plan creation version. Upgrading does not rewrite a saved deadline. If an older wait is no longer appropriate, verify the turn and quota, cancel future runs and review preflight before scheduling again. |
| Resume skipped | Verify the version, changed workspace, permission profile, active writer, model, pending decision and batch log. Local fallback is deliberately limited. Keep the original daemon available when needed. |
| Uninstall refused | Cancel all waiting plans and let running clients stop. Recheck `codex-resume plans`. |

The GUI targets a large desktop. Small displays may need lower scaling. After an abrupt shutdown check the batch state before trying again. Never publish raw diagnostic output or remove attempt files to force retries.
