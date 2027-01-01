# Multiuser model catalogue, permissions and personal API credentials

Status: required v4 product/security specification. Not deployed.

## Authority model

- There is one platform owner role: `admin`. Only the administrator may search external model catalogues, start downloads, install, update, delete, or change the global model inventory.
- Normal accounts have no model-management capability. They cannot invoke Ollama pull/delete endpoints, even if they call the API directly or forge frontend requests.
- Models installed by the administrator are shared infrastructure resources. Availability to a user is a separate, explicit grant.
- A user can only invoke a model if the model is installed, globally enabled, and that user's grant is active. Deny by default.
- Removing a grant blocks new invocations immediately. A currently running request may be cancelled at the next safe cancellation boundary; the system must not promise instant termination of an upstream provider request unless supported.
- A model's presence in Ollama is never sufficient authorization.

## Per-user grants

Persist grants in the database, keyed by user and model/provider, with:
- subject user ID;
- resource type: exact local model, provider, or capability class;
- resource identifier;
- allowed/denied state;
- optional per-user request/concurrency limits and budget;
- created/updated timestamps and administrator actor.

Supported capability classes:
- `local_models`: installed local models;
- `paid_api_models`: paid external model/API use;
- `quota_limited_models`: providers/models with free or metered quotas;
- provider-specific grants, which further narrow the capability grant.

Effective authorization is the intersection of account status, capability grant, provider grant, exact model grant, configured global policy, and remaining budget/quota. A more specific deny overrides a broader allow. Paid and quota-limited capabilities default to denied for every normal account.

The Core/AI Router must check authorization immediately before every model/provider call. UI filtering is only presentation, never a security boundary. Internal service credentials must not bypass user-level grants when a request originates from a user session.

## Personal API keys

- Each user's provider credentials are private to that user and are never shared with other users.
- Credentials are encrypted at rest using authenticated encryption (for example AES-256-GCM or ChaCha20-Poly1305) with a key supplied through Coolify secrets, separate from the database. Store a key version for rotation.
- Never store plaintext API keys, include them in logs, return them in API responses, or send them to the browser after initial submission. Show only provider, label, masked suffix, status, and timestamps.
- Decryption happens only in the server-side provider adapter at call time. Do not expose credentials to model prompts, tools, agent environments, browser code, or unrelated workers.
- A user can create, test, rotate, and revoke only their own credentials, subject to the administrator's provider permission. The administrator can disable a provider permission or revoke access; administrator UI should not reveal a user's secret value.
- A user's own API key does not bypass the administrator's provider/model permissions. The user must have both an active credential and explicit authorization.
- Admin-managed shared provider credentials, if ever supported, are a distinct credential class with explicit per-user grants and budgets. They are not the default.
- If the encryption key is missing or invalid, credential operations fail closed; never fall back to plaintext storage.

## Administrator model-management controls

Only an active admin may:
- search catalogues and inspect candidate models;
- start/cancel downloads and install models;
- update, remove, or disable installed models;
- set global availability and per-user grants;
- view resource estimates and download job history.

Normal users may:
- see only models they are allowed to use (optionally show unavailable models as locked metadata, without enabling invocation);
- use authorized models;
- manage their own API keys only for providers enabled by the administrator.

All model pull, update and delete routes require an admin role in the backend. Model inventory endpoints may be available to authenticated users but must not expose internal provider secrets or administrative job controls.

## Usage accounting and quotas

Record user ID, provider/model, timestamp, request outcome, and provider-reported usage/cost where available. Do not invent token counts, balances, or reset dates. If a provider does not expose reliable usage, label it as unavailable and allow an administrator-set hard budget only where the adapter can enforce it safely. Enforce per-user concurrency and request rate limits to protect the shared VPS.

## Required tests

- Normal user cannot search protected management endpoints, pull, cancel another user's pull, update, or delete models.
- Admin can manage model inventory.
- User A cannot read, replace, test, or revoke User B's API credentials.
- No API response, log, error, or audit event contains plaintext API key material.
- User-supplied key without provider grant is rejected.
- Provider grant without a stored valid key is rejected for BYOK use.
- Paid and quota-limited providers are denied by default.
- Exact-model deny overrides broad provider/category allow.
- Revoking a grant blocks subsequent calls.
- Disabled accounts cannot invoke models even with an otherwise valid grant.
- Budget/concurrency enforcement is per user and does not rely on frontend state.

## Delivery sequence

1. Complete multiuser identity, account blocking and session revocation.
2. Add model grants and admin-only model lifecycle routes.
3. Add encrypted per-user provider credentials and key rotation.
4. Enforce grants in the AI Router before any external/local model call.
5. Add admin and user UI, audit events, quotas, and cross-account security tests.
6. Validate in isolated staging before any production migration.
