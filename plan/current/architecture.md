# Architecture Plan — Modular Monolith

This project is a **modular monolith** inside a single repository and a single Python environment managed with **`uv`**. We intentionally avoid microservices and extra infrastructure unless a measured technical requirement justifies them.

## 1. High-Level Structure

We maintain **5 business modules** (each ownable by a separate team) and **2 thin supporting folders**:

```text
google-meet-bot/
├── main.py                 # Unified CLI entrypoint
├── pyproject.toml          # Single source of truth (uv)
├── uv.lock                 # Committed lockfile
├── .python-version         # Python 3.14
├── .env.example            # Documented environment variables (no secrets)
├── plan/                   # Architecture, schema, and roadmap docs
├── meeting/                # Module 1: Meet bot, audio, transcription, summary
├── organization/           # Module 2: Employees, departments, hierarchy
├── authorization/          # Module 3: Access control & confidentiality policy
├── retrieval/              # Module 4: Chunking, embeddings, pgvector search
├── intelligence/           # Module 5: RAG orchestration, Q&A, MOM
├── api/                    # Supporting: FastAPI routes & schemas
├── shared/                 # Supporting: config, DB, LLM client, utilities
├── migrations/             # (Planned) Alembic DB schema migrations
└── tests/                  # Unit & integration tests
```

## 2. Module Ownership & Contracts

| Module | Status | Responsibility | Public Contract | Depends On |
|---|---|---|---|---|
| **`meeting/`** | Active | Selenium Google Meet automation (`bot.py`), WASAPI loopback recording (`audio_recorder.py`), Groq Whisper transcription & summarization (`transcriber.py`), plus planned `metadata.py` sidecar (`metadata.json`). | Produces session artifacts (`audio.wav`, `transcript.json`, `transcript.txt`, `summary.md`, planned `metadata.json`). | `shared/` only |
| **`organization/`** | Skeleton | Departments, designations, employees, Meet display-name/email aliases, and PostgreSQL `WITH RECURSIVE` hierarchy traversal. | `OrganizationService`: `get_employee()`, `get_subordinates()`, `get_manager_chain()`, `resolve_alias()`. | `shared/` only |
| **`authorization/`** | Skeleton | Auth principal handling, participant-to-employee mapping, hierarchy & confidentiality access policies, and the reusable SQL `accessible_meetings` CTE builder. | `AuthorizationService` / `AccessPolicy`: `can_access_meeting()`, `get_accessible_meeting_sql()`. | `shared/`, `organization/` |
| **`retrieval/`** | Skeleton | Segment-aware timestamp-preserving chunking, pluggable embedding provider, idempotent ingestion, and authorized `pgvector` similarity search (summaries & transcript chunks kept separate). | `RetrievalService`: `ingest_meeting()`, `search_summaries()`, `search_transcript_chunks()` (always requires auth context). | `shared/`, `authorization/` |
| **`intelligence/`** | Skeleton | Grounded RAG orchestration, evidence gating, conversational Q&A, cross-meeting analysis, consolidated MOM, prompts, and citation validation. | `IntelligenceService`: `discover_meetings()`, `ask()`, `consolidate_mom()`. | `shared/`, `retrieval/` |
| **`api/`** *(supporting)* | Skeleton | Thin FastAPI layer (auth extraction, request validation, HTTP responses). No business logic. | REST endpoints (`/health`, `/meetings`, `/search`, `/qa`, `/mom`, `/ingest`). | Services above |
| **`shared/`** *(supporting)* | Active (`config.py`) | Env-driven configuration (`config.py`), planned DB engine/sessions (`db.py`), LLM client wrapper (`llm.py`), shared DTOs (`models.py`), session folder reader (`storage.py`). | Reused utilities & infrastructure adapters. | Stdlib / third-party |

### Dependency Direction (No Circular Imports)

```mermaid
flowchart LR
    shared["shared/"]
    meeting["meeting/"]
    org["organization/"]
    auth["authorization/"]
    ret["retrieval/"]
    intel["intelligence/"]
    api["api/ and main.py"]

    shared --> meeting
    shared --> org
    org --> auth
    auth --> ret
    ret --> intel
    intel --> api
    meeting -. "session outputs (output/)" .-> ret
```

**Team boundary rules:**
1. Import other modules only through their public service/protocol contract — never reach into another module's `repository.py`.
2. Keep `organization/` (who reports to whom) strictly separate from `authorization/` (who can access which meeting).
3. Keep `shared/` and `api/` thin; changes to `shared/` and `migrations/` should be reviewed across affected teams.

## 3. Two-Stage RAG & Cross-Meeting Intelligence

```mermaid
flowchart TD
    Q["User Question + Auth Principal"] --> Auth["authorization/ (accessible_meetings CTE)"]
    Auth --> S1["Stage 1: retrieval/ (meeting_summary_embeddings)"]
    S1 --> Candidate["Authorized Candidate Meetings"]
    Candidate --> S2["Stage 2: retrieval/ (transcript_chunks + re-enforced auth CTE)"]
    S2 --> Gate{"Sufficient Transcript Evidence?"}
    Gate -- No --> Refuse["Return 'Insufficient evidence' (no LLM call)"]
    Gate -- Yes --> Gen["intelligence/ (chronological context + LLM + citation validation)"]
    Gen --> Ans["Grounded Answer with Meeting Dates & Timestamps"]
```

- **Stage 1 — Meeting Discovery (Summary RAG):** Searches `meeting_summary_embeddings` to answer questions like *"Which meetings covered Kafka migration?"* or *"When did we discuss database optimization?"*.
- **Stage 2 — Transcript-Grounded Q&A:** Searches `transcript_chunks` scoped to candidate meetings (re-applying authorization in SQL). Preserves `meeting_id`, `start_sec`, `end_sec`, `speaker_label`, and `chunk_index`.
- **Evidence Gate:** If no chunks meet the similarity threshold, the system refuses to generate an answer rather than hallucinating.
- **Cross-Meeting Consolidated MOM:** Uses Stage 1 to discover all relevant authorized meetings, pulls balanced chunks per meeting via a SQL window function (`ROW_NUMBER() OVER (PARTITION BY meeting_id ...)`), and generates a structured output separating **Discussions**, **Decisions**, **Pending Items**, **Action Items**, and **Meeting References**.

## 4. Access Control Policy

For an authenticated `employee_id`:
1. **Organizer** of the meeting → allowed.
2. **Direct mapped participant** (`meeting_participants.employee_id = user_id`) → allowed (works for both standard and confidential meetings). Unmapped Google Meet display names (`employee_id IS NULL`) **fail closed**.
3. **Explicit non-expired, non-revoked grant** (`meeting_access_grants`) → allowed (works for confidential meetings).
4. **Manager hierarchy** (any direct or indirect subordinate via `WITH RECURSIVE` is a mapped participant) → allowed **only when `is_confidential = FALSE`**.

Authorization is enforced **inside PostgreSQL SQL before vector results reach Python or the LLM**.

## 5. Key Engineering Principles

1. Preserve existing Google Meet bot functionality; do not duplicate transcription or summarization logic.
2. Original timestamped transcript (`transcript_segments`) is the source of truth; summaries are for meeting discovery.
3. Keep summary retrieval and transcript retrieval separate.
4. Preserve timestamp, speaker (nullable until diarization), and meeting metadata throughout the pipeline.
5. Make models, database URLs, thresholds, and providers environment-driven via `.env` (documented in `.env.example`; never commit secrets).
6. Keep database-specific SQL isolated inside repository modules behind Python `Protocol` interfaces so business logic stays testable without external infra.
7. Maintain a single `uv`-managed environment (`pyproject.toml` + committed `uv.lock`). Always use `uv add` / `uv remove`, `uv sync`, and `uv run`.

## 6. Architecture Decisions

| Decision | Choice | Rationale |
|---|---|---|
| Architecture style | Modular monolith (5 modules + 2 supporting folders) | Simple to develop, test, and run; clear team boundaries without microservice overhead. |
| Primary DB & Vector Store | PostgreSQL + `pgvector` | Single database, atomic transactions across metadata + embeddings, SQL-level auth pre-filtering directly inside vector queries. Avoids running a separate Qdrant or Oracle instance unless a measured requirement arises. |
| Hierarchy traversal | PostgreSQL `WITH RECURSIVE` CTEs (cycle-safe) | Native to PostgreSQL; replaces Oracle's `START WITH ... CONNECT BY PRIOR`. |
| Schema migrations | Alembic (`uv run alembic upgrade head`) | Versioned, repeatable schema changes with rollback and multi-team conflict visibility. |
| Python environment | `uv` (`pyproject.toml` + `uv.lock`) | Reproducible fresh-laptop setup (`uv sync`). |
| Auto-ingestion after bot runs | Opt-in (`AUTO_INGEST_AFTER_MEETING=false` default) | Existing `join` / `transcribe` workflows keep working even when PostgreSQL is not running. |
| Legacy `output/` compatibility | Supported in loader | Existing folders without `metadata.json` derive `meeting_id`, date, code, and URL from folder name. |
