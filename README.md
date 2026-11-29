# Skynet Flight Disruption Recovery Agent

[![CI](https://github.com/GrandhiVineeth119/skynet-recovery-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/GrandhiVineeth119/skynet-recovery-agent/actions/workflows/ci.yml)
![Python Version](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.14-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688)
![SQLite WAL](https://img.shields.io/badge/Storage-SQLite%20WAL%20(BEGIN%20IMMEDIATE)-lightgrey)
![License](https://img.shields.io/badge/License-Proprietary-red)

> Autonomous, evidence-backed disruption recovery agent service for flight training academies.
> Implements **Level 1** (read-only autonomous investigation) and **Level 2** (supervised coordinator state machine with deterministic hard rules gate, operations reviewer, and atomic apply engine).

---

## Key Features & PRD Guarantees

1. **Dual Autonomy Levels:**
   - **Level 1 (Read-Only):** Model investigates disruptions via typed tools (`read_snapshot`, `read_weather`, `validate_plan`, `read_run`), explores recovery options, and ranks proposals by objective tuple. Zero write permissions.
   - **Level 2 (Supervised Coordinator):** Multi-agent state machine separating the **Recovery Planner** (LLM), **Deterministic Hard Rules Gate** (zero-LLM Python validator), **Operations Reviewer** (zero-tool operational challenger), and **Human Dispatcher Approval**.
2. **Zero-LLM Hard Rules Gate:**
   - 100% deterministic rule enforcement: pilot duty limits ($\le 240$ min), aircraft module compatibility (Cessna for NAV+BASIC, Piper for BASIC only), 15-minute turnaround buffers, weather freshness ($\le 15$ min, status clear), and 15-minute delay slot increments ($\le 90$ min).
   - Unaffected flights (F3, F4) remain 100% byte-equivalent.
3. **Anti-Hallucination Reviewer Constraints:**
   - Operations Reviewer has no tool access and must cite concrete entity IDs (`ReviewIssue.entity_ids`) for any flagged issues. Vacuous or generic objections are rejected at schema validation.
4. **Atomic Concurrency & Storage Invariants:**
   - SQLite WAL mode with `BEGIN IMMEDIATE` transaction serialization.
   - Optimistic Concurrency Control (CAS) on `snapshots.revision`. Competing or stale applies are safely rejected with `ConflictError("SNAPSHOT_REVISION_STALE")`.
   - Commit-time revalidation against live DB state and fresh weather evidence baselines.
   - Server-side idempotency cache on `(actor_id, tenant_id, operation, idempotency_key)` replaying identical results without re-executing writes.
5. **Strict Scope Isolation:**
   - Multi-tenant boundary filtering on `(school_id, base_id)`. Adversarial fixture data (`foreign_scope`) is stripped before ingestion.

---

## Architecture Overview

```mermaid
flowchart TD
    subgraph Client / Dispatcher
        D[Human Dispatcher / API Client]
    end

    subgraph FastAPI Gateway
        API[FastAPI Gateway / Auth / Scoping]
    end

    subgraph Orchestration Engine
        COORD[Recovery Coordinator State Machine]
        PLANNER[Recovery Planner Agent]
        GATE[Deterministic Hard Rules Gate]
        REVIEWER[Operations Reviewer Agent]
    end

    subgraph Persistence Layer
        DB[(SQLite WAL Engine)]
        CAS[Atomic Apply CAS Engine]
    end

    D -->|POST /v1/runs| API
    API --> COORD
    COORD -->|1. Propose Plan| PLANNER
    PLANNER -->|2. Candidate Schedule| GATE
    GATE -->|3. Policy Violations / Pass| COORD
    COORD -->|4. Verify Realism| REVIEWER
    REVIEWER -->|5. Accept / Revise Issues| COORD
    COORD -->|6. Awaiting Approval| D
    D -->|7. Approve Proposal| API
    D -->|8. Apply Proposal + Idempotency-Key| API
    API --> CAS
    CAS -->|9. Revision CAS + Commit Revalidation| DB
```

---

## Quick Start Guide

### 1. Prerequisites & Installation
```bash
# Clone the repository
git clone https://github.com/GrandhiVineeth119/skynet-recovery-agent.git
cd skynet-recovery-agent

# Create and activate virtual environment
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### 2. Configure Environment
```bash
cp .env.example .env
# Edit .env if you wish to configure live Gemini API keys (optional; tests run offline via ScriptedModelAdapter)
```

### 3. Database Reset and Seed
```bash
# Drop existing tables and recreate empty schema
python cli.py reset

# Seed authoritative candidate kit fixtures (snapshot, weather, disruption, policies, identities)
python cli.py seed
```

### 4. Interactive Narrative Demonstration CLI
Run the narrative demo to see relative timestamps, state transitions, reviewer revision, approval, and CAS collision handling:
```bash
# Level 2 Supervised Recovery Demo
python cli.py demo D1 --level 2

# Level 1 Read-Only Investigation Demo
python cli.py demo D1 --level 1
```

### 5. Running the Automated Test Suite
Run the complete 99-test verification suite covering units and all 18 scenarios (C01–C18):
```bash
python -m pytest -v
```

### 6. Starting the FastAPI REST Gateway
```bash
uvicorn app.api.main:app --host 0.0.0.0 --port 8000 --reload
# Interactive Swagger docs available at: http://localhost:8000/docs
```

---

## API Usage Examples

### 1. Initiate Recovery Run
```bash
curl -X POST http://localhost:8000/v1/runs \
  -H "Authorization: Bearer token-disp-school-a" \
  -H "Idempotency-Key: run-req-001" \
  -H "Content-Type: application/json" \
  -d '{"level": 2, "disruption_id": "D1"}'
```

### 2. Approve Proposal (Dispatcher)
```bash
curl -X POST http://localhost:8000/v1/runs/run-demo-123/approve \
  -H "Authorization: Bearer token-disp-school-a" \
  -H "Content-Type: application/json" \
  -d '{
    "proposal_hash": "025100742c390ac4549c4bba9b0577641d075599d27d6fbae5fa30709acd5686",
    "expected_snapshot_revision": 1
  }'
```

### 3. Atomic Apply Proposal
```bash
curl -X POST http://localhost:8000/v1/runs/run-demo-123/apply \
  -H "Authorization: Bearer token-disp-school-a" \
  -H "Idempotency-Key: apply-req-001" \
  -H "Content-Type: application/json" \
  -d '{
    "proposal_hash": "025100742c390ac4549c4bba9b0577641d075599d27d6fbae5fa30709acd5686",
    "expected_snapshot_revision": 1
  }'
```

---

## Assessment Deliverables Documentation

- [DECISIONS.md](DECISIONS.md): Architectural decisions, state transitions, concurrency model, schemas, prompts, and production improvement roadmap.
- [EVALUATION.md](EVALUATION.md): Complete results matrix for scenarios C01–C18, Level 1 vs Level 2 comparative metrics, execution traces, and Dispatcher Decision Report.
- [AI_USAGE.md](AI_USAGE.md): AI tooling, representative prompts, and an independently verified execution trace.
- [DEMO_SCRIPT.md](DEMO_SCRIPT.md): Step-by-step recording guide for the under 3-minute demonstration video.
- [TASKS.md](TASKS.md): Detailed progress and milestone completion tracker.
