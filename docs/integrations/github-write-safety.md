# GitHub write operations: confirmation and retry safety

ClourithAI's GitHub branch creation, file commit and pull-request endpoints require
an authenticated owner-scoped connection, a valid provider grant, CSRF validation
and an explicit `confirm=true`. Each completed operation records a separate audit
event containing resource identifiers and non-secret result metadata.

## Ambiguous network outcomes

GitHub's REST write calls do not provide a ClourithAI idempotency ledger. A client
disconnect or timeout after a write request has started cannot prove whether GitHub
accepted the operation. The API therefore returns HTTP 409 with an operation-specific
"outcome is unknown" message for transport failures after the write begins.

**Do not automatically retry these responses.** First inspect the remote repository:
- Branch creation: check whether the requested branch now exists and inspect its
  target commit.
- File commit: inspect the target file and branch commit history.
- Pull request creation: inspect open and recently closed pull requests for the
  same head/base/title.

A definite GitHub conflict/rejection is distinct from an ambiguous transport failure.
A successful HTTP response followed by a local database/audit commit failure can
still leave the remote operation completed without a durable local audit event.
Operators must reconcile the remote state before repeating an action in that case.

## Current guarantees and remaining work

- Confirmation, ownership, provider grant, credential revocation locking and
  non-secret audit metadata are enforced in the backend.
- Transport failures after a write begins are surfaced as HTTP 409 and explicitly
  require reconciliation; no automatic retry is performed.
- This is **not exactly-once delivery**. There is currently no durable operation
  ledger or replayable response keyed by a client idempotency key.
- Before enabling unattended agent-driven GitHub writes, add a persistent
  idempotency/operation ledger with payload-hash conflict detection, a durable
  in-progress/unknown state, reconciliation support and tests against PostgreSQL.
  The external GitHub side effect and local audit record cannot be made atomic
  merely by wrapping them in a database transaction.

Do not infer that a 409 outcome-unknown response means the remote write failed.
