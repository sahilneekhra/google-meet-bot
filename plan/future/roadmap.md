# Implementation Roadmap

For the target module layout and database design referenced below, see [current/architecture.md](../current/architecture.md) and [current/database-schema.md](../current/database-schema.md).

## Completed

- [x] **Phase 0 — Modular Monolith Restructuring (PR #2)**
  - Separated project into 5 business modules (`meeting/`, `organization/`, `authorization/`, `retrieval/`, `intelligence/`) and 2 supporting folders (`api/`, `shared/`).
  - Moved `meeting_bot.py` → `meeting/bot.py`, `audio_recorder.py` → `meeting/audio_recorder.py`, `transcriber.py` → `meeting/transcriber.py`, `config/settings.py` → `shared/config.py`.
  - Updated imports in `main.py`, `tests/test_pipeline.py`, and `README.md`.
  - Verified live Meet flow and unit tests (`uv run python -m unittest discover -s tests -v`).

## Upcoming Phases

Each phase should be delivered on its own branch/PR with unit tests passing offline in CI (`windows-latest`, `uv sync --locked`).

- [ ] **Phase 1 — Foundation (`shared/`, `meeting/metadata.py`, DB Infrastructure)**
  - Add core dependencies via `uv add`: `sqlalchemy`, `psycopg[binary]`, `pgvector`, `alembic`, `fastapi`, `uvicorn[standard]`, `pydantic` (and dev dep `httpx`). Verify Python 3.14 Windows wheel compatibility before locking.
  - Extend `shared/config.py` and `.env.example` with DB, embedding, LLM, auth, and RAG settings.
  - Add `shared/db.py`, `shared/llm.py`, `shared/models.py`, and `shared/storage.py` (supporting both new `metadata.json` and legacy `output/` folders).
  - Add additive `meeting/metadata.py` so completed meetings write `metadata.json` (`meeting_id`, `meeting_url`, `meeting_code`, `started_at`, `ended_at`, `participants`, `is_confidential`, model names) without altering existing TXT/JSON/MD outputs.
  - Add `docker-compose.yml` (`pgvector/pgvector:pg17`) and initial Alembic migrations in `migrations/`.

- [ ] **Phase 2 — `organization/` Module** *(can start after Phase 1)*
  - Employee, department, designation, and alias models & repository.
  - PostgreSQL `WITH RECURSIVE` hierarchy queries (direct/indirect subordinates, manager chain, cycle-safe guard).
  - Unit tests covering single-level, multi-level, root/leaf, and cycle-safe trees.

- [ ] **Phase 3 — `authorization/` Module** *(depends on `organization/`)*
  - Auth principal abstraction (`AuthProvider` interface — JWT/OIDC-ready + gated dev mode).
  - Meet display-name / alias → `employee_id` resolution (fail-closed for unmapped names).
  - `MeetingAccessPolicy` + shared SQL `accessible_meetings` CTE builder (participation, hierarchy on non-confidential meetings, explicit grants).
  - Unit tests covering participant allowed, non-participant denied, manager allowed (non-confidential), manager denied (confidential unless granted), expired/revoked grants, and unmapped guests.

- [ ] **Phase 4 — `retrieval/` Module** *(depends on `authorization/`)*
  - Segment-aware, timestamp-preserving transcript chunker (deterministic IDs, configurable overlap, optional Whisper repetition cleanup without modifying raw segments).
  - Pluggable `EmbeddingProvider` interface and default implementation.
  - Idempotent ingestion pipeline (`content_hash` skip/re-ingest, atomic PostgreSQL transactions).
  - Stage 1 (`meeting_summary_embeddings`) and Stage 2 (`transcript_chunks`) retrieval with SQL-level authorization pre-filtering.
  - Unit tests verifying summary/transcript separation, timestamp preservation, zero unauthorized leakage, and legacy `output/` ingestion.

- [ ] **Phase 5 — `intelligence/` Module** *(depends on `retrieval/`)*
  - Grounded prompt templates for discovery, single/multi-meeting Q&A, and cross-meeting consolidated MOM.
  - Evidence gate (refuses to invoke LLM when supporting chunks are absent or below threshold).
  - Citation extraction & validation strictly against retrieved chunks (dates + timestamps).
  - Consolidated MOM output separating **Discussions**, **Decisions**, **Pending Items**, **Action Items**, and **Meeting References**.
  - Unit tests for evidence gating, citation validation, and multi-meeting MOM structure.

- [ ] **Phase 6 — `api/`, CLI Extensions & Documentation**
  - FastAPI app in `api/` (`/health`, `/meetings`, `/meetings/ingest`, `/search/meetings`, `/qa/ask`, `/qa/consolidate`).
  - Additive CLI subcommands in `main.py`: `ingest`, `ask`, `serve` (plus optional `--ingest` on `join`/`transcribe`).
  - API tests via FastAPI `TestClient` with stubbed services.
  - Update root `README.md` with Docker Compose, Alembic, API, and backfill instructions.

## Open Decisions

Resolve these before starting the relevant phase:

1. **Embedding provider & vector dimension (`N`)** *(before Phase 1/4)*:
   - API-based embeddings (OpenAI-compatible HTTP endpoint — lightweight, zero Python 3.14 wheel risk), **or**
   - Local ONNX / `fastembed`, **or**
   - `sentence-transformers` (heavier `torch` install — verify Python 3.14 Windows wheels first).
2. **Authentication mechanism** *(before Phase 3)*:
   - Expected auth scheme for FastAPI (JWT/OIDC bearer token, API gateway header, etc.) and whether a dev-only `AUTH_MODE=dev` resolver is acceptable locally.
3. **Former-subordinate historical access** *(before Phase 2/3)*:
   - Should managers retain access to historical meetings attended by employees who are now `is_active = FALSE`? (Current SQL draft allows it; easy to toggle.)
4. **Confidential meeting overrides** *(before Phase 3)*:
   - Confirm default fail-closed rule: only explicit participants, organizer, and explicit `meeting_access_grants` can access `is_confidential = TRUE` (no hierarchy bypass, unless an admin/compliance role is added later).
5. **Packaging cleanup** *(optional)*:
   - `pyproject.toml` still uses `uv_build` pointing to the stub `src/google_meet_bot/__init__.py`. Decide later whether to set `[tool.uv] package = false` or package the modules under `src/`.

## Known Technical Notes & Risks

- **Python 3.14 wheel availability (Windows):** CI runs `uv sync --locked` on `windows-latest` with Python `3.14`. Verify every new dependency with `uv add` early before committing heavy ML packages.
- **Offline CI testing:** Unit tests must use fakes/in-memory repositories, fake embeddings, and fake LLM clients so CI requires no Docker, PostgreSQL, GPU, or `GROQ_API_KEY`. Add integration tests against Dockerized PostgreSQL + `pgvector` separately.
- **No speaker diarization yet:** Groq Whisper `verbose_json` currently returns timestamps without speaker IDs. `speaker_label` / `speaker_employee_id` are nullable in the schema so diarization plugs in later without breaking migrations.
- **Whisper silence hallucinations / overlaps:** Observed repeated trailing phrases (e.g., `"Thank you."`) and slightly overlapping segment bounds in real recordings. Store raw segments unmodified in `transcript_segments`; apply optional duplicate-tail suppression only during chunk construction.
- **Stale `pip install` messages:** `meeting/bot.py` still has legacy `pip install` hints in a few exception strings — clean up to `uv add` opportunistically when touching that file.
