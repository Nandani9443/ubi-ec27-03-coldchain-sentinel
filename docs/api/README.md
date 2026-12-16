# ColdChain Sentinel API

This document describes the API currently implemented by the FastAPI backend.
Interactive API documentation is available at `/docs` when the server is
running. The OpenAPI document is at `/openapi.json` and ReDoc is at `/redoc`.

## Project setup

The API requires Python 3.11 or later and PostgreSQL. From the repository root,
create and activate a virtual environment, install the project, and make a
private environment file from the template:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

Edit `.env` locally. Set the PostgreSQL values and `DATABASE_URL` for the
database you intend to use. Set `JWT_SECRET_KEY` to a randomly generated secret
of at least 32 characters. The access-token lifetime defaults to 30 minutes
(maximum 1,440); refresh-token lifetime defaults to 7 days. Do not use the
placeholder database password from `.env.example` outside local development.

Start the Compose PostgreSQL service and apply the migrations to the database
named by `DATABASE_URL`:

```powershell
docker compose up -d db
python -m alembic upgrade head
```

Check the configured database URL before running migrations. The separate test
database is exposed on port 5433 and is intended for tests; it is not the API's
default database.

Start FastAPI from the repository root:

```powershell
python -m uvicorn coldchain_sentinel.api.main:app --reload --host 127.0.0.1 --port 8000
```

The local API base URL is `http://127.0.0.1:8000`.

## Authentication and roles

Authentication uses the OAuth2 password flow and bearer access tokens. Public
registration always creates a `STANDARD_USER`; it cannot assign `APPROVER`.
Approver accounts must be provisioned by an administrator or the secure demo
user seed script documented in [authentication.md](authentication.md).

Passwords are Argon2-hashed. Access tokens are signed JWTs, valid for 30 minutes
by default. Refresh tokens are opaque random tokens; only their hashes are
stored in PostgreSQL. A successful refresh rotates the token and invalidates
the previous one. Reusing a rotated token revokes its token family. Logout
revokes the presented refresh token. Inactive users and invalid, expired, or
revoked tokens are rejected.

The two roles are:

- **STANDARD_USER** — may use authenticated read/workflow endpoints and upload
  logger files.
- **APPROVER** — has the same access and is additionally authorized to approve
  or reject disposition drafts.

To authorize in Swagger UI, open `/docs`, select **Authorize**, then enter the
account email as `username` and the password. Swagger obtains and uses the
access token. Refresh tokens are not used as bearer credentials; call the
refresh endpoint directly when rotating them.

### Authentication endpoints

| Method and path | Authentication | Request | Success | Common errors |
|---|---|---|---|---|
| `POST /auth/register` | Public | JSON: `full_name`, valid `email`, `password` (12–128 characters). Extra fields such as `role` are rejected. | `201`; public user fields, never the password hash | `409` email already exists; `422` invalid fields |
| `POST /auth/login` | Public | `application/x-www-form-urlencoded`: `username` (email), `password` | `200`; `access_token`, `refresh_token`, `token_type`, `expires_in`, `refresh_token_expires_in` | `401` invalid credentials; `422` malformed form |
| `GET /auth/me` | Active authenticated user | Bearer access token | `200`; current user's public fields and role | `401` missing, invalid, expired token or inactive account |
| `POST /auth/refresh` | Public route; valid refresh token required in body | JSON: `{"refresh_token":"<refresh-token>"}` | `200`; new access and refresh tokens | `401` invalid, expired, revoked, reused token or inactive account; `422` invalid body |
| `POST /auth/logout` | Public route; valid refresh token required in body | JSON: `{"refresh_token":"<refresh-token>"}` | `204`; no response body | `401` unknown refresh token; `422` invalid body |

Registration example:

```json
{
  "full_name": "Alex Example",
  "email": "alex@example.test",
  "password": "a-long-local-test-password"
}
```

Login uses a form rather than JSON. The returned refresh token is sent as JSON
to `/auth/refresh` or `/auth/logout`; use only the access token in
`Authorization: Bearer <access-token>`.

Example login response:

```json
{
  "access_token": "<signed-access-token>",
  "refresh_token": "<opaque-refresh-token>",
  "token_type": "bearer",
  "expires_in": 1800,
  "refresh_token_expires_in": 604800
}
```

## Health endpoints

Both health endpoints are unauthenticated.

| Method and path | Request | Success | Common errors |
|---|---|---|---|
| `GET /health` | None | `200`: `{"status":"ok"}` | — |
| `GET /health/db` | None | `200`: `{"status":"ok","database":"connected"}` | `503` database unavailable |

## Shipment endpoints

These read-only shipment endpoints currently do not require authentication.

| Method and path | Parameters | Success | Common errors |
|---|---|---|---|
| `GET /shipments` | Query: `skip` default `0`, minimum `0`; `limit` default `20`, range `1–100` | `200`; array of shipment fields | `422` invalid pagination |
| `GET /shipments/{shipment_id}` | Path: `shipment_id` | `200`; shipment details plus product information | `404` shipment not found |
| `GET /shipments/{shipment_id}/excursions` | Path: `shipment_id` | `200`; persisted Gold episode array; empty array when there are no episodes | `404` shipment not found |
| `GET /shipments/{shipment_id}/summary` | Path: `shipment_id` | `200`; persisted Gold summary | `404` shipment or Gold summary not found |

Shipment list/detail responses include shipment ID, product ID, logger, lane,
carrier, origin, destination, dispatch time and delivery time. Detail responses
also include product name and its stored temperature range. Excursion records
include episode timestamps, duration, temperature extrema, type and episode
status. Summary responses include reading and excursion counts, total time out
of range, peak temperature, MKT, product-rule status and processing time. These
endpoints read persisted Gold results; they do not recalculate them.

Example:

```text
GET /shipments/SHP-00001
GET /shipments/SHP-00001/summary
```

## Logger file upload

`POST /uploads` accepts `multipart/form-data`. Any authenticated user may
upload; no `APPROVER` role is required.

| Field | Required | Description |
|---|---|---|
| `file` | Yes | `.csv` or `.json` logger file, maximum 10 MiB. JSON must be an array of reading objects. |
| `shipment_id` | Conditional | Required when the file records do not identify a shipment. Any non-empty shipment IDs present in records must agree with each other and with this form value. |
| `supersedes_upload_sha256` | No | Exact lowercase SHA-256 digest of a prior upload whose failed quality findings this corrected upload explicitly resolves. |

Reading records use `shipment_id` (optional when supplied as a form field),
`logger_id`, `timestamp`, `temperature`, `unit`, `product_id`, `lane`, and
`carrier`.

Example PowerShell request:

```powershell
curl.exe -X POST http://127.0.0.1:8000/uploads `
  -H "Authorization: Bearer $env:ACCESS_TOKEN" `
  -F "file=@.\logger-readings.csv" `
  -F "shipment_id=SHP-00001"
```

Original bytes are stored unchanged in Bronze under a server-generated,
content-addressed path. Silver validation and insertion commit before Gold runs
for that shipment using all persisted readings. Exact repeated file content
returns `200` with `DUPLICATE_UPLOAD`; no processing is rerun. A different file
can add new readings while existing timestamps are deduplicated.

| Outcome | HTTP status | Meaning |
|---|---:|---|
| `PROCESSED` | `201` | Silver and Gold completed. |
| `PROCESSED_WITH_WARNINGS` | `201` | Processing completed with Silver warnings. |
| `DUPLICATE_UPLOAD` | `200` | Identical bytes were already stored and processed. |
| `PROCESSING_FAILED` | `422` | Silver found invalid/conflicting records; valid rows may still have been accepted and Gold was run. |
| `GOLD_FAILED` | `503` | Silver remains committed, but Gold failed; previous Gold results are retained. |
| `PROCESSING_FAILED` | `500` | Unexpected upload processing failure. |

Unsupported file extensions return `415`; oversized uploads return `413`.

Example successful response (some fields abbreviated):

```json
{
  "status": "PROCESSED",
  "shipment_id": "SHP-00001",
  "original_filename": "logger-readings.csv",
  "file_format": "csv",
  "sha256": "<sha256-of-original-bytes>",
  "message": "Logger file stored and Silver/Gold processing completed.",
  "silver_status": "PROCESSED",
  "gold_status": "PROCESSED",
  "product_rule_status": "PASS",
  "readings_inserted": 1,
  "exact_duplicate_readings": 0,
  "conflicting_readings": 0,
  "invalid_records": 0,
  "resolved_quality_findings": 0
}
```

When correcting prior upload DQ findings, submit the prior upload checksum in
`supersedes_upload_sha256`. Only categories that pass in the new upload are
resolved. Historical DQ rows remain in the database; unrelated uploads do not
clear earlier findings.

## Disposition recommendations and QA decisions

These endpoints use persisted Gold results; recommendation generation does not
rerun Gold, call an LLM, or use RAG. A `PASS` summary maps to a `RELEASE` draft;
`FAIL` and `NOT_EVALUATED` map to `QUARANTINE`. **This mapping is a provisional
project assumption, not validated pharmaceutical SOP guidance.** A draft is
always `PENDING`; Gold `PASS` never finalizes or releases a shipment. Only an
authorized human approver can make the final decision.

| Method and path | Authentication | Request | Success | Common errors |
|---|---|---|---|---|
| `POST /dispositions/{shipment_id}/recommend` | Any active authenticated user | Path: `shipment_id`; no body | `201` new pending draft; `200` existing pending draft (not overwritten) | `401` unauthenticated; `404` shipment not found; `409` Gold summary not available; `500` processing error |
| `POST /dispositions/{disposition_id}/approve` | `APPROVER` only | Path: `disposition_id`; JSON described below | `200`; updated disposition and approval record | `401` unauthenticated; `403` insufficient role; `404` unknown disposition; `409` already finalized or conflicting state; `422` invalid decision/action; `500` processing error |

Approve and choose a final action:

```json
{
  "decision": "APPROVE",
  "final_action": "RELEASE",
  "comments": "Reviewed the persisted evidence."
}
```

The approver may choose `RELEASE`, `QUARANTINE`, or `REJECT` as the final
action. Rejecting the recommendation is different from choosing a final
`REJECT` action:

```json
{
  "decision": "REJECT",
  "comments": "Recommendation rejected; no final action selected."
}
```

For `decision: "REJECT"`, omit `final_action`. For `decision: "APPROVE"`,
`final_action` is required. Successful responses include a `disposition`
object and an `approval` object with approver ID, decision, optional final
action, comments and decision timestamp. Approval, final status change and
audit event are recorded transactionally.

Example recommendation response (IDs and metric values are illustrative):

```json
{
  "disposition_id": 101,
  "shipment_id": "SHP-00001",
  "recommended_action": "RELEASE",
  "reasoning": "Provisional project recommendation based on persisted Gold status PASS. QA approval is required.",
  "status": "PENDING",
  "created_at": "2026-12-16T10:30:00Z"
}
```

Example approval response:

```json
{
  "disposition": {
    "disposition_id": 101,
    "shipment_id": "SHP-00001",
    "recommended_action": "RELEASE",
    "reasoning": "Persisted Gold status PASS; human review required.",
    "status": "APPROVED",
    "created_at": "2026-12-16T10:30:00Z"
  },
  "approval": {
    "approval_id": 45,
    "disposition_id": 101,
    "approver_id": 8,
    "decision": "APPROVE",
    "final_action": "RELEASE",
    "comments": "Reviewed the persisted evidence.",
    "decided_at": "2026-12-16T11:00:00Z"
  }
}
```

## Workflow

1. An authenticated user uploads a logger file; the original bytes are retained
   as Bronze data.
2. Silver validates records, normalizes temperatures and persists valid readings
   with provenance and data-quality results. Repeated reading timestamps are
   handled by the existing deduplication rules.
3. After Silver commits, Gold recalculates the affected shipment from all its
   persisted readings and replaces its persisted excursions and summary.
4. An authenticated user may request a deterministic draft based on the
   persisted Gold `product_rule_status` and available summary metrics.
5. An `APPROVER` reviews the draft and selects a final action or rejects the
   recommendation. Approval/finalization and audit recording are transactional.

Gold product-rule status (`PASS`, `FAIL`, `NOT_EVALUATED`) is distinct from
disposition status (`PENDING`, `APPROVED`, `REJECTED`). The AI/RAG workflow is
not part of these implemented endpoints.

## Errors and security

Most FastAPI errors use `{"detail":"..."}`. Request validation errors use a
`detail` array describing invalid fields. Upload processing outcomes use the
upload response structure shown above. Responses include an `X-Request-ID`
header for correlating server logs.

- **401 Unauthorized:** credentials or bearer/refresh token are missing, invalid,
  expired or revoked, or the account is inactive.
- **403 Forbidden:** an authenticated user lacks the required role, such as a
  `STANDARD_USER` calling the approval endpoint.
- **404 Not Found:** a requested shipment, disposition or persisted summary
  does not exist.
- **409 Conflict:** duplicate registration, unavailable Gold summary for a
  recommendation, or an already-finalized disposition. Exact duplicate file
  uploads are instead an idempotent `200` response.
- **422 Unprocessable Entity:** invalid request fields or upload records; a
  partially accepted upload may still have persisted valid readings.
- **413 Payload Too Large / 415 Unsupported Media Type:** upload exceeds 10 MiB
  or the filename extension is not CSV/JSON.
- **503 Service Unavailable:** database health check failure or Gold processing
  failure after Silver has committed.
- **500 Internal Server Error:** unexpected processing failure. Responses avoid
  internal exception details and include a request ID for support correlation.

Keep `.env` local and out of version control. Never commit database/JWT secrets,
passwords, access tokens, refresh tokens, or password hashes. Registration and
login responses never return password hashes. See
[authentication.md](authentication.md) for demo-user setup details.
