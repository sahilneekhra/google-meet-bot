# Project Plans & Architecture Documentation

This directory holds detailed architecture specifications, database designs, and implementation plans for extending **Google Meet Bot** into a **Meeting Intelligence & RAG Platform**.

For quick setup and running the existing bot, see the root [README.md](../README.md).

## Current Design (`plan/current/`)

| Document | Purpose |
|---|---|
| [current/architecture.md](./current/architecture.md) | Modular monolith design, 5 business modules, 2 supporting folders, team ownership boundaries, two-stage RAG flow, key decisions, and `uv` standard. |
| [current/database-schema.md](./current/database-schema.md) | Finalized PostgreSQL + `pgvector` schema (DDL), separate summary & transcript vector tables, `WITH RECURSIVE` hierarchy traversal, SQL-level authorized retrieval queries, and Alembic migrations *(design ready, implementation pending)*. |

## Future Plans (`plan/future/`)

| Document | Purpose |
|---|---|
| [future/roadmap.md](./future/roadmap.md) | Completed baseline, upcoming implementation phases, open decisions to confirm, and testing/compatibility notes. |

## Current Status

- **Completed:** Modular monolith restructuring (PR #2 — `meeting/`, `organization/`, `authorization/`, `retrieval/`, `intelligence/`, `api/`, `shared/`). Existing Meet bot, WASAPI recording, Groq Whisper transcription, and summarization are working with 12/12 unit tests passing.
- **Next Up:** Add `shared/db.py`, Docker Compose for PostgreSQL + `pgvector`, Alembic migrations, and implement modules incrementally per [future/roadmap.md](./future/roadmap.md).

## How to Keep This Updated

- Update status checkboxes in [future/roadmap.md](./future/roadmap.md) as phases ship.
- Record major technical decisions in the Architecture Decisions table in [current/architecture.md](./current/architecture.md).
- Keep [current/database-schema.md](./current/database-schema.md) aligned with `migrations/versions/` once migrations are added.
