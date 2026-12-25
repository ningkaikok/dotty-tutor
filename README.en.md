# Dotty Tutor

[中文](README.md) | **English**

[![CI](https://github.com/ningkaikok/dotty-tutor/actions/workflows/ci.yml/badge.svg)](https://github.com/ningkaikok/dotty-tutor/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/ningkaikok/dotty-tutor)](https://github.com/ningkaikok/dotty-tutor/releases)
[![License](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![React 19](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)](https://react.dev/)

**A production-grade AI Engineering reference architecture for hallucination-resistant tutoring.**

Built around Chinese textbooks, exam papers, and mistake coaching, Dotty Tutor tackles a core systems problem: **when LLMs inevitably hallucinate and drift, how do you wrap them in deterministic state machines, constrained symbolic verification, immutable evidence chains, and single-maintainer engineering discipline?**

> Status: Local-first engineering reference and controlled pilot MVP. Software invariants are covered by automated gates; large-scale classroom efficacy studies, multi-tenancy, and public SaaS operations are intentionally out of scope.

![Dotty Tutor Interactive Practice UI](demo-verified.png)

## 5 Core AI Engineering Patterns

Rather than wrapping a chat box around a system prompt, this repository focuses on **constraining model authority and keeping long-term system entropy under control**:

| Pattern | How It Works | Code & ADRs |
| --- | --- | --- |
| **Deterministic Guardrails over LLMs** | A code-owned tutoring state machine (`diagnose → explain → practice → verify`) prevents chat replies from ever marking a problem `mastered` without deterministic variation checks. Math equivalence uses a tri-state SymPy checker built on a restricted Python AST whitelist (blocking code injection and nested-exponent DoS). | [stateful_tutor.py](apps/api/application/services/stateful_tutor.py) · [answer_solver.py](apps/api/domain/questions/answer_solver.py) · [ADR-002](docs/adr/002-deterministic-tutor-guardrails.md) |
| **Source Grounding & Evidence-Derived Mastery** | Courseware citations are backfilled server-side from verified page numbers and sentence IDs so models cannot silently rewrite OCR text. Mastery replaces cumulative EMA with deterministic projections derived from immutable `(publication_id, question_id)` attempts, supporting teacher overrides and evidence-backed lecture checklists. | [mastery.py](apps/api/domain/learning/mastery.py) · [lecture_checklist.py](apps/api/application/services/lecture_checklist.py) · [ADR-001](docs/adr/001-knowledge-point-identity-and-mastery-v2.md) |
| **Simplifying as Multimodal Models Mature** | Mistake capture now defaults to native multimodal image reading with automatic fallback to OCR. Optional single-pass generation (`DOTTY_SINGLE_PASS_GENERATION=1`) collapses 4 sequential calls into 1 while keeping SymPy verification intact, backed by multi-batch refactors that removed 12,800+ lines of legacy glue code. | [mistake_recognition.py](apps/api/mistake_recognition.py) · [lesson_generation.py](apps/api/application/services/lesson_generation.py) · [ADR-003](docs/adr/003-multimodal-pipeline-simplification.md) |
| **Zero-Broker Async Runtime & Circuit Breaking** | Long-running PDF/OCR/generation jobs run on a PostgreSQL lease-based Job Store with heartbeat renewal, idempotent checkpoints, concurrent workers, and SSE progress streaming. Batch execution separates systemic upstream failures (401/429/timeout circuit breaker) from per-question quarantine and freezes non-secret `RunSnapshot` configs at enqueue time. | [job_store.py](apps/api/persistence/job_store.py) · [job_worker.py](apps/api/application/job_worker.py) · [ADR-004](docs/adr/004-postgres-job-store-and-circuit-breaker.md) |
| **Anti-AI-Slop Testing Discipline** | A CI discipline script enforces boundary-only mocking (external model/OCR/TTS runtimes only) and bans `time.sleep()` in favor of explicit `now=` injection. Changed-impact testing follows real Python import graphs into isolated PostgreSQL template DBs, paired with OpenAPI-to-TS drift checks and falsification ablation logs. | [check_test_discipline.py](scripts/check_test_discipline.py) · [test-changed.py](scripts/test-changed.py) · [ADR-005](docs/adr/005-anti-slop-testing-and-ablation.md) |

## Architecture Boundary

Dotty Tutor is a modular monolith: React 19 talks strictly to FastAPI over `/api` and SSE, all nondeterministic external services sit behind replaceable runtime adapters, and all state transitions, grading, and audit trails live in deterministic code and PostgreSQL transactions.

```mermaid
flowchart LR
  Web["React 19 + TS Web App<br/>Student Space / Teacher Studio"] -->|"/api & SSE"| API["FastAPI Routers & Services"]

  subgraph Guardrails["Deterministic Guardrails (Code & Transactions)"]
    SM["Tutoring State Machine<br/>StatefulTutor"]
    Solver["Restricted AST + SymPy<br/>Tri-State Equivalence"]
    Evidence["Immutable Snapshots / Grounding<br/>Derived Mastery v2"]
    Jobs["PostgreSQL Job Store<br/>Leases · Breaker · RunSnapshot"]
  end

  subgraph Nondeterministic["Nondeterministic Boundaries (Replaceable Adapters)"]
    LLM["Multimodal / Reasoning LLMs<br/>OpenAI-Compatible · DeepSeek · Ollama · Codex · Mock"]
    OCR["Dual OCR<br/>MinerU · pypdf"]
    TTS["3-Tier TTS Fallback<br/>Azure · Qwen3-TTS · Web Speech"]
  end

  API --> Guardrails
  Jobs --> Worker["Concurrent Python Worker"]
  Guardrails --> DB[("PostgreSQL JSONB + FTS")]
  Guardrails -.->|"Strict Schemas + Fallbacks"| Nondeterministic
```

## 3-Minute Zero-Key Quickstart

No LLM API keys or GPU required. Start with the Docker Compose `demo` profile to run Alembic migrations and idempotently seed a deterministic, fully synthetic classroom bundle (3 learners, published interactive paper, attributed mistakes, scheduled reviews, and a teacher override):

```bash
git clone https://github.com/ningkaikok/dotty-tutor.git
cd dotty-tutor

cp .env.docker.example .env
# Edit .env and set POSTGRES_PASSWORD to a URL-safe random string
docker compose --profile demo up --build --detach
```

Open <http://localhost:8080> and explore immediately:

- **Student Learning Space (`/learn`)**: Solve the seeded interactive paper with tiered hints, deterministic grading evidence, the expandable **AI Guardrail Inspector**, and offline-resilient sessions.
- **AI Mistake Coach (`/mistakes`)**: Inspect attributed mistakes, step through the code-enforced tutoring state machine, inspect live **AI Guardrails & Shadow Tool Audits**, variation checks, and spaced review.
- **Teacher Workspace (`/teacher`)**: Explore class mastery distributions, teacher override audit records, and the deterministic common-mistake lecture checklist.
- **Content Studio (`/studio`)**: Try resumable PDF uploads, source-grounded courseware authoring, and immutable publication workflows (plug in Ollama, DeepSeek, or any OpenAI-compatible endpoint for live models).

To boot with an empty database instead, run `docker compose up --build --detach`. For local hot-reload development, see [docs/development.md](docs/development.md).

## Scope & Experimental Boundaries

- **Core workflows (actively maintained)**: Source-grounded textbook/exam ingestion, interactive student practice, multimodal mistake coaching with variation verification, and teacher classroom analytics/checklists.
- **Optional / experimental modules**: Offline lesson video rendering (SVG → CairoSVG → FFmpeg), step-bound voice follow-up (local Whisper / cloud STT), and in-app blind model evaluation (`/studio/metrics`). Core flows do not require them.
- **Explicitly deferred**: Multi-tenant SaaS, public commercial hosting, account recovery, and controlled real-world learning-gain trials.

## Stack & Quality Gates

| Layer | Technologies & Automated Gates |
| --- | --- |
| Frontend | React 19, React Router, TypeScript, Vite, KaTeX · ESLint, Vitest + RTL, Playwright E2E, `pnpm check:api` OpenAPI drift gate |
| Backend | FastAPI, Pydantic, SQLAlchemy, Alembic, SymPy · Ruff, Pyright, parallel PostgreSQL template-DB test runner, mock/sleep discipline check |
| Data & Async | PostgreSQL (JSONB, GIN FTS, row locks & advisory locks), PostgreSQL Job Store + concurrent worker, SSE streaming, optional private object storage |
| External Runtimes | OpenAI-compatible / DeepSeek / Ollama / Codex CLI / Mock · MinerU / pypdf · Azure Speech / Qwen3-TTS / Web Speech |
| Monorepo | pnpm workspace + `uv.lock` pinned dependencies · path-aware GitHub Actions CI, Docker health check, and CodeQL |

## Documentation & ADRs

Most architectural documentation is maintained in Chinese alongside the codebase:

- **Architecture Decision Records**: [ADR-001 Mastery v2](docs/adr/001-knowledge-point-identity-and-mastery-v2.md) · [ADR-002 Deterministic Guardrails](docs/adr/002-deterministic-tutor-guardrails.md) · [ADR-003 Multimodal Simplification](docs/adr/003-multimodal-pipeline-simplification.md) · [ADR-004 PG Job Store & Breaker](docs/adr/004-postgres-job-store-and-circuit-breaker.md) · [ADR-005 Anti-Slop Testing](docs/adr/005-anti-slop-testing-and-ablation.md)
- **Evergreen Docs**: [Docs Index](docs/README.md) · [Architecture](docs/architecture.md) · [Codebase Guide](docs/codebase-guide.md) · [API Reference](docs/api.md) · [User-Task Ablation](docs/user-task-ablation.md)
- **Operations & Contributing**: [Development](docs/development.md) · [Deployment](docs/deployment.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

## License

Unless otherwise noted, original source code and documentation are licensed under the [Apache License 2.0](LICENSE). Third-party dependencies, models, textbooks, and user-uploaded content remain governed by their respective licenses.
