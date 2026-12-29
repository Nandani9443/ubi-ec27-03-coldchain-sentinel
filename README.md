# ColdChain Sentinel

> UsefulBI Pre-Onboarding Engineering Challenge 2027 · Assignment ID: `UBI-EC27-03` · Candidate: `[Nandani Agrawal]`

## 1. Overview

ColdChain Sentinel is a full-stack cold-chain monitoring and decision-support application designed to monitor pharmaceutical shipments and evaluate temperature stability throughout transportation. It processes shipment temperature data through a Bronze–Silver–Gold pipeline, detects temperature excursions, evaluates product-specific exposure limits, and provides AI-assisted recommendations with supporting SOP evidence. QA Approvers review and approve or reject pending disposition drafts, with every lifecycle decision recorded for auditability.

## 2. Architecture

![ColdChain Sentinel Architecture](docs/architecture.png)

| Tier | Technology | Folder |
|---|---|---|
| Presentation | React, Vite, JavaScript/TypeScript | `frontend/` |
| Application | Python, FastAPI, Pydantic, SQLAlchemy | `src/coldchain_sentinel/api/` |
| Database | PostgreSQL, pgvector | `src/coldchain_sentinel/database/`, `migrations/` |
| Data Pipeline | Python, Bronze–Silver–Gold processing | `src/coldchain_sentinel/pipeline/` |
| Data & AI | Ollama, Qwen 2.5:7B, Nomic Embed Text, RAG, native tool calling | `src/coldchain_sentinel/rag/`, `src/coldchain_sentinel/agent/` |
| Configuration | Product stability rules and application configuration | `config/` |
| DevOps | Docker, Docker Compose, GitHub Actions | Root Dockerfiles, `compose.yaml`, `.github/workflows/` |
| Documentation | SOPs, product stability documents, runbook and evidence | `docs/` |
| Testing | Unit, integration and API tests | `tests/` |

### Main Architecture Components

- **Frontend:** Provides login, shipment monitoring, dashboard, RAG assistant and disposition review interfaces.
- **FastAPI Backend:** Handles authentication, API requests, business logic, Agent orchestration and disposition operations.
- **PostgreSQL:** Stores application data, shipment information, evaluation results, audit events and vector embeddings.
- **Data Pipeline:** Processes raw shipment readings through Bronze, Silver and Gold layers.
- **RAG:** Retrieves relevant SOP and product stability information and generates evidence-grounded answers.
- **Agent:** Uses tools to collect shipment metrics, product limits and SOP evidence before creating a pending disposition draft.
- **QA Workflow:** Allows authorized Approvers to approve or reject pending drafts.

## 3. Features

- [x] FR-M01 – Generate synthetic pharmaceutical shipment data with configurable seed and temperature readings.
- [x] FR-M02 – Ingest shipment data and normalize temperature measurements, including Celsius/Fahrenheit conversion.
- [x] FR-M03 – Detect temperature excursions and evaluate product-specific exposure, stability and MKT.
- [x] FR-M04 – Provide shipment monitoring and dashboard functionality.
- [x] FR-M05 – Provide RAG-based assistance using SOP and product stability documents with supporting citations.
- [x] FR-M06 – Generate Agent-assisted RELEASE or QUARANTINE recommendations based on authoritative Gold evaluation and supporting evidence.
- [x] FR-M07 – Support human QA approval/rejection, role-based authorization and disposition audit logging.

### Additional Capabilities

- JWT-based authentication and Argon2 password hashing.
- STANDARD_USER and APPROVER role separation.
- Bronze–Silver–Gold data processing.
- Product-specific temperature stability rules.
- PostgreSQL vector search using pgvector.
- Native Ollama tool calling.
- Agent execution tracing and evidence collection.
- Pending disposition drafts and human approval.
- Audit logging of disposition lifecycle events.
- Docker Compose deployment.

**Important business rule:** Gold evaluation is the authoritative source of truth. PASS maps to RELEASE, while FAIL and NOT_EVALUATED map to QUARANTINE. The Agent creates a pending draft; only an authorized QA Approver can make the final approval or rejection decision.

## 4. Datasets

The project uses deterministic synthetic shipment data to simulate pharmaceutical cold-chain transportation scenarios.

| Dataset | Source | Licence | Volume |
|---|---|---|---|
| Pharmaceutical product data | Synthetic generator | Project-generated | 5 products |
| Shipment data | Synthetic generator | Project-generated | 500 shipments |
| Temperature readings | Synthetic generator | Project-generated | 1,498,386 readings |
| Data quality checks | Pipeline validation | Project-generated | 509 checks |

### Dataset Characteristics

- Five pharmaceutical products with different stability requirements.
- Five-minute temperature-reading generation interval.
- Normal and excursion temperature scenarios.
- Product-specific exposure limits.
- Deterministic generation using seed `42`.

### Verified Dataset Results

| Metric | Result |
|---|---:|
| Products | 5 |
| Shipments | 500 |
| Temperature readings | 1,498,386 |
| Data quality checks | 509/509 PASS |
| Gold PASS | 255 |
| Gold FAIL | 245 |
| Shipments with excursions | 300 |
| Detected excursions | 372 |

Synthetic dataset source URL: Not applicable; data is generated by the project.

Licence: Project-generated synthetic data. Confirm the repository's applicable project licence before redistributing.

Generation command: Refer to the actual generator module and its supported CLI options in `src/coldchain_sentinel/pipeline/`. Do not assume a standalone `pipelines/generate_synthetic.py` script exists.

## 5. Prerequisites

- Windows 10/11 or compatible operating system.
- Git.
- Docker Desktop with Docker Compose.
- Ollama installed on the host machine.
- Sufficient RAM, CPU and storage for PostgreSQL and local LLM execution.
- Node.js and npm (required for local frontend development).
- Python (required for local backend development).

### Ollama Models

Install the required models:

```bash
ollama pull qwen2.5:7b
ollama pull nomic-embed-text
```

The project uses:

| Model | Purpose |
|---|---|
| `qwen2.5:7b` | Chat, RAG answer generation and Agent tool calling |
| `nomic-embed-text` | Document and query embeddings |

The backend container connects to host Ollama through:

```text
http://host.docker.internal:11434
```

## 6. Configuration

Copy `.env.example` to `.env` and configure the required environment variables.

```powershell
Copy-Item .env.example .env
```

Never commit `.env` or expose secrets in GitHub.

### Important Configuration

| Variable / Setting | Purpose |
|---|---|
| `DATABASE_URL` | PostgreSQL connection |
| JWT secret configuration | Token signing and authentication |
| `OLLAMA_BASE_URL` | Ollama server connection |
| `OLLAMA_CHAT_MODEL` | Chat/Agent model configuration |
| `OLLAMA_EMBED_MODEL` | Embedding model configuration |
| `VITE_API_BASE_URL` | Frontend API base URL |
| CORS configuration | Permitted frontend origins |

Check `.env.example` and the actual application configuration for exact variable names and defaults before deployment.

### Database Configuration

| Environment | Host Port | Database | User |
|---|---:|---|---|
| Main database | 5432 | `coldchain` | `coldchain_user` |
| Test database | 5433 | `coldchain_test` | `coldchain_test_user` |

Keep test and main database configurations separate.

## 7. Run Locally

### Step 1: Clone the repository

```bash
git clone https://github.com/Nandani9443/ubi-ec27-03-coldchain-sentinel.git

cd ubi-ec27-03-coldchain-sentinel
```

### Step 2: Configure environment

Create `.env` using `.env.example` and set the required configuration values.

### Step 3: Start the application

```bash
docker compose up -d --build
```

### Step 4: Check service status

```bash
docker compose ps
```

### Step 5: Apply database migrations

```bash
docker compose exec backend alembic upgrade head
```

### Step 6: Access the application

| Service | URL |
|---|---|
| Frontend | http://localhost:5173/ |
| Backend health | http://localhost:8000/health |
| Database health | http://localhost:8000/health/db |
| Swagger API documentation | http://localhost:8000/docs |

### Step 7: RAG Document Ingestion

Run the RAG ingestion command inside the backend container:

```bash
docker compose exec backend python -m coldchain_sentinel.rag.ingest --project-root /app
```

The `--project-root /app` argument ensures the application resolves the managed documentation directories correctly inside the container.

### Step 8: Verify RAG indexing

Check the ingestion output and confirm that the expected document chunks have been indexed.

A previously verified clean-clone ingestion indexed 70 document chunks. This is a reference result, not a guarantee for every fresh run.

## 8. Tests and CI

The project contains backend tests, API tests, pipeline tests, RAG/Agent tests and frontend verification.

### Example Focused Backend Test

```bash
python -m pytest tests/test_api_dispositions.py -q
```

### Frontend Build

```bash
cd frontend
npm ci
npm run build
```

### CI/CD

GitHub Actions is configured in:

```text
.github/workflows/
```

The latest GitHub Actions run was reported as passed.

CI verification should be checked in the repository's latest workflow run before claiming a new successful result.

### Testing Status

| Area | Status |
|---|---|
| Product stability rules | Focused tests previously passed |
| Disposition API | 24 focused tests previously passed |
| Agent/RAG implementation | 186 focused tests previously passed |
| Frontend build | Previously verified |
| GitHub Actions | Latest reported run passed |
| Backend coverage target | Pending evidence |
| Complete RAG evaluation | Pending evidence |
| Clean-clone startup timing | Pending measured evidence |

Do not interpret focused test results as proof that the entire test suite or all acceptance criteria have passed.

## 9. Deployment

ColdChain Sentinel supports Docker Compose deployment.

### Docker Services

| Service | Purpose |
|---|---|
| `db` | Main PostgreSQL database |
| `db-test` | Separate test PostgreSQL database |
| `backend` | FastAPI application |
| `frontend` | React + Vite application |
| `pipeline` | Data pipeline execution |

### Build and Start

```bash
docker compose up -d --build
```

### View Running Services

```bash
docker compose ps
```

### View Backend Logs

```bash
docker compose logs -f backend
```

### Stop Services

```bash
docker compose stop
```

### Restart Services

```bash
docker compose start
```

### Stop and Remove Containers

```bash
docker compose down
```

**Database safety:** Avoid `docker compose down -v` during routine operations because it removes persistent volumes and can delete stored database data.

### Deployment Verification

Verify:

- Backend health endpoint.
- Database connectivity.
- Frontend accessibility.
- Database migration status.
- Ollama model availability.
- RAG document indexing.
- Shipment and Gold evaluation availability.

A clean-clone startup time below 30 minutes must only be claimed after measuring it on a clean environment, excluding model-download time as specified by the acceptance criterion.

## 10. RAG Evaluation Results

ColdChain Sentinel uses Retrieval-Augmented Generation to answer questions using product stability documents and SOP evidence.

### RAG Configuration

| Configuration | Value |
|---|---|
| Vector database | PostgreSQL + pgvector |
| Embedding model | `nomic-embed-text` |
| Embedding dimension | 768 |
| Chat model | `qwen2.5:7b` |
| Retrieval top-k | 5 |
| Similarity threshold | 0.35 |
| Answer generation | Ollama |
| Citations | Retrieved document evidence |

### RAG Indexing Reference

| Metric | Previously Verified Result |
|---|---:|
| Indexed document chunks | 70 |
| Embedding dimensions | 768 |
| Retrieval top-k | 5 |

### Evaluation Results

| Metric | Result |
|---|---|
| Evaluation questions | Pending final evaluation |
| Unanswerable questions | Pending final evaluation |
| Retrieval hit rate @k | Not yet evidenced |
| Answer correctness | Not yet evidenced |
| Citation accuracy | Not yet evidenced |
| Abstention accuracy | Not yet evidenced |

The RAG evaluation metrics must be populated only after executing the defined evaluation dataset and recording the actual results. Do not report assumed accuracy or retrieval scores.

## 11. Screenshots

Store project screenshots in:

```text
docs/screenshots/
```

Recommended screenshots:

1. Login page.
2. Main dashboard.
3. Shipment monitoring page.
4. Shipment details and Gold evaluation.
5. RAG assistant response with citations.
6. Agent recommendation and supporting evidence.
7. Disposition review page.
8. QA approval/rejection workflow.
9. Audit log.
10. Swagger API documentation.
11. Docker Compose service status.
12. GitHub Actions successful CI run.

Use genuine screenshots from the running application. Do not use mock screenshots as implementation evidence.

## 12. Acknowledgements and AI Assistance

ColdChain Sentinel was developed as part of the UsefulBI Pre-Onboarding Engineering Challenge 2027.

AI assistance tools, including OpenAI ChatGPT and Anthropic Claude, were used for development support, technical explanations, documentation assistance, debugging guidance and review.

All implementation details and technical claims in the final submission should be checked against the actual project repository and available test evidence.

Third-party technologies and libraries are acknowledged through their respective official documentation and applicable licences.

## 13. Known Limitations

1. AI-generated recommendations depend on model behavior and retrieved evidence.
2. Local Ollama inference requires sufficient host compute resources and may introduce response latency.
3. RAG answer quality depends on the quality, coverage and relevance of indexed documents.
4. The Agent supports RELEASE and QUARANTINE recommendations; REJECT is a human QA decision.
5. The Agent creates pending disposition drafts and does not independently finalize QA decisions.
6. Complete RAG evaluation metrics require recorded evaluation results.
7. Backend coverage against the required threshold needs supporting evidence.
8. Clean-clone deployment timing requires a separately measured result.
9. Pipeline idempotency requires dedicated verification evidence before it can be claimed.
10. Performance and scalability claims should be supported by measured results from the target environment.

---

**Project Repository:** https://github.com/Nandani9443/ubi-ec27-03-coldchain-sentinel

**Project:** ColdChain Sentinel

**Assignment:** UsefulBI Pre-Onboarding Engineering Challenge 2027

**Assignment ID:** UBI-EC27-03