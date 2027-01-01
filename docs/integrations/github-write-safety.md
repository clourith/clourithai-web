# GitHub write operations: confirmation, idempotency and reconciliation

ClourithAI's GitHub branch creation, file commit and pull-request endpoints require
an authenticated owner-scoped connection, a valid provider grant, CSRF validation,
an explicit `confirm=true`, and an `Idempotency-Key` header. The key must contain
16–128 safe characters and is scoped to the owner, connection and operation.

## Durable operation ledger

Before calling GitHub, the backend commits an operation reservation containing
the request SHA-256 fingerprint and `in_progress` status. The fingerprint covers
the operation, connection and canonical payload (excluding the confirmation flag).
A unique database constraint serializes concurrent use of the same key.

- Repeating the same key and payload after success returns the stored response
  without making another GitHub request or writing another audit event.
- Reusing a key with a different payload returns HTTP 409.
- A duplicate while the first operation is in progress returns HTTP 409.
- A transport failure after a write begins, or an ambiguous server failure,
  changes the operation to `unknown`; repeating that key returns HTTP 409 and
  never replays the external write.
- The owner can inspect status through
  `GET /api/v1/integrations/connections/{connection_id}/operations/{operation}/{idempotency_key}`.
  The response contains only operation status, non-secret result metadata and
  a bounded error detail.

The frontend generates a cryptographically random key per logical action and
keeps it in session storage until a successful response is received. If the
browser loses a successful response, repeating the same action in that tab
reuses the key and retrieves the stored response. A changed payload gets a
different key.

## Credential revocation and failure windows

The backend commits the reservation, then reacquires the PostgreSQL
credential→connection locks before calling GitHub. Credential revocation uses
the same lock order. Thus an active write is serialized against revocation.

The external GitHub write and local database commit cannot be atomic. If GitHub
accepts a write and the process crashes before storing the response, the ledger
remains `in_progress`. This state is deliberately non-replayable; inspect the
remote repository and reconcile it manually. The ledger does not claim
exactly-once execution across the remote service/database boundary.

## Audit and rollout

Completed operations write their audit event in the same local transaction as
the stored successful response. Audit metadata excludes access tokens and file
contents. Confirmations, ownership checks and provider grants remain mandatory.

The migration must be applied before enabling these routes in a deployed
environment. Validate the reservation uniqueness and concurrent duplicate
requests against PostgreSQL, as SQLite does not provide equivalent row-lock
semantics. No automatic retry is performed for unknown outcomes.

## Retention limitation

The operation ledger currently has no automatic TTL or cleanup worker. Records
remain for the lifetime of the owning user and connection (both have cascading
foreign keys). This preserves replay protection but means storage grows with
GitHub write activity. A retention job must preserve `unknown` and stale
`in_progress` rows until they have been reconciled; only terminal records may
be eligible for a separately reviewed retention policy.
