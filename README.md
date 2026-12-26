# ColdChain Sentinel

## Docker full-stack setup

Prerequisites: Docker Desktop with Compose v2, Git, and Ollama installed on the host for RAG/Agent features.

If `.env` does not exist, create it from the template:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

If `.env` already exists, preserve it. Compare it with `.env.example` and add only missing variables rather than replacing the file. Then set secure passwords and a long random `JWT_SECRET_KEY`. Do not commit `.env`. Compose uses the main `db` service for the runtime backend; `db-test` remains isolated on port 5433 and is not used by application services.

Start PostgreSQL and the API:

```powershell
docker compose up -d --build db backend
```

Apply migrations explicitly:

```powershell
docker compose exec backend alembic upgrade head
```

Start the frontend after migration:

```powershell
docker compose up -d --build frontend
```

URLs:

- Frontend: http://localhost:5173
- API: http://localhost:8000
- Swagger UI: http://localhost:8000/docs
- API health: http://localhost:8000/health
- Database health: http://localhost:8000/health/db

The frontend API URL is a browser-facing host URL (`VITE_API_BASE_URL`), not a Compose service name. The backend CORS origin defaults to `http://localhost:5173`.

## Ollama

Ollama stays on the Windows host. The backend connects to `http://host.docker.internal:11434`; Compose adds the host-gateway mapping for Linux compatibility. Install the configured models on the host before using RAG/Agent functionality:

```powershell
ollama pull nomic-embed-text
ollama pull qwen2.5:7b
```

## Pipeline

The existing root `Dockerfile` remains the Bronze-to-Silver pipeline image. It is profile-gated and does not start with the web stack. Compose mounts the local `./data` directory read-only at `/app/data`; the default dataset path `data/bronze/v1.0.0/seed_42/sample` is therefore available as `/app/data/bronze/v1.0.0/seed_42/sample` from the image working directory. Ensure this dataset exists locally before invocation. The data is not baked into the image.

To invoke it explicitly:

```powershell
docker compose --profile pipeline run --rm pipeline
```

The command uses the existing pipeline entry point. Review its configured input paths and environment before running against project data.

## Shutdown

Stop services while keeping both PostgreSQL named volumes:

```powershell
docker compose down
```

Do not use `docker compose down -v` unless intentionally deleting database volumes.
