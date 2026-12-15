# API Authentication Setup

The API uses OAuth2 password login with signed JWT access tokens and opaque,
rotating refresh tokens. Configure `JWT_SECRET_KEY`,
`JWT_ACCESS_TOKEN_EXPIRE_MINUTES`, and `JWT_REFRESH_TOKEN_EXPIRE_DAYS` in the
environment or project `.env` file. The secret must contain at least 32
characters; generate a random value rather than reusing an example value. Access
token expiry defaults to 30 minutes and is limited to 1,440 minutes. Refresh
token expiry defaults to 7 days. The signing algorithm is fixed to HS256.

For PowerShell, generate a 32-byte random secret for the current shell:

```powershell
$env:JWT_SECRET_KEY = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
$env:JWT_ACCESS_TOKEN_EXPIRE_MINUTES = "30"
$env:JWT_REFRESH_TOKEN_EXPIRE_DAYS = "7"
```

Public `POST /auth/register` accepts `full_name`, `email`, and a 12–128 character
password. It always creates a `STANDARD_USER`; role fields are rejected. Use
`POST /auth/login` with form fields `username` (the email) and `password` to
receive an access and refresh token. Send the access token as
`Authorization: Bearer <token>` to `GET /auth/me`. Send the refresh token to
`POST /auth/refresh` to rotate it; reuse of a rotated token revokes its token
family. `POST /auth/logout` revokes the submitted refresh token. Inactive accounts
and invalid, expired, or revoked tokens are rejected.

## Explicit demo-account seeding

After configuring and verifying the intended database URL, apply migrations to
that database and run:

```powershell
python scripts/seed_demo_users.py
```

The script interactively collects separate names, email addresses, and passwords
for one `STANDARD_USER` and one `APPROVER`. Passwords are entered without echo,
validated, Argon2-hashed, and are never included in command arguments or output.
The script is not run automatically. It displays the host, port, and database
name, then requires the exact confirmation `CREATE DEMO USERS`. Review the target
carefully before continuing; the script writes to whichever configured database
it targets.

Automated authentication tests use the fail-closed isolated PostgreSQL test
fixture at `localhost:5433/coldchain_test`; they do not use the project database.

## Logger file upload

`POST /uploads` accepts `multipart/form-data` and requires an access token in
`Authorization: Bearer <token>`. Both `STANDARD_USER` and `APPROVER` accounts
may upload. Send `file` as a `.csv` or `.json` logger file (maximum 10 MiB). The
file may identify its shipment using a consistent `shipment_id` field on every
record. Otherwise include the `shipment_id` form field. CSV headers and JSON
objects use the existing generator readings fields: `shipment_id` (optional when
the form field is supplied), `logger_id`, `timestamp`, `temperature`, `unit`,
`product_id`, `lane`, and `carrier`.

Example PowerShell request:

```powershell
curl.exe -X POST http://localhost:8000/uploads `
  -H "Authorization: Bearer $env:ACCESS_TOKEN" `
  -F "file=@.\logger-readings.csv" `
  -F "shipment_id=SHP-00001"
```

Original uploaded bytes are stored under `data/bronze/uploads/` using a
server-generated, content-addressed path. After Silver commits, Gold is run for
only the affected shipment and recalculates from all persisted readings for that
shipment. The response reports `silver_status`, `gold_status`, and the persisted
`product_rule_status`, which may be `NOT_EVALUATED` even when both stages ran.
`PROCESSED` means both processing stages completed;
`DUPLICATE_UPLOAD` means identical content was already processed and no pipeline
was rerun; `PROCESSING_FAILED` reports Silver validation failures; `GOLD_FAILED`
means Silver remains committed but Gold could not be refreshed. A rejected file
may still have valid rows accepted by Silver; counts and persisted upload DQ
checks report that partial result.

To explicitly supersede a prior upload's failed DQ findings after correcting
them, include the optional `supersedes_upload_sha256` form field with that
upload's exact SHA-256. Only validation categories that PASS for the new upload
are marked resolved. The old DQ rows and failure status remain as history, with
a resolution link to the correcting upload; Gold coverage accepts that finding
only when it can verify the linked later PASS check. An unrelated upload does
not resolve old failures automatically.
