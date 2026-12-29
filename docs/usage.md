# Managing sessions

Start with `codex-resume sessions`. Each line includes the main thread ID, state, reset estimate, title and working directory. Search in the GUI or select recent projects to include every main session in those directories. Applying a selector replaces the current checkboxes. Search alone only narrows the view.

Preview one or more selections, then use the same options with `schedule`. Review the [parameter table](../README.md#command-line). Selectors run again at scheduling time. Pin exact IDs if activity could change the ordering. Relative deadlines start at confirmation. `plans` emits one JSON object per batch. `log` prints structured events. Treat both as private.

For custom defaults, copy [the sample](../examples/config.json) to `~/.config/codex-resume-manager/config.json`. Use positive decimal hours and integer buffer minutes. Optional `codex_home` and `codex` keys set the data directory and executable. Use absolute paths. The environment variables `CODEX_HOME` and `CODEX_BIN` take priority. Desktop sessions may lack shell settings. The installer records the executable, and registered services pin their executable and data directory.

The GUI inherits the original model by default. Clearing the inheritance checkbox enables a model ID override, which can change the thread default. No permission control is overridden by the model field.

**取消未来续跑** prevents subsequent attempts. **停止当前续跑** also requests termination of the current client. A daemon turn is interrupted only if its local marker matches. Independent processes or jobs previously submitted elsewhere may continue.
