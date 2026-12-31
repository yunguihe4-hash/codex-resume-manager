# Contributing

Use synthetic sessions only. Install the [runtime dependencies](README.md), plus xvfb and xauth. Run `bash tests/run.sh` in a Linux checkout. No account or live systemd manager is needed. The suite uses systemd-analyze when available. Run `bash tests/run.sh --screenshots` to recapture the gallery under Xvfb. Review every image and its metadata before committing.

Keep timing and permission checks in the shared engine. Add regression tests for schema changes and malformed inputs. Update the README and in-app guide when changing flags. Submit a focused pull request and describe your test environment without personal paths.

## Releasing

Update the CLI version, changelog, package examples and compatibility notes. Audit the explicit file list, staged changes, authors, full history and generated archive. Verify a clean clone and installation, wait for CI on main, then tag that exact commit with an annotated vX.Y.Z tag. Build with `git archive` and a versioned directory prefix. Publish the reviewed tarball and SHA256SUMS alongside release notes. Re-download, check the hash and test in a fresh HOME. Never replace an existing tag or force-push.
