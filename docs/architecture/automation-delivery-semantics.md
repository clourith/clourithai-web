# Automation delivery and cancellation contract

This document defines the safety boundary for dispatching external n8n workflows.
It is an implementation contract, not a claim that remote cancellation or automatic
retries are already available.

## Current delivery behavior

- A run is durably queued before a worker claims it.
- A worker claims one queued run under a database row lock with `SKIP LOCKED`,
  changes its state to `dispatching`, and commits that claim before network I/O.
- The outbound webhook includes the stable run ID and the run's
  `Idempotency-Key`. The receiver must persist and enforce that key if it wants
  exactly-once *effects*; merely receiving the header does not provide that guarantee.
- A 2xx response means n8n accepted the webhook. It does not mean the workflow
  completed. Completion is recorded by the authenticated callback.
- The acceptance response is consumed as a stream and its body is intentionally discarded; only the HTTP status is needed. This prevents a webhook receiver from forcing the worker to buffer an unbounded response body.
- A timeout, HTTP transport error, HTTP 5xx, or unexpected worker exception during
  dispatch is treated as an uncertain delivery, not proof of rejection. Explicit
  non-5xx rejection responses and pre-dispatch validation/configuration failures
  remain terminal failures. The run remains
  `running`, records `n8n_delivery_uncertain`, and remains eligible for its
  authenticated completion callback. If no callback arrives before the configured
  deadline, it expires to `callback_timeout`.
- A worker crash while the durable claim is still `dispatching` is also
  conservatively recovered as `running` with `n8n_delivery_uncertain`, preserving
  the possibility of a late signed callback. Its callback deadline starts at
  recovery if dispatch had not recorded a start time. Neither case is blindly
  dispatched again; a missing completion callback is not retried automatically.

## Cancellation boundary

- `pending_confirmation` and `queued` runs can be cancelled locally.
- Cancellation and worker claiming lock the same run row. If cancellation wins,
  the worker's queued-row query can no longer claim it. If the worker wins and
  commits `dispatching`, cancellation returns conflict.
- `dispatching` and `running` are not proof that the external workflow has stopped.
  A local status change must never be presented as remote cancellation.
- Remote cancellation requires an explicitly configured n8n cancellation endpoint
  or workflow-specific cancellation protocol, authenticated independently and
  bound to the exact run ID. It must return an acknowledged terminal/stop state;
  otherwise the UI must report that cancellation could not be confirmed.

## Requirements before enabling automatic retries

1. The receiver must atomically persist an idempotency record keyed by
   `(workflow_key, Idempotency-Key)` before performing any side effect.
2. Duplicate deliveries must return the original accepted/result reference and
   must not execute the side effect a second time.
3. The record must bind a canonical payload hash. Reuse of the same key with a
   different payload must be rejected, not silently replayed.
4. The record must survive receiver restarts and be retained longer than the
   maximum retry and callback window.
5. The callback must remain authenticated, run-ID-bound, and idempotent.
6. Retry policy must be bounded (attempt limit, exponential backoff with jitter,
   maximum elapsed time) and apply only to explicitly retryable receiver responses.
   Ambiguous network outcomes may be retried only after requirements 1–5 are proven.
7. Every attempt must be separately auditable while preserving one logical run ID
   and one idempotency key. Operators must be able to inspect attempts and stop
   future retries.

## Rollout gates

- Do not enable automatic retries for generic n8n webhooks until a receiver-side
  idempotency ledger and duplicate-delivery integration test exist.
- Do not enable remote cancellation until the n8n cancellation protocol has an
  authenticated integration test proving the targeted execution stopped.
- Validate both behaviors against a disposable staging n8n instance before
  connecting them to production workflows.

## Authenticated workflow progress events

The progress channel is separate from the terminal completion callback. It is intended
for n8n workflows that explicitly report meaningful stages; the backend never infers
progress from elapsed time or webhook acceptance.

- n8n sends `POST /api/v1/automation-progress/{run_id}` with JSON fields
  `stage` (1–80 characters), optional integer `percent` (0–99; 100 is reserved for successful completion), and a
  strictly increasing integer `sequence` (starting at 1).
- The request includes `X-ClourithAI-Timestamp` and
  `X-ClourithAI-Signature`. The signature is HMAC-SHA256 with the shared
  automation webhook secret over UTF-8 bytes of
  `{timestamp}.{run_id}.{sha256(canonical_json)}`. Canonical JSON uses sorted
  keys, compact separators, and UTF-8 without ASCII escaping. The timestamp window is
  five minutes.
- The backend verifies the HMAC before taking a row lock. It accepts events only while
  the run is `running`. Sequence numbers must increase, and a supplied
  percentage cannot move backwards. Replayed/out-of-order events return HTTP 409.
- The run row stores only the latest stage, percentage and sequence. This avoids an
  unbounded event log; the UI reads the persisted snapshot through the existing
  owner-scoped run listing endpoint.
- Stage strings are length/pattern validated and rendered as text, never HTML.
  Progress events do not create user notifications. The signed terminal callback
  remains authoritative; successful completion sets the displayed percentage to 100.
- If a workflow does not emit progress events, the UI continues to show status and
  elapsed time only. `percent` is optional, so stage-only workflows do not
  pretend to know a percentage.

The backend endpoint and persistence are implemented on the development branch.
A real n8n workflow emitting signed events and an end-to-end staging test remain
rollout gates; existing production workflows are not modified by this code change.
