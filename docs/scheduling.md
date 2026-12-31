# Timing and retry rules

## First check

The reader matches a main thread against its local rollout. A terminal event must match a started turn. Only recognized usage-limit errors qualify. Assistant text and generic rate-limit errors cannot trigger a resume.

A fixed wait starts at confirmation. A manual time sets a local date and minute. Both set the first check, even when a known future reset requires a later call. Automatic mode adds the chosen buffer to a future reset. Without a usable future reset, its first fallback runs from registration.

Structured error timestamps with UTC offsets and exhausted account windows take precedence over estimates from the error message. Supported English phrases include “try again at 12:15 AM”. A time-only value up to two hours in the past can describe a recently missed reset, including across midnight. This prevents a repeated time one minute late from rolling into tomorrow. Local wall times use the system zone. Nonexistent DST times are rejected and repeated times use the later instant. The reader rejects invalid dates and timestamps more than 366 days ahead.

## A new quota denial

1. Read the new terminal event and applicable quota windows. Keep the prior reset separately. A valid future deadline plus the configured delay wins, even when the same time was reported twice. A new window starts a fresh retry sequence.
2. Respect weekly and longer limits. A weekly denial without a credible deadline stops the target. A seven-day protective hold applies to that local quota scope if the weekly deadline is unknown.
3. If the denial occurs within 15 minutes after a known reset and no new window is available, schedule short retries. Wait 60, 120, 300 and 600 seconds, then 900 seconds up to four times. The sequence continues beyond the initial 15-minute detection window. Read the latest evidence after each denial. If eight scheduled retries have been used and no new deadline is available, stop for account review and hold the shared scope for 15 minutes.
4. Outside that sequence, a missing reset uses the configured fallback from the new denial without adding a buffer. The default is five hours. Expired fallback deadlines, suspiciously fast retries and requests for decisions can stop automation.

A new denial at 02:00:05 reporting 02:00 with no later window schedules the next check for 02:01:05. A new 05:30 deadline with a five-minute delay instead schedules 05:35. Fractional timestamps round up to a whole second. A later shared deadline, resource contention or a sleeping machine can postpone a request.

## Execution and accounting

Each worker rechecks the turn, directory, permissions and model, acquires locks and writes an exclusive attempt record. A quota denial shares the calculated deadline with other batches using the same limit ID. A longer existing restriction still applies. A new check reads the current barrier before a request.

A rejected request with no model output or tool activity consumes no effective resume. The marker, prompt echo, initialization, process start and quota metadata alone do not prove work. A partial run consumes the single opportunity. Only loop mode can continue after partial work. Normal completion ends both modes. A completed turn cannot certify that the project succeeded.

Persistent timers use UTC and relative waits have a boot-time guard. Timers cannot wake a powered-off machine. A missed check can run late when the user manager starts again. Existing saved schedules are preserved on upgrade.
