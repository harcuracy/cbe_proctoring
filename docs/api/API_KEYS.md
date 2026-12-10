# API key management with scoped permissions

Create a separate server integration key for each connected application or team.
Choose the operations it needs, optionally set an expiry, rotate it when needed,
and revoke it independently. JWT is not required for this service-to-service flow.

These are **server secrets**. A frontend developer uses a key in their website's
backend or serverless functions, never in browser JavaScript, public build
variables, localStorage or URLs. Their server still verifies website logins,
learner ownership and staff roles. The key identifies an integration within an
organization; it does not identify the logged-in student. Candidate exam and
paired-phone tokens retain their existing access and are separate credentials.

Send `X-API-Key: <YOUR_INTEGRATION_KEY>` on **every API-key-authenticated
request**. Configure it once as a default header in your server-side API client
so individual calls attach it automatically. There is no separate API-key login
exchange. Candidate-only requests use `X-Session-Token`, phone-only requests use
`X-Camera-Token`, and public routes need no credential. Do not attach all three
credentials together or attach your API key to unrelated outbound services.

## Create and hand over a key

Open the [API keys page](https://dewv42evtpuvi.cloudfront.net/#keys) in the supplied
operator dashboard and sign in with your bootstrap credential, or a managed key
with `keys:manage`. Select **Create key**, give it a name, choose permissions and
an expiry, then copy the secret once. The table also offers **Rotate** and
**Revoke**. A page URL or documentation access alone grants no API access.

The suggested access profiles exclude `keys:manage` and unrestricted `*` access.
Custom permissions can include key management if the caller is allowed to grant
it. Keys cannot exceed the creator's permissions or expiry. A rotation of the
credential currently used in this dashboard asks you to sign in again after
you close the replacement-secret dialog. Copy it before closing.

This is the existing manual operator console, not a new user account system.
Its entered credential is held in memory and cleared on sign-out. Integration
developers should continue keeping their keys on their platform server.

The operator authenticates with the existing `X-API-Key` environment/bootstrap
credential, or a managed key with `keys:manage` and sufficient permissions.
Use `GET /api-keys/permissions` to read the permission catalog and `caller`
metadata (`key_id`, `permissions`, `expires_at`). Operator bootstrap keys have a
null `key_id` and `*` permissions. No secret is returned by this endpoint. Then send:

`POST /api-keys`

```json
{
  "name": "Learning platform reporting",
  "permissions": ["results:read"],
  "expires_at": "2027-03-01T00:00:00Z"
}
```

The example date must be in the future when you use it. Expiry is optional and
must include a timezone when supplied. A delegated creator's own expiry always
caps its new keys, including when the requested expiry is omitted.

The 201 response has this shape (all values below are fictional):

```json
{
  "key": {
    "key_id": "00000000000000000000000000000000",
    "name": "Learning platform reporting",
    "permissions": ["results:read"],
    "version": 1,
    "status": "active",
    "created_at": "2026-12-10T12:00:00Z",
    "expires_at": "2027-03-01T00:00:00Z",
    "revoked_at": null,
    "rotated_from_id": null,
    "rotated_to_id": null
  },
  "api_key": "EXAMPLE_ONLY_NOT_A_VALID_API_KEY"
}
```

The raw secret is returned **once**. Transfer it privately to the integration
server operator and store it in that server's secret manager. The service stores
only its digest, not a retrievable secret. If the response/secret is lost, use
another authorized manager/operator credential to revoke that key and create a
replacement. Do not blindly repeat creation after an uncertain network outcome:
creation has no idempotency key and another request creates another credential.

## Choose permissions

Each protected HTTP operation exposes `x-required-permission` in OpenAPI. Any
managed key with that exact permission or `*` may make the API-key request.
Permissions are explicit; `:write` does not implicitly include `:read`.

| Example integration | Suggested grant for that responsibility |
|---|---|
| Results page server | `results:read` |
| Academic grader | `exams:read`, `attempts:read`, `grades:write`, optionally `results:read` |
| Exam generator/delivery server | `exams:generate`, `exams:read`, `attempts:issue`, `attempts:read`; add curriculum/progress permissions only if that service manages them |
| Course catalog sync | `curriculum:read`, `curriculum:write` |
| Lesson ingestion/progress sync | `knowledge:read`, `knowledge:write` |
| Exam rules administration | `policy:read`, `policy:write` |
| Monitoring/review UI server | `sessions:read`, `evidence:read`, `reviews:write`; add identity/session-write rights only for those features |

Other distinct permissions are `sessions:write`, `sessions:delete`,
`identity:write`, `operations:read` and `keys:manage`. The authoritative catalog
lists their descriptions and route assignments. Monitoring WebSockets require
`sessions:read`. Operational `/metrics` requires `operations:read`.

Some scopes deliberately grant sensitive capabilities: `exams:read` includes
answer keys and reference solutions; `evidence:read` includes private camera
images; `attempts:issue` and `sessions:write` can mint candidate credentials.
Issuing a token grants that candidate's existing exam-session capabilities,
independently of later changes to the integration key. Keys are scoped to an
organization and operation group, not to an individual learner or exam.

`*` grants all current and future mapped permissions, including key management;
use it alone if unrestricted managed access is intentionally required. New
unmapped operations reject managed keys, including `*`, until explicitly mapped.
No per-key custom quota or IP allowlist is implemented; existing deployment/IP,
organization and endpoint-specific rate limits still apply. New key-management
operations also use the common request limiter. These controls are separate
from your website's user-level authorization.

## List, rotate and revoke

`GET /api-keys?limit=20&offset=0` lists the authenticated organization's metadata
with `items`, `has_more` and `offset`, including expired/revoked keys. It never
returns raw secrets or hashes. Select the intended key and its current `version`.

To rotate, send `POST /api-keys/{key_id}/rotate`:

```json
{
  "expected_version": 1,
  "overlap_seconds": 300
}
```

The response contains replacement `key` metadata, its one-time `api_key`, and
`previous_key` metadata. Deploy the replacement to the integration server. The
old key remains valid only until the earlier of its existing expiry and the
overlap deadline. Overlap can be 0–86400 seconds; default 300. Zero disables the
old key immediately for subsequent authentications. Replacement permissions are
unchanged, and replacement expiry cannot exceed the original/caller lifetime.
The previous key cannot be rotated again; rotate the replacement next time.

To disable a selected key permanently, send `POST /api-keys/{key_id}/revoke`:

```json
{
  "expected_version": 1
}
```

Use its actual current version. Rotation/revocation update the version; stale or
concurrent writes return 409. There is no un-revoke operation. Revoking the old
key does not revoke its replacement. If both need to be disabled, revoke both
IDs. Keys have `active`, `retiring`, `expired` or `revoked` status.

The database is checked on every managed-key authentication without an auth
cache, so committed expiry/revocation applies to subsequent requests across
replicas. Requests/jobs already admitted can still finish. WebSockets revalidate
at least every receive/15-second idle check; event delivery also checks the key
before sending. A frame already in flight cannot be recalled.

## Delegation and existing credentials

All five key-management routes require `keys:manage`. A delegated key manager
cannot create, rotate or revoke a key with permissions beyond its own, nor mint
a replacement lasting longer than itself. Merely having `keys:manage` does not
let it create `*` keys. Listing can show all key metadata in its organization,
but management of stronger keys is rejected. Lifecycle actions are audited by
key ID without logging secret values.

Revocation is per key, not a delegation-tree operation: previously created child
keys remain independent. It also does not revoke candidate session/phone tokens,
cancel queued jobs or erase exam records. Revoke/close those separately through
their existing workflows when needed.

Existing `PROCTOR_API_KEY` / `PROCTOR_ADMIN_KEYS` operator credentials remain
unrestricted and are not listed or remotely revoked by these endpoints. They
bootstrap key management and remain required runtime configuration. Rotate or
remove them through the operator's deployment/secret configuration. Revoking a
managed key therefore does not shut down every integration. No managed keys are
automatically created during deployment.

Invalid/expired/revoked managed credentials return 401, valid credentials lacking
permission return 403, and other-organization key targets are hidden with 404.
Secrets are never included in audit records or listing responses; creation and
rotation responses have `Cache-Control: no-store`. Do not save/share those raw
responses in the frontend handoff ZIP or public Postman examples.
