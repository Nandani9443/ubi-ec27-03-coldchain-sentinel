# Isolated PostgreSQL Integration Tests

Integration tests use the dedicated `db-test` PostgreSQL service, database `coldchain_test`, port `5433`, and volume `postgres_test_data`. The project's `db` service, `coldchain` database on port `5432`, and `postgres_data` volume are separate and remain untouched by this workflow.

Run these commands from the repository root in PowerShell:

```powershell
docker compose up -d db-test
$env:DATABASE_URL = "postgresql+psycopg://coldchain_test_user:coldchain_test_password@localhost:5433/coldchain_test"
python -m alembic upgrade head
python -m pytest -q
```

The test connection fixture fails closed unless the URL names `coldchain_test` at `localhost:5433`. It never falls back to the `.env` project database. Alembic uses the same explicit `DATABASE_URL`, so migrations in this workflow apply only to the test database. Test database rows are isolated by per-test transactions and rolled back after each test. No test fixture creates, drops, truncates, or resets a database.

To clear the shell override after testing:

```powershell
Remove-Item Env:DATABASE_URL
```

Do not substitute the project's port `5432` or database `coldchain` in the test URL.
