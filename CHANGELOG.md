# Changelog

## 2.0.1 · 2026-12-31

- Keep repeated future quota resets and use bounded backoff for denials near a reset. Share the resulting deadline across batches. Honor new windows and stop on unknown weekly resets.
- Exclude setup events, prompt echoes and quota metadata from work evidence. Preserve a single effective resume after quota-only denials.
- Show reset history, denial count, last call, wait reason and countdown in the Simplified Chinese desktop interface. Existing saved deadlines remain unchanged on upgrade.
- Publish English project documentation and add isolated scheduler and native shared-server retry tests.

## 2.0.0 · 2026-12-30

- Verify the official 0.180.0 shared writer and resume through the original server. Queue independent writers until release.
- Add per-session controls, global and per-batch concurrency, preflight, crash recovery and adaptive waiting. Pure quota denials preserve a single effective run.
- Breaking change: model overrides are removed. Recreate pending plans that requested another model. The original authorization is inherited, including previously unrestricted sessions. Set `allow_existing_full_access` to false to block unrestricted local fallback.
- Keep existing public state paths, timer names and history. Close the old GUI and let active workers finish before upgrading.

## 1.0.0 · 2026-12-29

First public release. Includes the GTK session browser, command-line scheduling, per-session reset detection, single and looping modes, workspace locks, persistent user timers, local logs, desktop installation and isolated regression tests. See [compatibility](README.md).
