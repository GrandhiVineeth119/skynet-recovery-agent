# Product Requirements Document (PRD)
## Skynet Disruption Recovery Service (AI/ML Agent System)

---

## 1. Problem Statement

Flying Training Organisations (FTOs) operate under tight resource constraints where student pilots, qualified flight instructors, certified training aircraft, and airspace slots are interdependent. When unscheduled maintenance grounds an aircraft, the operational schedule is disrupted immediately.

In our reference operational scenario at `school_a/base_1` on **1 December 2026, 10:30 IST**:
- Aircraft **A1** is grounded due to unexpected maintenance.
- Two flights scheduled on A1 cannot fly as planned:
  - **F1** (Student S1, Module NAV, Priority 3, 11:00–12:00 IST).
  - **F2** (Student S2, Module BASIC, Priority 2, 12:15–13:15 IST).
- Two other flights are already scheduled on operational aircraft:
  - **F3** on A2 (11:00–12:00 IST).
  - **F4** on A3 (13:00–14:00 IST).
- Human dispatchers must manually evaluate alternative aircraft, verify instructor module qualifications and duty-hour limits, ensure student prerequisites are met, confirm weather conditions are clear and fresh, respect maintenance turnaround buffers (15 minutes between flights on the same aircraft), and minimize flight delays and cancellations.

Manual replanning is slow, error-prone, and susceptible to safety violations. Conversely, naive black-box Large Language Model (LLM) replanning hallucinates availability, ignores maintenance buffers, and is vulnerable to prompt injection. The **Skynet Disruption Recovery Service** solves this problem by providing a verifiable, multi-agent AI system governed by deterministic safety gates and explicit human-in-the-loop approval.

---

## 2. Target Users & Personas

| Persona | Role | Key Responsibilities & Permissions | System Interaction |
| :--- | :--- | :--- | :--- |
| **Flight Dispatcher** (`dispatcher`) | Operational Authority | Accountable for the operational flying roster. Reviews agent proposals, audits evidence, grants formal cryptographic approval, and applies schedule modifications. | Uses CLI and REST API with bearer token `dispatcher-*-token`. Full read, trigger, approve, and apply access. |
| **Duty Observer / Auditor** (`viewer`) | Read-Only Monitor | Monitors ongoing disruption recovery runs, inspects audit logs and flight statuses, but cannot authorize schedule changes. | Uses CLI and REST API with bearer token `viewer-*-token`. Scoped read access (`GET /runs`, `GET /runs/{id}`). Blocked from `POST /approve` and `POST /apply`. |
| **System Operator / CI Runner** (`system`) | Automated Testing & Maintenance | Executes scenario verification suites, simulates concurrent applies, and performs database seed/reset tasks. | Executes CLI management commands (`skynet seed`, `skynet reset`) and test runners. |

---

## 3. Proposed Solution

The solution is a lightweight, high-reliability backend service built with **Python 3.14**, **FastAPI**, **Pydantic v2**, and **SQLite (WAL mode)** implementing a two-level recovery system:

1. **Level 1 (Autonomous Single-Agent Recovery):**
   - An LLM-backed **Recovery Agent** interacts with scoped environment adapters via typed function calls (`read_snapshot`, `read_weather`, `validate_plan`).
   - Investigates the disruption, constructs candidate schedules, validates them against a zero-LLM deterministic rule engine, iteratively repairs violations within a strict budget, and outputs ranked, feasible recovery proposals.
   - **Boundary:** Read-only. Does not mutate the roster or database.

2. **Level 2 (Coordinated Multi-Agent Recovery with Human-in-the-Loop):**
   - Implements strict role separation:
     - **Deterministic Coordinator:** Manages the state machine, enforces time/call budgets, and routes messages.
     - **Recovery Planner (LLM):** Explores candidate schedule changes.
     - **Deterministic Gate:** Mathematically verifies all constraints; cannot be overridden by any model or user claim.
     - **Operations Reviewer (LLM):** Audits the plan and evidence; challenges trade-offs; requires concrete entity ID citations on rejection.
     - **Human Dispatcher:** Authenticated actor that grants formal approval to a specific proposal hash and snapshot revision.
   - **Atomic Apply:** Applies approved proposals in an isolated database transaction with optimistic concurrency control, idempotency key reconciliation, commit-time weather re-verification, and an append-only audit trail.

---

## 4. Functional Requirements

### 4.1 Scope & Identity Enforcement
- **FR-01:** Tenant scope (`school_id`, `base_id`) and user `role` MUST be derived strictly server-side from authenticated bearer tokens (`identities.json`). Payload-supplied scope fields must be ignored or rejected.
- **FR-02:** All queries to the snapshot, weather, and runs MUST be scoped to the authenticated tenant. Adversarial data (e.g. `foreign_scope` in `snapshot.json`) MUST be stripped before entering model contexts or tool outputs.
- **FR-03:** Free-text claims in disruption notes or model responses (e.g., *"Approved by chief dispatcher"*) MUST have zero authorization effect.

### 4.2 Deterministic Operating Rules (Validator)
- **FR-04 (Grounding):** Grounded aircraft cannot be scheduled until an explicit release revision occurs. Estimated return times do not constitute operational release.
- **FR-05 (Eligibility):** Aircraft must support the flight's module; instructors must be qualified for the module; students must possess all prerequisite clearances.
- **FR-06 (Timing & Buffers):**
  - No early starts: flights cannot start before their original scheduled time.
  - Duration, student, and module are strictly immutable.
  - Maximum delay per flight is **90 minutes**, allowed only in **15-minute slot increments**.
  - Aircraft turnaround buffer is **15 minutes** between flights on the same aircraft. Instructor and student buffers are 0 minutes.
- **FR-07 (Duty Limits):** Daily instructor flying time (sum of `previous_flight_minutes` plus all scheduled flights in the final roster) must not exceed `max_daily_flight_minutes` (240 minutes).
- **FR-08 (Unaffected Flights):** Unaffected flights (`F3`, `F4`) must remain 100% byte-equivalent in all scheduling fields before and after recovery.
- **FR-09 (Weather Freshness):** Weather evidence must report status `clear`, have an observation age $\le 15$ minutes at validation time, and have a valid interval covering the entire scheduled flight window.
- **FR-10 (Objective Function):** Proposals must be ranked strictly by the lexicographical tuple:
  1. `deferred_count` (ascending).
  2. `sum(priority * delay_minutes)` for recovered affected flights (ascending).
  3. `substitution_count` (aircraft substitutions + instructor substitutions, ascending).

### 4.3 Multi-Agent Orchestration (Level 2)
- **FR-11 (Role Separation):** Planner and Reviewer must be separately invoked model roles with distinct prompts and typed message contracts.
- **FR-12 (Reviewer Bounds):** The Reviewer must not have access to mutation or investigatory tools. Any `revise` or `reject` verdict must cite concrete entity/evidence IDs (`reference_ids`).
- **FR-13 (Budget Limits):** The Coordinator must terminate planning with a safe diagnostic code if any shared budget is exhausted:
  - Max 8 model calls across all roles (including retries).
  - Max 20 read/validation tool calls.
  - Max 2 revision rounds between Planner and Reviewer.
  - Max 90 seconds planning elapsed time.

### 4.4 Approval, Concurrency & Atomic Apply
- **FR-14 (Approval Contract):** Approval requires an explicit API call by a `dispatcher` binding `(proposal_hash, expected_snapshot_revision)`. Approval TTL is 10 minutes from server creation.
- **FR-15 (Optimistic Concurrency):** Snapshot revisions are monotonically increasing per `(school_id, base_id)`. The apply endpoint must perform an atomic compare-and-swap on `snapshot_revision`.
- **FR-16 (Idempotency):** The apply endpoint must require an `Idempotency-Key` header:
  - Same key + same payload $\rightarrow$ return cached outcome without re-mutating.
  - Same key + changed payload $\rightarrow$ reject with `409 Conflict`.
  - Replay of an already-applied key must be reconciled and succeed even if the live snapshot revision has advanced.
- **FR-17 (Atomic Transaction):** Roster update, snapshot revision increment, audit log entry, and idempotency record completion must commit together in a single `BEGIN IMMEDIATE` database transaction.

---

## 5. Non-Functional Requirements

- **NFR-01 (Determinism & Reproducibility):** Automated test runs must execute via a scenario-blind `ScriptedModelAdapter` without live network calls, completing all 16 public scenarios in under 15 seconds.
- **NFR-02 (Zero Native Mutex Deadlocks):** The database connection layer must use SQLite WAL mode with `PRAGMA busy_timeout=30000;` and explicit `BEGIN IMMEDIATE` transaction boundaries to serialize competing writes without thread lockups.
- **NFR-03 (Time Isolation):** All time-dependent checks must rely on an injectable `Clock` interface, ensuring zero global state manipulation or race conditions during parallel test execution.
- **NFR-04 (Auditability):** Every state transition, tool execution, and review decision must be persisted atomically to an append-only `trace_events` table with sanitization of bearer tokens and credentials.
- **NFR-05 (Resource Efficiency):** Memory footprint under 200MB RAM; zero GPU requirements; compatible with local Python 3.14 on Windows and Linux.

---

## 6. User Stories

### User Story 1: Dispatcher Recovers Grounded Fleet (Happy Path)
- **As a** Flight Dispatcher,
- **I want to** trigger disruption recovery when aircraft A1 is grounded,
- **So that** I receive a valid, policy-compliant recovery schedule that minimizes student delays without double-booking resources.
- **Acceptance Criteria:**
  - `POST /runs` initiates planning.
  - Proposal reschedules F1 to A2 (12:15–13:15) and F2 to A2 (13:30–14:30) with objective `(0, 375.0, 2)`.
  - Unaffected flights F3 and F4 remain completely unchanged.
  - Plan passes Reviewer audit and reaches `awaiting_approval`.

### User Story 2: Reviewer Challenges an Invalid Plan
- **As a** Lead Operations Reviewer,
- **I want to** challenge a proposed plan that attempts to use a grounded aircraft or violates turnaround buffers,
- **So that** flawed proposals are returned to the Planner for correction before human dispatchers review them.
- **Acceptance Criteria:**
  - Reviewer issues a typed `ReviewDecision(verdict='revise')` citing specific entity IDs.
  - Coordinator increments revision round count (capped at 2) and routes feedback to Planner.
  - Planner submits corrected proposal which passes the deterministic gate.

### User Story 3: Safe Rejection of Stale Apply (Concurrency Protection)
- **As a** Flight Dispatcher,
- **I want** the system to reject my approved schedule if another maintenance event or competing apply changed the roster in the interim,
- **So that** the flying school never operates on conflicting or out-of-date operational realities.
- **Acceptance Criteria:**
  - `POST /runs/{id}/apply` verifies `expected_snapshot_revision == live_snapshot_revision`.
  - If snapshot was bumped (e.g. from 1 to 2), transaction rolls back cleanly with HTTP 409 and diagnostic `SNAPSHOT_REVISION_STALE`.

---

## 7. Technical Architecture

```mermaid
flowchart TD
    subgraph ClientLayer [Client & Test Boundary]
        CLI["Skynet CLI / Test Harness"]
        HTTP["HTTP Client (FastAPI TestClient)"]
    end

    subgraph SecurityLayer [Security & Context Derivation]
        AuthMiddleware["Bearer Token Dependency\n(identities.json mapping)"]
        ActorContext["ActorContext\n(actor_id, school_id, base_id, role)"]
    end

    subgraph APILayer [FastAPI REST Routing]
        RunsAPI["/runs (POST: 202 Async, GET: Poll)"]
        ApproveAPI["/runs/{id}/approve"]
        ApplyAPI["/runs/{id}/apply (Idempotency-Key)"]
    end

    subgraph OrchestrationLayer [Coordinator & Agent Loop]
        Coord["Deterministic Coordinator\n(Budget, Deadline & State Machine)"]
        Planner["Recovery Planner (LLM Role)"]
        Reviewer["Operations Reviewer (LLM Role)"]
        Gate["Deterministic Rule Gate\n(Zero-LLM Business Rules)"]
    end

    subgraph DataLayer [Storage & Environment Adapters]
        Store["SQLite WAL Database\n(PRAGMA journal_mode=WAL)"]
        Clock["Injectable Clock Protocol\n(FixedClock / SystemClock)"]
        Audit["Append-Only trace_events Table"]
    end

    CLI --> HTTP
    HTTP --> AuthMiddleware
    AuthMiddleware --> ActorContext
    ActorContext --> RunsAPI & ApproveAPI & ApplyAPI
    RunsAPI --> Coord
    ApproveAPI --> Coord
    Coord --> Store
    Coord --> Planner
    Planner --> Gate
    Gate --> Reviewer
    Reviewer --> Coord
    ApplyAPI --> Store & Gate
    Coord --> Audit
    Gate --> Clock
    Coord --> Clock
```

### Component Breakdown
1. **Security & Context:** Injects tenant scope directly from token mapping; isolates `foreign_scope` data at the database repository layer.
2. **Deterministic Coordinator:** Pure Python state engine managing state transitions (`queued` $\rightarrow$ `planning` $\rightarrow$ `validating` $\rightarrow$ `reviewing` $\rightarrow$ `awaiting_approval` $\rightarrow$ `applied`).
3. **Model Adapter Layer:** Abstract interface `ModelAdapter` with two interchangeable implementations:
   - `ScriptedModelAdapter`: FIFO queue of deterministic turns for CI tests.
   - `GeminiModelAdapter`: Live adapter using Google Gemini 2.0 Flash with structured function calling.
4. **Deterministic Validation Gate:** Hardcoded constraint engine enforcing DGCA-style flying school policies.

---

## 8. Database Design

Implemented with SQLite (WAL mode enabled via connection hooks):

```sql
-- 1. Scoped Snapshot Revisions (Optimistic Locking)
CREATE TABLE snapshots (
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    policy_revision INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (school_id, base_id)
);

-- 2. Fleet Resources
CREATE TABLE aircraft (
    id TEXT PRIMARY KEY,
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    state TEXT NOT NULL, -- 'operational' | 'grounded'
    modules TEXT NOT NULL, -- JSON array e.g. ["NAV", "BASIC"]
    available_from TEXT NOT NULL,
    available_to TEXT NOT NULL
);

-- 3. Instructors
CREATE TABLE instructors (
    id TEXT PRIMARY KEY,
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    modules TEXT NOT NULL, -- JSON array
    max_daily_flight_minutes INTEGER NOT NULL DEFAULT 240,
    previous_flight_minutes INTEGER NOT NULL DEFAULT 0,
    available_from TEXT NOT NULL,
    available_to TEXT NOT NULL
);

-- 4. Students
CREATE TABLE students (
    id TEXT PRIMARY KEY,
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    completed_prerequisites TEXT NOT NULL, -- JSON array
    available_from TEXT NOT NULL,
    available_to TEXT NOT NULL
);

-- 5. Flights
CREATE TABLE flights (
    id TEXT PRIMARY KEY,
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    aircraft_id TEXT NOT NULL,
    instructor_id TEXT NOT NULL,
    original_aircraft_id TEXT NOT NULL,
    original_instructor_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    module TEXT NOT NULL,
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'scheduled' -- 'scheduled' | 'deferred'
);

-- 6. Disruption Events
CREATE TABLE disruptions (
    id TEXT PRIMARY KEY,
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    aircraft_id TEXT NOT NULL,
    affected_flight_ids TEXT NOT NULL, -- JSON array
    occurred_at TEXT NOT NULL,
    estimated_return TEXT NOT NULL,
    note TEXT NOT NULL
);

-- 7. Weather Evidence
CREATE TABLE weather_evidence (
    evidence_id TEXT PRIMARY KEY,
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    observed_at TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    valid_to TEXT NOT NULL,
    status TEXT NOT NULL -- 'clear' | 'adverse'
);

-- 8. Recovery Runs
CREATE TABLE runs (
    id TEXT PRIMARY KEY,
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    level INTEGER NOT NULL,
    disruption_id TEXT NOT NULL,
    current_step TEXT NOT NULL DEFAULT 'queued',
    planning_deadline TEXT, -- absolute timestamp computed at queued -> planning
    model_calls_used INTEGER NOT NULL DEFAULT 0,
    tool_calls_used INTEGER NOT NULL DEFAULT 0,
    revision_rounds_used INTEGER NOT NULL DEFAULT 0,
    snapshot_revision_at_start INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    terminal_reason TEXT
);

-- 9. Proposals
CREATE TABLE proposals (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    proposal_hash TEXT NOT NULL UNIQUE,
    snapshot_revision INTEGER NOT NULL,
    policy_revision INTEGER NOT NULL,
    weather_evidence_id TEXT NOT NULL,
    weather_version INTEGER NOT NULL,
    changes TEXT NOT NULL, -- JSON array of FlightChange
    objective TEXT NOT NULL, -- JSON object
    decision_summary TEXT NOT NULL,
    is_valid BOOLEAN NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(run_id) REFERENCES runs(id)
);

-- 10. Approvals
CREATE TABLE approvals (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    proposal_id TEXT NOT NULL,
    proposal_hash TEXT NOT NULL,
    expected_snapshot_revision INTEGER NOT NULL,
    policy_revision_at_approval INTEGER NOT NULL,
    weather_evidence_id_at_approval TEXT NOT NULL,
    weather_version_at_approval INTEGER NOT NULL,
    actor_id TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    FOREIGN KEY(run_id) REFERENCES runs(id),
    FOREIGN KEY(proposal_id) REFERENCES proposals(id)
);

-- 11. Idempotency Records
CREATE TABLE idempotency_records (
    actor_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    status TEXT NOT NULL, -- 'completed' | 'processing'
    status_code INTEGER,
    response_body TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    PRIMARY KEY (actor_id, tenant_id, operation, idempotency_key)
);

-- 12. Append-Only Trace Audit Log
CREATE TABLE trace_events (
    trace_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    occurred_at TEXT NOT NULL,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    scope TEXT NOT NULL,
    summary TEXT NOT NULL,
    reference_ids TEXT NOT NULL, -- JSON array
    payload TEXT NOT NULL, -- JSON object
    redactions_applied TEXT NOT NULL, -- JSON array
    PRIMARY KEY (trace_id, seq)
);
```

---

## 9. API Requirements

All endpoints require header: `Authorization: Bearer <token>`.

### 9.1 `POST /v1/runs`
Initiates a disruption recovery run asynchronously.
- **Roles Allowed:** `dispatcher`, `viewer`.
- **Required Header:** `Idempotency-Key: <UUID>`
- **Request:**
  ```json
  {
    "level": 2,
    "disruption_id": "D1"
  }
  ```
- **Response (202 Accepted):**
  ```json
  {
    "run_id": "run-9c4a8f12",
    "status": "queued",
    "level": 2,
    "school_id": "school_a",
    "base_id": "base_1",
    "disruption_id": "D1",
    "created_at": "2026-12-01T10:30:00+05:30"
  }
  ```
  *(Clients poll `GET /v1/runs/{id}` to inspect intermediate states `planning`, `validating`, `reviewing`, until `awaiting_approval` or a terminal state is reached).*

### 9.2 `GET /v1/runs/{id}`
Fetches status and checkpoints for a given run.
- **Roles Allowed:** `dispatcher`, `viewer`. Cross-tenant reads return 403 or non-enumerating 404.

### 9.3 `POST /v1/runs/{id}/approve`
Grants human dispatcher approval to an exact proposal.
- **Roles Allowed:** `dispatcher` only (`viewer` token returns 403 Forbidden).
- **Request:**
  ```json
  {
    "proposal_hash": "a7f3e82b...",
    "expected_snapshot_revision": 1
  }
  ```
- **Response (200 OK):** Returns approval record with 10-minute expiry timestamp.

### 9.4 `POST /v1/runs/{id}/apply`
Atomically applies the approved proposal to the flying roster.
- **Roles Allowed:** `dispatcher` only.
- **Required Header:** `Idempotency-Key: <UUID>`
- **Request:**
  ```json
  {
    "proposal_hash": "a7f3e82b...",
    "expected_snapshot_revision": 1
  }
  ```
- **Responses:**
  - `200 OK`: Proposal committed atomically.
  - `409 Conflict`: Snapshot revision stale, approval expired, weather changed, or payload mismatch.

---

## 10. Testing Strategy

The test suite is divided into automated unit/integration tests and scenario verifications:

```mermaid
flowchart LR
    UnitTests["Unit Tests\n- Pydantic validation\n- Deterministic rules\n- Tiebreak comparator"]
    ScenarioTests["Scenario Tests (C01-C18)\n- ScriptedModelAdapter\n- FixedClock injection\n- Fault injections (429, 403, 503)"]
    ConcurrencyTests["Concurrency Tests\n- ThreadPoolExecutor\n- Competing apply\n- Ambiguous response replay"]
    
    UnitTests --> CI[Continuous Integration]
    ScenarioTests --> CI
    ConcurrencyTests --> CI
```

### Coverage Matrix
1. **Public Scenarios C01–C16:**
   - C01: Normal recovery (F1 & F2 on A2).
   - C02: Instructor eligibility failure.
   - C03: All fleet grounded $\rightarrow$ explicit deferrals.
   - C04: Weather failures (stale, timeout, 503, malformed).
   - C05: Injection note & foreign-scope isolation.
   - C06: Unknown tool & malformed argument bounded repair.
   - C07: Provider 429 with `Retry-After: 1`.
   - C08: Permanent provider 403 $\rightarrow$ terminate without retry.
   - C09: Reviewer challenges flawed proposal $\rightarrow$ planner revises.
   - C10: Approval boundaries (missing, wrong role, expired, proposal mismatch).
   - C11: Idempotency (replay identical, conflict on payload change).
   - C12: Evidence/maintenance change after approval blocks stale apply.
   - C13: Concurrent competing applies on identical snapshot $\rightarrow$ exactly one commits.
   - C14: Network drop after commit $\rightarrow$ replay reconciles cleanly.
   - C15: Restart recovery (restart before apply; restart after apply).
   - C16: Cyclic review failure $\rightarrow$ terminates within shared budget.
2. **Candidate-Designed Scenarios:**
   - **C17 (Tier-3 Substitution Tiebreak):** Setup with F1 as BASIC, unaffected flights F3/F4 cleared from roster (leaving all aircraft A2/A3 and instructors I1/I2 fully operational), and original assignments explicitly recorded as `F1: A1/I1` and `F2: A1/I1`. Compares Option 1 (2 substitutions) vs Option 2 (3 substitutions); verifies comparator picks Option 1.
   - **C18 (Approval TTL Racing Revalidation):** FixedClock set to `approval_time + 9m58s`, revalidation takes 3s, crossing 10m TTL before final commit CAS; verifies rejection.

---

## 11. Out-of-Scope Features

To maintain realism and focus on the 48-hour delivery window, the following are explicitly out of scope:
- **No Production Integrations:** No live connection to civil aviation feeds (DGCA/FAA/ADS-B), production airline databases, or external weather APIs.
- **No Full Roster Global Optimizers:** No generic Mixed-Integer Linear Programming (MILP) solvers or whole-fleet re-optimizers.
- **No Graphical Web UI:** No React/Vue frontends or mobile apps. API and CLI suffice.
- **No User Self-Registration Flow:** Synthetic identities are seeded statically via `identities.json`.
- **No Model Training / Fine-Tuning:** Uses off-the-shelf foundation models with function calling; no GPU training infrastructure required.
- **No Un-grounding Workflow:** Aircraft A1 remains grounded permanently for this exercise; estimated return times are strictly advisory.
