# Architecture & Technical Design Decisions

This document details the critical architectural decisions, safety invariants, concurrency models, prompts, and trade-offs implemented in the **Skynet Flight Disruption Recovery Service**.

---

## 1. Storage & Concurrency Model

### 1.1 SQLite WAL Mode with `BEGIN IMMEDIATE`
- **Context:** Flight operations centers (FOCs) operate at distributed airbases that require high local resilience, low latency, zero external operational dependencies, and zero-loss offline survival.
- **Decision:** Use SQLite with Write-Ahead Logging (`PRAGMA journal_mode=WAL`) and `PRAGMA synchronous=NORMAL`. All write transactions acquire an immediate write lock via `conn.execute("BEGIN IMMEDIATE;")` inside a custom context manager.
- **Rationale:** Standard SQLite deferred transactions start in read mode and attempt to upgrade to write mode on the first `UPDATE` or `INSERT`, leading to `SQLITE_BUSY` deadlocks under concurrent access. `BEGIN IMMEDIATE` acquires the reservation lock upfront, guaranteeing serialization of competing apply operations while permitting concurrent read-only queries.

### 1.2 Optimistic Concurrency Control (CAS) on `snapshots.revision`
- **Context:** Multiple dispatchers or agent runs may attempt to apply recovery plans concurrently.
- **Decision:** Enforce compare-and-swap (CAS) on `snapshots.revision`:
  ```sql
  UPDATE snapshots
  SET revision = revision + 1, updated_at = ?
  WHERE school_id = ? AND base_id = ? AND revision = ?;
  ```
- **Invariants:** If `rowcount == 0`, another transaction committed a state change after approval. The entire transaction rolls back immediately with `ConflictError("SNAPSHOT_REVISION_STALE")`.

### 1.3 Baseline Environmental Evidence Verification
- **Context:** Approvals granted by human dispatchers are strictly conditioned upon the environmental context observed at approval time.
- **Decision:** Approvals record `policy_revision_at_approval`, `weather_evidence_id_at_approval`, and `weather_version_at_approval`.
- **Invariants:** At commit time, live database records are checked inside the immediate transaction. If weather evidence version has changed or live weather observation age exceeds 15 minutes, apply is aborted with `ConflictError("EVIDENCE_REVISION_CHANGED")` or `ConflictError("WEATHER_STALE")`.

### 1.4 Idempotency Reconciliation Before CAS
- **Context:** Network retries, timeouts, or duplicate dispatcher submissions must not double-increment revisions or corrupt schedules.
- **Decision:** Every apply request carries a unique `Idempotency-Key`. Lookups occur on composite key `(actor_id, tenant_id, operation, idempotency_key)` before checking snapshot revision.
- **Invariants:**
  - If a matching completed record exists with the same canonical payload hash, the stored `ApplyResponse` is replayed immediately (`status: applied`), with zero roster mutations.
  - If the same key is reused with a differing payload, `ConflictError("IDEMPOTENCY_KEY_PAYLOAD_MISMATCH")` is raised.

---

## 2. Multi-Tenant Scope & Boundary Enforcement

### 2.1 Server-Side Tenant Isolation
- **Context:** Flying schools share infrastructure across bases (`school_a/base_1`, `school_b/base_2`).
- **Decision:** Every database query, API endpoint, and repository method strictly enforces `WHERE school_id = :school_id AND base_id = :base_id`.
- **Invariants:** Attempts to query foreign base snapshots, foreign weather evidence, foreign runs, or foreign disruptions raise `ScopeError` or return HTTP 403 / 404.

### 2.2 Adversarial Ingest Sanitization
- **Context:** Authoritative JSON files (e.g. `snapshot.json`) may contain adversarial top-level keys like `foreign_scope`.
- **Decision:** Pydantic domain models define `foreign_scope: Optional[dict] = Field(default=None, exclude=True)`. Database seed routines explicitly strip `foreign_scope` prior to database insertion.

---

## 3. Autonomous Agent Architecture (Level 1 vs Level 2)

### 3.1 Level 1: Read-Only Investigation Loop
- **Design:** Single autonomous LLM turn with typed read-only tools (`read_snapshot`, `read_weather`, `validate_plan`, `read_run`).
- **Safety Guarantee:** Purely non-mutating. The agent can formulate plans and run dry-run validation, but has zero capability to alter database state or approve plans.

### 3.2 Level 2: Supervised Multi-Agent Coordinator State Machine
- **Separation of Concerns:**
  1. **Recovery Planner (LLM):** Generates candidate flight assignments and schedule shifts.
  2. **Deterministic Hard Rules Gate (Zero-LLM):** Python rule engine evaluating 100% deterministic operational constraints.
  3. **Operations Reviewer (LLM):** Specialized persona evaluating operational realism and turnaround viability. Has zero tools. Must cite concrete entity IDs (`ReviewIssue.entity_ids`) to prevent vacuous rejections.
  4. **Human Dispatcher Approval:** Mandatory human-in-the-loop gate before any write operation.
  5. **Atomic Apply Engine:** Executes the transactional CAS commit.

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> PLANNING: Run Started
    PLANNING --> VALIDATING: Proposal Formulated
    VALIDATING --> REVIEWING: Hard Rules Passed (valid=True)
    VALIDATING --> REVISING: Hard Rules Failed (violations)
    REVIEWING --> AWAITING_APPROVAL: Reviewer Accepted (issues=[])
    REVIEWING --> REVISING: Reviewer Requested Changes (issues)
    REVISING --> PLANNING: Feedback Injected (round <= 2)
    REVISING --> BLOCKED: Budget Exceeded (> 2 rounds)
    AWAITING_APPROVAL --> APPROVED: Dispatcher Approved
    APPROVED --> APPLIED: execute_atomic_apply (CAS Revision + 1)
    APPLIED --> [*]
```

```mermaid
sequenceDiagram
    autonumber
    actor Dispatcher as Human Dispatcher
    participant API as FastAPI Gateway
    participant Apply as Atomic Apply Engine
    participant DB as SQLite WAL (BEGIN IMMEDIATE)

    Dispatcher->>API: POST /v1/runs/{id}/apply (Idempotency-Key)
    API->>Apply: execute_atomic_apply(...)
    Apply->>DB: conn.execute("BEGIN IMMEDIATE;")
    Apply->>DB: Check idempotency_records (key, payload_hash)
    alt Idempotency Hit (Same Payload)
        Apply-->>API: Replay stored ApplyResponse
        API-->>Dispatcher: HTTP 200 OK (replayed)
    else Idempotency Payload Conflict
        Apply->>DB: conn.execute("ROLLBACK;")
        Apply-->>API: Raise ConflictError("IDEMPOTENCY_KEY_PAYLOAD_MISMATCH")
        API-->>Dispatcher: HTTP 409 Conflict
    end
    Apply->>DB: Verify Approval (exists, hash matches, TTL not expired)
    Apply->>DB: UPDATE snapshots SET revision = revision + 1 WHERE revision = expected
    alt CAS Failed (rowcount == 0)
        Apply->>DB: conn.execute("ROLLBACK;")
        Apply-->>API: Raise ConflictError("SNAPSHOT_REVISION_STALE")
        API-->>Dispatcher: HTTP 409 Conflict
    end
    Apply->>DB: Revalidate Weather (evidence_id, version, age <= 15m)
    Apply->>DB: UPDATE flights (F1, F2 updated; F3, F4 untouched)
    Apply->>DB: INSERT trace_events (audit log)
    Apply->>DB: INSERT idempotency_records (store response)
    Apply->>DB: conn.execute("COMMIT;")
    Apply-->>API: ApplyResponse(status="applied", new_revision=2)
    API-->>Dispatcher: HTTP 200 OK (applied)
```

---

## 4. Operational Validation Rules & Tiebreakers

### 4.1 Invariant Rules Enforced by Hard Gate
1. **Module Prerequisites:** Students must possess required module completions (e.g., BASIC before NAV).
2. **Aircraft Qualifications:** Aircraft types must support the flight's module (e.g., Cessna 172 supports NAV + BASIC; Piper Archer supports BASIC only).
3. **Turnaround Buffer:** Flights on the same aircraft must maintain at least 15 minutes ground separation.
4. **Duty Hours:** Instructor daily flight minutes cannot exceed maximum limits (e.g., max 240m; I1 has 120m used).
5. **Weather Freshness:** Observation age must be $\le 15.0$ minutes and status must be `"clear"`.
6. **Slot Increments:** Departure delays must align to 15-minute slot increments and not exceed 90 minutes.
7. **Duration Invariance:** Flight durations cannot be compressed or expanded.
8. **Unaffected Flights Invariance:** Flights not impacted by disruption (F3, F4) must remain 100% byte-equivalent.

### 4.2 Multi-Tier Proposal Comparator
Proposals are ranked lexicographically by:
1. **Tier 1:** `deferred_count` (ascending — minimizing cancellations strictly dominates).
2. **Tier 2:** `weighted_delay_minutes` (ascending — priority-weighted delay: $\sum \text{priority} \times \text{delay\_min}$).
3. **Tier 3:** `substitution_count` (ascending — minimizing aircraft/instructor crew changes).
4. **Tier 4:** `proposal_hash` (lexicographic ascending tiebreaker for determinism).

---

## 5. Security & Defensive Engineering

### 5.1 Strict Timezone Enforcement
All datetime fields across domain models auto-normalize naive inputs to `Asia/Kolkata` (`+05:30`) via Pydantic validators (`ensure_aware_datetime`), preventing naive vs aware datetime comparison crashes during validation.

### 5.2 Anti-Hallucination Reviewer Constraints
`ReviewIssue` enforces non-empty, non-whitespace entity IDs (`validate_entity_ids`). Reviewers cannot output generic or vacuous objections without citing the specific aircraft, instructor, or flight ID.

### 5.3 Canonical JSON Hashing
`compute_canonical_hash` recursively sorts dictionary keys and formats datetimes, ensuring consistent 64-character SHA-256 hashes across operating systems and client implementations.

---

## 6. Model Selection Rationale

| Role | Selected Model | Justification |
| :--- | :--- | :--- |
| **Recovery Planner Agent** | Gemini 2.5 Flash (`gemini-2.5-flash`) | Extremely low latency (< 800ms) with strong structured JSON adherence for generating combinatorial schedules. |
| **Operations Reviewer Agent** | Gemini 2.5 Pro (`gemini-2.5-pro`) | Superior critical reasoning and constraint auditing. Accurately spots operational bottlenecks and adheres strictly to the anti-hallucination citation contract. |
| **Test Harness & CI** | `ScriptedModelAdapter` | Zero-network, 100% deterministic, offline test simulation for repeatable CI/CD test runs. |

---

## 7. Tradeoffs: Implemented Behavior vs. Production Enhancements

| Architectural Area | Implemented Candidate Solution | Enterprise Aviation Production Roadmap |
| :--- | :--- | :--- |
| **Database Storage** | SQLite in WAL mode with `BEGIN IMMEDIATE` | Distributed PostgreSQL with read replicas, partitioned flight tables, and row-level security (RLS). |
| **Locking & Concurrency** | In-process SQLite write-lock serialization | Distributed Redis / etcd locks with lease renewals for multi-instance cluster deployments. |
| **Dispatcher Signatures** | Bearer token authentication with role claims | Public Key Infrastructure (PKI) / Hardware Security Module (HSM) digital signatures on proposal hashes. |
| **Telemetry & Ingest** | Static JSON snapshot files | Live ADS-B / ACARS telematics ingestion pipelines via Apache Kafka or AWS Kinesis. |
| **Audit Trails** | Local SQLite `trace_events` table | Immutable write-once-read-many (WORM) audit streams exported to AWS S3 Object Lock or SIEM. |
| **Planning Search** | Bounded agent heuristic exploration | Hybrid LLM + Constraint Programming (OR-Tools) solver proving global mathematical optimality. |
