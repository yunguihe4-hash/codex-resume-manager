# Regression tests

Use a dedicated test account for desktop and systemd integration tests. The fixtures contain synthetic sessions. Never give the tests live session logs or authentication data.

## Isolated checks

Install the runtime dependencies plus Xvfb and xauth. The basic suite uses an empty HOME, synthetic CLI and simulated systemctl. It exercises installation, upgrade, removal, timer generation and GTK history after reopening. The quota tests run workers and child processes with a test clock and synthetic event streams. CI runs the first command.

```bash
bash tests/run.sh
for mode in faults matrix unattended; do /usr/bin/python3 -B tests/test_suite.py "--$mode"; done
```

## Linux integration

These tests need a working systemd user session. They create private temporary directories and randomly named cr-sim- units. The timers case deliberately crashes an isolated worker to check restart behavior.

```bash
/usr/bin/python3 -B tests/test_suite.py
/usr/bin/python3 -B tests/test_suite.py --live
/usr/bin/python3 -B tests/test_suite.py --timers
xvfb-run -a -s "-screen 0 1800x1100x24" /usr/bin/python3 -B tests/test_suite.py --gui
```

## Native CLI integration

Install tmux and the official native Linux CLI 0.180.0. Each case starts a private terminal, HOME, CODEX_HOME and matching official service. A loopback endpoint supplies synthetic Responses and HTTP 429 errors. Cleanup targets only the test terminal and test service. The scheduler clock changes only inside the test process.

```bash
for mode in {A..P}; do /usr/bin/python3 -B tests/native.py "$mode"; done
for mode in A B C E F G H I K L O; do /usr/bin/python3 -B tests/native.py "$mode" --cold; done
for mode in A B D N; do /usr/bin/python3 -B tests/native.py "$mode" --cold --drift; done
for option in manual detach stop again boundary; do /usr/bin/python3 -B tests/native.py A "--$option"; done
/usr/bin/python3 -B tests/native.py D --again
```

| Coverage | Checks |
| --- | --- |
| Launch and resume | The [16 launch cases](../README.md#launch-command-compatibility) use real PTYs, process inspection, writer locks and server ownership. Check the same UUID, initial prompt in resumed context, original directory, model, reasoning effort, sandbox and approval. Also test client exit, server exit and changed defaults. |
| Timing and accounting | Manual time, automatic detection, buffer, early checks, single and loop modes, partial work and manual takeover. Check a repeated reset, three quota-only denials followed by a single success, a later reset, weekly limits and the retry cap. |
| Shared server | The boundary case keeps the original terminal open and checks the server lock, shared deadline and 60, 120 and 300 second delays before success. |
| Resources | Independent batches, global and per-batch limits, duplicate wakes, session exclusion, working directories, nested outputs and shared quota deadlines. |
| Controls | Cancel, stop, stop completely, isolate one session, restore plans and protect manual clients. Check a targeted server interrupt leaves the terminal and writer intact. |
| Desktop and installation | GTK close and reopen, history, user timers, crash recovery, legacy state, installation, upgrade and removal. |

These tests use simulated model and quota responses. They cannot establish live account reset timing. They do not exercise cluster schedulers, cross-machine locks, every distribution or other CLI versions. Permission checks use effective policies recorded by the real CLI without destructive probes.
