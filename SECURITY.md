# Security and privacy

The maintained release line is 2.x. Schedule only trusted sessions in trusted directories.

## Execution and permissions

The manager reads the local session index through a read-only SQLite connection and checks rollout events. It sends a [fixed continuation prompt](src/prompt.txt) and a unique marker through the official CLI. Codex handles the model request, which can consume quota, use the network, run commands or write files. The manager does not read login secrets, upload logs, purchase quota or answer approval requests.

Resuming preserves the original authorization. An unrestricted session can run with full access again. The native resume command supplies no new sandbox or approval flags. Since v2, background resume can inherit full access by default. Set `allow_existing_full_access` to `false` to block that path for unlocked sessions, as in the [conservative example](examples/config.json). This setting does not restrict full-access sessions already hosted by the official shared server.

## Local safeguards

Locks coordinate one user and one manager state directory. Conditions can change after preflight. The final check and the server accepting a request cannot be made atomic. Avoid typing in a session as the manager submits a request. Protect your Linux account and installation directory. Process verification cannot defend against an attacker who controls your account.

Local state can include titles, identifiers, paths, times, process ownership and execution markers. Uninstallation retains it. Keep configuration, logs, screenshots and diagnostic output private. Never remove locks or attempt records to force a retry.

## Reporting

Use GitHub private vulnerability reporting if available. Otherwise, request a private contact channel without disclosing sensitive details publicly. Use synthetic examples for bug reports. Never post credentials, prompts, session history or private paths.
