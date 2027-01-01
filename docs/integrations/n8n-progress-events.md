# n8n progress events for ClourithAI

This guide connects an n8n workflow to the signed progress endpoint implemented
on the `v4-architecture` branch. It does not modify production workflows.

## Endpoint

`POST {CLOURITHAI_API_BASE}/api/v1/automation-progress/{run_id}`

Required headers:

- `Content-Type: application/json`
- `X-ClourithAI-Timestamp: <unix-seconds>`
- `X-ClourithAI-Signature: <lowercase-hex-HMAC-SHA256>`

The `run_id` is the UUID received in the original ClourithAI webhook payload.
The body has:

- `stage`: non-empty stage label, 1–80 characters.
- `percent`: optional integer from 0 to 99. Omit it when the workflow cannot
  make an honest estimate. Never send 100; only the terminal success callback
  can set 100.
- `sequence`: positive integer, strictly increasing for this run, starting at 1.

## Signature algorithm

For every progress event, generate a fresh Unix timestamp in seconds. Construct
the JSON body with keys in lexicographic order (`percent`, `sequence`, `stage`).
Use compact JSON separators, UTF-8 encoding, and no ASCII escaping. If a
percentage is unknown, either omit `percent` entirely or include JSON `null`;
the signed bytes must exactly match the transmitted body.

1. `canonical_json = compact_sorted_json(body)`
2. `digest = lowercase_hex(SHA256(UTF8(canonical_json)))`
3. `message = UTF8(timestamp + "." + run_id + "." + digest)`
4. `signature = lowercase_hex(HMAC_SHA256(secret, message))`

The secret is the same `AUTOMATION_WEBHOOK_SECRET` configured on the ClourithAI
backend. Store it in an n8n credential or secret store. Never hard-code it in
a Code node, workflow JSON, node parameters committed to Git, or execution
output. Use n8n's cryptographic operations to calculate SHA-256 and HMAC-SHA256;
do not disable n8n's Code-node security controls merely to expose the secret.

The backend accepts timestamps within five minutes. It verifies the signature
before locking the run row, then checks that the run is still `running`, that
the sequence is greater than the last accepted sequence, and that any supplied
percentage does not decrease.

## Example event sequence

For a three-stage workflow, send events such as:

| Sequence | Stage | Percent |
|---:|---|---:|
| 1 | Preparando datos | 10 |
| 2 | Generando informe | 55 |
| 3 | Validando resultado | 90 |

The numbers are examples only. Choose values that correspond to meaningful
checkpoints in the actual workflow. If a stage has no defensible percentage,
omit `percent`; the UI will still show the stage.

## Response handling

- `200`: event accepted and latest progress snapshot persisted. The response
  contains only the run ID, status and progress fields; it does not echo the
  automation input or private run metadata.
- `401`: invalid, expired, or forged signature. Do not retry with the same
  timestamp; rebuild and re-sign the exact body.
- `404`: unknown run ID.
- `409`: run is not active, sequence was replayed/out of order, or percentage
  moved backwards. Do not retry the same event unchanged.
- `422`: body validation failed.

Progress events are informational. They do not complete the run or send user
notifications. At the end, call the existing signed terminal callback with
`status=succeeded` or `status=failed`. Only a successful terminal callback
sets progress to 100 and completes the run.

## Safe rollout

1. Configure the secret in a disposable n8n staging instance and the matching
   ClourithAI staging backend.
2. Add progress events to a copied/test workflow, not an existing production
   workflow.
3. Verify a valid event updates the correct run and appears only to its owner.
4. Verify bad signatures, stale timestamps, replayed sequences, decreasing
   percentages, and events after terminal completion are rejected.
5. Verify the signed terminal callback still owns completion and notifications.
6. Only then consider adding progress events to production workflows.

Automatic retries, remote cancellation, and replay of ambiguous webhook
deliveries remain separate features and are not enabled by this protocol.
