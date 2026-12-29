# Security

Schedule only workspaces you trust. A resumed turn may edit files and execute commands. Inspect the session's original permissions. A daemon-backed session can already have full access. The manager does not add approval bypass flags or grant additional access.

Without the daemon, local execution requires a matching single workspace and recognized profile. The default fallback accepts only the exact read-only representation. The optional `allow_existing_full_access` setting is false by default. Enabling it permits reproduction of an already unrestricted local session after the stored and logged policies agree. This carries all risks of unsandboxed execution. Leave it disabled for normal use.

Treat all local plans, logs and screenshots as private. Do not post them in issues. Report vulnerabilities privately through GitHub's Security tab if available, or request a private contact channel in a public issue without disclosing details. Include only synthetic reproductions. The maintained release line is 1.0.x.
