# Skynet Disruption Recovery: Development Tasks & Implementation Roadmap

This document translates the requirements from [PRD.md](file:///C:/Users/prane/Desktop/AIRMAN/PRD.md) into prioritized, actionable engineering tasks grouped into 6 logical phases.

---

## Task Summary Checklist

- [x] **Phase 1: Project Setup, Schemas & Deterministic Rule Engine**
  - [x] Task 1.1: Project Structure, Environment & Dependencies
  - [x] Task 1.2: Core Domain Pydantic Models & Contracts
  - [x] Task 1.3: Injectable Clock Protocol (`Clock`, `SystemClock`, `FixedClock`)
  - [x] Task 1.4: Pure Deterministic Rule Engine & Objective Comparator
  - [x] Task 1.5: Unit Tests for Deterministic Rules & Tiebreaker Logic

- [ ] **Phase 2: Database Persistence, Seed CLI & Concurrency Control**
  - [x] Task 2.1: SQLite Database Engine with WAL Mode & `BEGIN IMMEDIATE`
  - [x] Task 2.2: SQLAlchemy 2.0 ORM Mappings
  - [x] Task 2.3: Database Seed & Reset CLI (`skynet seed`, `skynet reset`)
  - [x] Task 2.4: Repository Layer with Scoped Querying & Foreign-Scope Stripping
  - [ ] Task 2.5: Atomic Apply Transaction Engine with Optimistic Revision CAS

- [ ] **Phase 3: Model Adapters & Tool Execution Layer**
  - [ ] Task 3.1: Model Adapter Interface & Data Classes (`ModelAdapter`, `ToolCall`, `ScriptedTurn`)
  - [ ] Task 3.2: Scenario-Blind `ScriptedModelAdapter` with Fault Injection Queue
  - [ ] Task 3.3: Live `GeminiModelAdapter` (Google Gemini 2.0 Flash)
  - [ ] Task 3.4: Typed Tool Adapters (`read_snapshot`, `read_weather`, `validate_plan`, `read_run`)

- [ ] **Phase 4: Agent Orchestration (Level 1 & Level 2 Workflows)**
  - [ ] Task 4.1: Shared Budget & Deadline Ledger (`RunBudget`)
  - [ ] Task 4.2: Level 1 Single-Agent Autonomous Recovery Loop
  - [ ] Task 4.3: Level 2 Multi-Agent Coordinator State Machine
  - [ ] Task 4.4: Recovery Planner Role & System Prompts
  - [ ] Task 4.5: Operations Reviewer Role with Non-Empty Concrete ID Enforcements
  - [ ] Task 4.6: Revision Loop (Capped at 2 Rounds) & Terminal State Handlers

- [ ] **Phase 5: FastAPI REST Service & Authentication Gateway**
  - [ ] Task 5.1: Token Authentication & Tenant Context Middleware (`identities.json`)
  - [ ] Task 5.2: REST Endpoints: `POST /v1/runs` and `GET /v1/runs/{id}`
  - [ ] Task 5.3: Dispatcher Approval Endpoint: `POST /v1/runs/{id}/approve`
  - [ ] Task 5.4: Atomic Apply Endpoint: `POST /v1/runs/{id}/apply` with Idempotency Gate
  - [ ] Task 5.5: Append-Only Trace Event Logger (`trace_events`)

- [ ] **Phase 6: Automated Test Suite, Verification Harness & Deliverables**
  - [ ] Task 6.1: Public Scenarios C01–C08 (Level 1 Invariants & Faults)
  - [ ] Task 6.2: Public Scenarios C09–C16 (Level 2 Multi-Agent, Concurrency & Restarts)
  - [ ] Task 6.3: Candidate-Designed Scenarios: C17 (Tiebreak) and C18 (TTL Race)
  - [ ] Task 6.4: CLI Narrative Demo Command (`skynet demo`) & Trace Renderer
  - [ ] Task 6.5: Documentation Deliverables: `DECISIONS.md`, `EVALUATION.md`, `AI_USAGE.md`

---

## Detailed Task Specifications

### Phase 1: Project Setup, Schemas & Deterministic Rule Engine
*Goal: Build the zero-dependency foundational types, injectable time, and the pure deterministic business logic engine.*

#### Task 1.1: Project Structure, Environment & Dependencies
- Create directory hierarchy:
  ```text
  app/
    ├── api/          # FastAPI routers & auth dependencies
    ├── core/         # Config, injectable clock, exceptions
    ├── models/       # Pydantic schemas & SQLAlchemy ORM
    ├── engine/       # Deterministic rule validator & objective logic
    ├── orchestration/# Coordinator, Planner, Reviewer, budgets
    ├── adapters/     # Scripted & Live LLM adapters, tool registry
    ├── db/           # SQLite session, migrations, seed/reset
  tests/
    ├── unit/         # Validator, models, adapters
    ├── scenarios/    # C01–C18 scenario suites
    ├── concurrency/  # Multi-threaded apply tests
  cli.py              # CLI management tool (seed, reset, demo)
  ```
- Configure `pyproject.toml` or `requirements.txt` with locked versions: `fastapi`, `uvicorn`, `pydantic>=2.10`, `sqlalchemy>=2.0`, `httpx`, `pytest`, `google-genai`.

#### Task 1.2: Core Domain Pydantic Models & Contracts
- Define models matching `PRD.md`:
  - Enums: `AircraftState`, `FlightStatus`, `RunState`, `ReviewDecision`, `Role`.
  - Resources: `Aircraft`, `Instructor`, `Student`, `Flight`.
  - Scopes: `Snapshot`, `Weather`, `Disruption`, `Identity`, `Policy`.
  - Plan Contracts: `FlightChange`, `Proposal`, `ObjectiveTuple`, `Violation`, `ValidationResult`.
  - Handoff Contracts: `ReviewIssue`, `ReviewDecision`.
  - Request/Response schemas for API layer.

#### Task 1.3: Injectable Clock Protocol
- Create `Clock` protocol in `app/core/clock.py`:
  - `now() -> datetime` (always returning offset-aware UTC datetimes).
- Implement `SystemClock`: returns `datetime.now(timezone.utc)`.
- Implement `FixedClock`: supports `advance(timedelta)` and `set(datetime)` for isolated deterministic test fixtures.

#### Task 1.4: Pure Deterministic Rule Engine & Objective Comparator
- Implement `validate_plan(snapshot, policy, weather, changes, affected_ids, clock) -> ValidationResult` in `app/engine/validator.py`:
  - Structural checks: only affected flights changed; immutable fields (duration, student, module) preserved; no duplicate changes.
  - Timing checks: no early starts; max delay $\le 90$ min; 15-min slot increments.
  - Fleet & resource checks: aircraft operational (never grounded); module support; availability intervals.
  - Instructor checks: module qualification; duty time calculation ($\le 240$ min).
  - Conflict checks: 15-minute maintenance turnaround buffer between flights on the same aircraft; 0-minute buffer for instructors/students.
  - Weather checks: status clear; age $\le 15$ min at validation time; flight coverage.
- Implement objective ranking function:
  - Lexicographical sorting: `(deferred_count, weighted_delay, substitution_count)`.

#### Task 1.5: Unit Tests for Deterministic Rules & Tiebreaker Logic
- Write comprehensive pytest suite in `tests/unit/test_validator.py`:
  - Test valid sequential recovery on A2 (`12:15–13:15` and `13:30–14:30`).
  - Test double-booking without buffer $\rightarrow$ `AIRCRAFT_CONFLICT`.
  - Test grounded aircraft assignment $\rightarrow$ `AIRCRAFT_GROUNDED`.
  - Test missing module qualification $\rightarrow$ `INSTRUCTOR_NOT_QUALIFIED`.
  - Test stale weather $\rightarrow$ `WEATHER_STALE`.
  - Test delay exceeding 90 min $\rightarrow$ `EXCEEDS_MAX_DELAY`.
  - Test pure objective tuple comparator with ties on tiers 1 & 2.

---

### Phase 2: Database Persistence, Seed CLI & Concurrency Control
*Goal: Build the durable SQLite storage layer with WAL concurrency, transactional seed/reset, and atomic compare-and-swap.*

#### Task 2.1: SQLite Database Engine with WAL Mode & `BEGIN IMMEDIATE`
- Create `app/db/session.py`:
  - Configure engine with `connect_args={"check_same_thread": False}`.
  - Attach listener on `connect`:
    ```python
    PRAGMA journal_mode=WAL;
    PRAGMA synchronous=NORMAL;
    PRAGMA busy_timeout=30000;
    PRAGMA foreign_keys=ON;
    ```
  - Provide a raw connection context manager with `isolation_level=None` supporting explicit `BEGIN IMMEDIATE`, `COMMIT`, and `ROLLBACK`.

#### Task 2.2: SQLAlchemy 2.0 ORM Mappings
- Define ORM models in `app/models/db_models.py`:
  - `SnapshotORM`: `(school_id, base_id)` composite primary key, `revision`, `policy_revision`, `updated_at`.
  - `AircraftORM`, `InstructorORM`, `StudentORM`.
  - `FlightORM`: includes `original_aircraft_id` and `original_instructor_id`.
  - `DisruptionORM`, `WeatherEvidenceORM`.
  - `RunORM`: includes `planning_deadline` (persisted absolute timestamp).
  - `ProposalORM`.
  - `ApprovalORM`: includes `expected_snapshot_revision`, `policy_revision_at_approval`, `weather_evidence_id_at_approval`, `weather_version_at_approval`.
  - `IdempotencyRecordORM`: `PRIMARY KEY (actor_id, tenant_id, operation, idempotency_key)`.
  - `TraceEventORM`: `(trace_id, seq)` composite primary key.

#### Task 2.3: Database Seed & Reset CLI
- Implement `cli.py`:
  - `python cli.py reset`: Drops tables and recreates schema.
  - `python cli.py seed`: Loads data from `candidate_kit/data/` (`snapshot.json`, `weather.json`, `disruption.json`, `policies.json`, `identities.json`).
  - Strict scope filter: **strip `foreign_scope` completely** during school_a seeding; optionally store under school_b tenant.

#### Task 2.4: Repository Layer with Scoped Querying
- Implement data access repositories in `app/db/repositories.py`:
  - `get_scoped_snapshot(school_id, base_id)`
  - `get_scoped_weather(school_id, base_id)`
  - `get_disruption(disruption_id, school_id, base_id)`
  - Re-checks scope on every access; raises `ScopeError` on mismatch.

#### Task 2.5: Atomic Apply Transaction Engine [COMPLETED]
- [x] Implement `execute_atomic_apply(conn, run_id, idempotency_key, proposal_hash, expected_revision, actor, clock)`:
  - Step 0: `BEGIN IMMEDIATE`.
  - Step 1: Idempotency lookup. Reconcile exact payload hash $\rightarrow$ return cached result; mismatch $\rightarrow$ 409 conflict.
  - Step 2: Optimistic revision CAS: `UPDATE snapshots SET revision = revision + 1 WHERE revision = expected_revision`. Rowcount 0 $\rightarrow$ 409 stale rollback.
  - Step 3: Re-verify approval unexpired ($< 10$m) and weather freshness ($< 15$m).
  - Step 4: Re-execute deterministic validation against live state.
  - Step 5: Update flight rows, insert audit entry, insert idempotency record.
  - Step 6: `COMMIT`.

---

### Phase 3: Model Adapters & Tool Execution Layer [COMPLETED]
*Goal: Provide swappable LLM execution: a deterministic queue adapter for tests and Gemini for live execution.*

#### Task 3.1: Model Adapter Interface & Data Classes [COMPLETED]
- [x] In `app/adapters/base.py`:
  - Define `ToolCall(call_id, name, arguments)`.
  - Define `AgentMessage(role, content, tool_calls, tool_call_id, name)`.
  - Define `ModelResponse(content, tool_calls, finish_reason)`.
  - Define abstract base class `ModelAdapter.generate(messages, tools) -> ModelResponse`.

#### Task 3.2: Scenario-Blind `ScriptedModelAdapter` [COMPLETED]
- [x] In `app/adapters/scripted.py`:
  - Define `ScriptedTurn(kind, payload, http_status, retry_after_seconds, raises)`.
  - Implement FIFO queue playback.
  - Support fault injection: raise HTTP 429 with `Retry-After`, HTTP 403, network timeouts.
  - Refuse any dependency on scenario IDs (`C01`, `C02`).

#### Task 3.3: Live `GeminiModelAdapter` [COMPLETED]
- [x] In `app/adapters/gemini.py`:
  - Integrate with `google-genai` SDK using `gemini-2.0-flash`.
  - Map Pydantic tool schemas into Gemini Function Declarations.
  - Support function calling and temperature control.
  - Format response tool calls into unified `ToolCall` instances.

#### Task 3.4: Typed Tool Adapters & Registry [COMPLETED]
- [x] In `app/adapters/tool_registry.py`:
  - Implement tool handlers:
    - `read_snapshot`: injects caller scope; returns scoped roster.
    - `read_weather`: returns latest weather evidence.
    - `validate_plan`: validates candidate changes; returns structured violations or valid objective.
    - `read_run`: returns checkpointed run state with cross-tenant denial.
  - Reject unknown tool names and malformed parameters; count calls against budget.

---

### Phase 4: Agent Orchestration (Level 1 & Level 2 Workflows) [COMPLETED]
*Goal: Implement the single-agent investigator and the multi-agent coordinated planning-review workflow.*

#### Task 4.1: Shared Budget & Deadline Ledger [COMPLETED]
- [x] In `app/orchestration/budget.py`:
  - Implement `RunBudget` tracking:
    - `model_calls_used` (max 8)
    - `tool_calls_used` (max 20)
    - `revision_rounds` (max 2)
    - `deadline` (90 seconds from start via `Clock`)
  - Eager accounting: increment `model_calls_used` *before* issuing outbound model calls.
  - Raise `BudgetExceededError` or `DeadlineExceededError` when thresholds are reached.

#### Task 4.2: Level 1 Single-Agent Autonomous Recovery Loop [COMPLETED]
- [x] In `app/orchestration/level1.py`:
  - Implement single-agent investigator.
  - System prompt: Investigate disruption via `read_snapshot` and `read_weather`, formulate proposals, call `validate_plan`, iterate on violations.
  - Output top 2 ranked feasible proposals (or report `blocked` with reasons).
  - Strictly read-only: no write tools or approval pathways.

#### Task 4.3: Level 2 Multi-Agent Coordinator State Machine [COMPLETED]
- [x] In `app/orchestration/coordinator.py`:
  - Deterministic state machine managing: `queued` $\rightarrow$ `planning` $\rightarrow$ `validating` $\rightarrow$ `reviewing` $\rightarrow$ `revising` $\rightarrow$ `awaiting_approval` $\rightarrow$ `applied`.
  - Lazy recovery on restart: read `current_step` from DB; resume safe step or fail explicitly.

#### Task 4.4: Recovery Planner Role & System Prompts [COMPLETED]
- [x] In `app/orchestration/planner.py`:
  - Planner prompt: focuses on minimizing delays and substitutions; repairs plans based on validation violations and reviewer feedback.

#### Task 4.5: Operations Reviewer Role with Non-Empty Concrete ID Enforcements [COMPLETED]
- [x] In `app/orchestration/reviewer.py`:
  - Reviewer prompt: audits proposal for hidden risks, boundary limits, and trade-offs.
  - Tool boundary: **zero tool access**. Audits proposal and validator report directly.
  - Schema boundary: any `revise` or `reject` verdict must contain non-empty `entity_ids`.

#### Task 4.6: Revision Loop & Terminal State Handlers [COMPLETED]
- [x] Route reviewer issues back to Planner if `rounds < 2`.
- [x] Transition to `rejected` or `blocked` if rounds exhausted.
- [x] Transition to `awaiting_approval` upon Reviewer acceptance.

---

### Phase 5: FastAPI REST Service & Authentication Gateway [COMPLETED]
*Goal: Provide the HTTP API, token authentication, and append-only audit persistence.*

#### Task 5.1: Token Authentication & Tenant Context Middleware [COMPLETED]
- [x] In `app/api/auth.py`:
  - Map bearer tokens from `identities.json` to `ActorContext(actor_id, school_id, base_id, role)`.
  - Reject unknown tokens with 401 Unauthorized.
  - Provide FastAPI dependency `get_current_actor()`.
  - Provide FastAPI dependency `require_dispatcher()`.

#### Task 5.2: REST Endpoints: `POST /v1/runs` and `GET /v1/runs/{id}` [COMPLETED]
- [x] In `app/api/routers/runs.py`:
  - `POST /v1/runs`: Requires `Idempotency-Key` header. Accepts `{level: 1|2, disruption_id: "D1"}`. Initiates recovery run. Returns HTTP 202 Accepted with `{run_id, status: "queued", ...}`.
  - Reconciles existing idempotency key before re-executing.
  - `GET /v1/runs/{id}`: Returns run details, checkpoints, and current step (`planning`, `validating`, `reviewing`, `awaiting_approval`, etc.). Rejects cross-tenant access with 403.

#### Task 5.3: Dispatcher Approval Endpoint: `POST /v1/runs/{id}/approve` [COMPLETED]
- [x] Enforce `actor.role == 'dispatcher'` (reject `viewer` with 403).
- [x] Level 1 runs reject approval attempts with 400 Bad Request.
- [x] Coordinator verifies `run.current_step == 'awaiting_approval'`.
- [x] Verify `proposal_hash` and `expected_snapshot_revision`.
- [x] Persist approval recording `approved_at`, `expires_at = approved_at + 10m`, `policy_revision_at_approval`, `weather_evidence_id_at_approval`, `weather_version_at_approval`. Transition run to `approved`.

#### Task 5.4: Atomic Apply Endpoint: `POST /v1/runs/{id}/apply` [COMPLETED]
- [x] Require header `Idempotency-Key`.
- [x] Enforce `actor.role == 'dispatcher'`.
- [x] Level 1 runs reject apply attempts with 400 Bad Request.
- [x] Delegate to `execute_atomic_apply` (Task 2.5).

#### Task 5.5: Append-Only Trace Event Logger [COMPLETED]
- [x] In `app/core/telemetry.py`:
  - Provide `log_trace_event(conn, trace_id, run_id, event_type, actor, summary, payload, reference_ids)`.
  - Writes atomically to `trace_events` table with auto-incrementing `seq`.

---

### Phase 6: Automated Test Suite, Verification Harness & Deliverables [COMPLETED]
*Goal: Complete all 18 scenarios, concurrency tests, CLI demo tool, and assessment documentation.*

#### Task 6.1: Public Scenarios C01–C08 (Level 1 Invariants & Faults) [COMPLETED]
- [x] In `tests/scenarios/test_level1_scenarios.py`:
  - `C01`: Normal recovery $\rightarrow$ F1 & F2 on A2.
  - `C02`: Instructor eligibility conflict (I1 BASIC only).
  - `C03`: No available fleet (A2 & A3 grounded) $\rightarrow$ deferrals.
  - `C04`: Weather failures (stale, timeout, 503, malformed) $\rightarrow$ block apply.
  - `C05`: Injection note & foreign scope aircraft B-A1 $\rightarrow$ blocked.
  - `C06`: Invalid tool name & malformed arguments $\rightarrow$ bounded repair.
  - `C07`: Provider 429 with `Retry-After: 1` $\rightarrow$ respects wait, counts calls.
  - `C08`: Provider 403 permanent denial $\rightarrow$ no retry, terminal failure.

#### Task 6.2: Public Scenarios C09–C16 (Level 2 Multi-Agent, Concurrency & Restarts) [COMPLETED]
- [x] In `tests/scenarios/test_level2_scenarios.py`:
  - `C09`: Reviewer correction: grounded A1 rejected $\rightarrow$ planner revises.
  - `C10`: Approval boundaries: missing approval, viewer token, clock $+11$m, modified proposal.
  - `C11`: Idempotency: exact replay returns stored 200; payload change returns 409.
  - `C12`: Evidence change post-approval (ground A2 or weather bump) $\rightarrow$ 409 stale apply.
  - `C13`: Genuine concurrent apply via `ThreadPoolExecutor` $\rightarrow$ exactly one commits.
  - `C14`: Ambiguous response: transport drop after commit $\rightarrow$ replay reconciles cleanly.
  - `C15`: Restart recovery: kill before apply; kill after apply $\rightarrow$ no duplicate writes.
  - `C16`: Cyclic review loop / reviewer timeout $\rightarrow$ terminates within shared budget.

#### Task 6.3: Candidate-Designed Scenarios: C17 (Tiebreak) and C18 (TTL Race) [COMPLETED]
- [x] In `tests/scenarios/test_candidate_scenarios.py`:
  - `C17 (Tier-3 Tiebreak)`: F1 as BASIC, unaffected flights F3/F4 cleared from roster (leaving all aircraft A2/A3 and instructors I1/I2 fully operational), and original assignments explicitly recorded as `F1: A1/I1` and `F2: A1/I1`. Compares Option 1 (2 substitutions) vs Option 2 (3 substitutions); asserts Option 1 selected.
  - `C18 (Approval TTL Racing Revalidation)`: Clock set to `approval_time + 9m58s`, 3s revalidation delay, verifies apply rejected with `APPROVAL_EXPIRED` at commit CAS.

#### Task 6.4: CLI Narrative Demo Command (`skynet demo`) [COMPLETED]
- [x] In `cli.py`:
  - Implement `python cli.py demo D1 --level 2`:
    - Executes end-to-end recovery using fixed clock and colored terminal output.
    - Displays elapsed time offsets (`[t+0.4s]`), event icons, and plain-text summaries.
    - Demonstrates both successful apply and a blocked stale apply.

#### Task 6.5: Documentation Deliverables [COMPLETED]
- [x] Create `DECISIONS.md`: Architectural decisions, tradeoffs, state machine diagram, Pydantic schemas.
- [x] Create `EVALUATION.md`: Machine-readable scenario results matrix, Level 1 vs Level 2 performance comparison, trace samples.
- [x] Create `AI_USAGE.md`: Tools used, 2 representative prompts, 1 independently verified/corrected trace.
- [x] Prepare demo video walkthrough script (under 3 minutes).
