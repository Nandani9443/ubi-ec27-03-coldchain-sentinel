# ADR-001: Database Selection

**Status:** Accepted

## Context

ColdChain Sentinel needs persistent, linked records for products, shipments, logger readings, excursions, shipment summaries, users, disposition recommendations, approvals, and audit events. The existing ER diagram models these relationships with primary and foreign keys and describes integrity constraints. The application also needs semantic retrieval over SOP and product stability document chunks, with product and document metadata available to filter retrieval.

The HLD proposes PostgreSQL with pgvector. The current repository has a Compose definition for a PostgreSQL image with pgvector, but no application schema, migrations, or vector retrieval implementation.

## Decision

Use PostgreSQL as the application’s relational database and pgvector for document-chunk embeddings and similarity search. This is the selected architecture; it does not imply that the schema or retrieval capability is already implemented.

## Alternatives considered

- **MySQL:** Supports relational data and transactions, but would require a separate vector-search solution for the planned RAG functionality.
- **MongoDB:** Offers flexible document storage, but the project's highly relational shipment, approval, and audit data makes PostgreSQL a more natural fit.
- **PostgreSQL without pgvector:** Provides the relational model but would require a separate vector store or a non-semantic retrieval approach for the planned RAG feature.
- **A separate relational database and vector database:** Could allow independent scaling or specialized vector operations, but adds another service, integration, and operational burden that is not justified by the current project scope.

## Consequences

**Positive**

- Relational constraints and transactions fit shipment, product, reading, excursion, disposition, approval, and audit relationships.
- Keeping document metadata and embeddings in PostgreSQL supports metadata-filtered retrieval alongside application data.
- One database service simplifies local Docker Compose setup and data consistency across the planned application.

**Negative**

- The database must be configured with the pgvector extension. The chosen embedding model will determine vector dimensions and related schema details; that model and dimension will be selected during RAG implementation.
- Combining transactional and vector workloads can constrain independent tuning or scaling if either workload grows substantially.
- A database service is not yet a database implementation: schema creation, migrations, indexes, constraints, and retrieval queries remain to be built.

## Rationale

The ERD is relational, and the application depends on preserving referential integrity across shipment processing and human approval records. PostgreSQL addresses that need while pgvector supports the HLD’s RAG requirement without introducing a second database service. This is a proportionate choice for the assignment’s local-first Compose deployment and can be revisited if measured workload needs justify separating vector search.
