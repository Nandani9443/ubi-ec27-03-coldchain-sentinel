# ADR-002: Backend Framework

**Status:** Accepted

## Context

ColdChain Sentinel requires REST endpoints for file registration, shipment and excursion data, disposition recommendations, and QA approval. The assignment calls for request and response validation, API documentation, authentication and role checks enforced by the server, and a Python data-processing and AI stack. The HLD assigns API coordination, business rules, permissions, and approval enforcement to a FastAPI backend.

The repository currently contains Python generator code, but no FastAPI application, API routes, authentication, or authorization implementation.

## Decision

Use FastAPI with Python for the backend API and application coordination. The framework choice is accepted; the backend remains planned functionality and is not currently implemented.

## Alternatives considered

- **Flask:** A lightweight Python option with a flexible ecosystem, but request validation and API schema conventions would require more explicit assembly for the documented endpoint requirements.
- **A non-Python backend:** Could serve the REST API, but would introduce another language boundary between API orchestration and the existing Python generator and planned Python processing and AI components.

## Consequences

**Positive**

- Python provides a common implementation language for the API, existing generator, and planned processing and AI components.
- FastAPI supports typed request and response models and generated OpenAPI documentation, matching the validation and `/docs` requirements.
- API routers and service-layer boundaries can keep transport handling separate from processing and business rules.
- Authentication, role-based authorization, and QA approval checks can be enforced in backend dependencies and application services rather than trusted to the frontend.

**Negative**

- The project must implement and test secure authentication, role checks, error handling, and audit behavior; choosing a framework does not provide these policies automatically.
- Long-running data processing and AI tasks should execute outside the API request-response lifecycle, using a separate processing module or background execution mechanism coordinated by the backend. This introduces additional orchestration and error-handling requirements.
- The frontend and backend need a defined API contract and configuration for the API base URL.

## Rationale

FastAPI aligns with the required REST API, validation, and interactive API documentation while allowing the backend to coordinate Python processing. Keeping authorization on the server is essential because only an authorized QA approver may finalize a disposition. The decision establishes the framework and responsibilities, not an assertion that these controls or endpoints already exist.
