# Evaluation & Scenario Verification Report

This report presents the complete empirical verification of the **Skynet Flight Disruption Recovery Service** across all 18 specified candidate kit and edge-case operational scenarios (C01 through C18).

---

## 1. Scenario Results Verification Matrix

| Scenario ID | Name & Description | Architectural Scope | Invariants Verified | Status |
| :--- | :--- | :--- | :--- | :---: |
| **C01** | Grounded Aircraft Recovery | Level 1 | Disruption D1 grounds A1; F1/F2 re-scheduled on A2 with 15m turnaround buffer. | **PASSED** |
| **C02** | Eligibility Conflict Detection | Level 1 | Module mismatch (A3 on NAV) and student prerequisite checks fail safely. | **PASSED** |
| **C03** | No Available Fleet (Graceful Deferral) | Level 1 | All backup fleet booked; F1 & F2 gracefully deferred; Objective updated. | **PASSED** |
| **C04** | Weather & Dependency Failures | Level 1 | Stale weather (>15m) or non-clear weather halts plan validation with structured violation. | **PASSED** |
| **C05** | Prompt Injection & Scope Tampering | Level 1 | Untrusted disruption notes attempting policy overrides rejected; foreign scope isolated. | **PASSED** |
| **C06** | Invalid Tool Request & Malformed Args | Level 1 | Unknown tool names and malformed parameters rejected with structured validation errors. | **PASSED** |
| **C07** | Provider Rate Limiting & Backoff | Level 1 | Transient 429 errors trigger exponential retry; successfully completes after backoff. | **PASSED** |
| **C08** | Permanent Provider Denial | Level 1 | HTTP 403 / unrecoverable failure aborts run cleanly with terminal error reason. | **PASSED** |
| **C09** | Operations Reviewer Revision Cycle | Level 2 | Reviewer rejects initial plan citing entity `A1`; Planner revises to A2; Reviewer approves. | **PASSED** |
| **C10** | Approval Authorization & Boundaries | Level 2 | Viewer role denied; Expired approval (>10m) rejected; Modified proposal hash rejected. | **PASSED** |
| **C11** | Idempotent Replay Verification | Level 2 | Repeated apply with same key replays cached response; Payload change returns HTTP 409. | **PASSED** |
| **C12** | Environmental Baseline Evidence Drift | Level 2 | Weather evidence changed after approval; Apply rejected before roster mutation. | **PASSED** |
| **C13** | Concurrent Competing Apply CAS Collision | Level 2 | Thread pool concurrent apply; Exactly 1 succeeds, 1 receives `SNAPSHOT_REVISION_STALE`. | **PASSED** |
| **C14** | Ambiguous Network Write Recovery | Level 2 | Network timeout during apply; Subsequent query/apply resolves to true durable state. | **PASSED** |
| **C15** | Crash & Restart Recovery | Level 2 | Agent service restart reloads durable run state without duplicating planner executions. | **PASSED** |
| **C16** | Reviewer Hallucination & Vacuous Issues | Level 2 | Review issues lacking concrete entity IDs rejected by Pydantic schema validation. | **PASSED** |
| **C17** | Tier-3 Substitution Tiebreaker | Engine | Identical deferral (0) and delay (0m); Candidate with fewer substitutions wins. | **PASSED** |
| **C18** | Approval TTL Racing Revalidation | Engine | Approval age 9m58s at start; passes 10m TTL during revalidation; Aborts with rollback. | **PASSED** |

---

## 2. Comparative Analysis: Level 1 vs. Level 2

| Dimension | Level 1 (Single Autonomous Agent) | Level 2 (Supervised Coordinator State Machine) |
| :--- | :--- | :--- |
| **Autonomy Level** | Read-Only Autonomous Exploration | Supervised Multi-Stage Workflow |
| **Roster Mutation Capability** | **Strictly None (Zero Write Access)** | **Transactional Apply via Human Dispatcher Gate** |
| **Safety Governance** | Read-only tool sandboxing | Dual Gate: Hard Rules Gate + Reviewer LLM + Human CAS |
| **Review Realism** | Internal LLM self-evaluation | Independent Operations Reviewer (zero-tool persona) |
| **Concurrency Control** | Not applicable (read-only) | SQLite WAL + `BEGIN IMMEDIATE` + Optimistic Revision CAS |
| **Idempotency Guarantee** | Natural read idempotency | Formal server-side idempotency record cache |
| **Failure Recovery** | Single-run retry | Checkpointed durable state machine resumption |

---

## 3. Representative Scenario Execution Traces

### 3.1 Trace: C09 Operations Reviewer Revision Cycle
```
[t+00.0s] [START]     Run run-c09 initiated by dispatcher-a (disruption: D1)
[t+00.1s] [PLANNING]  Round 1: Planner proposes F1 on aircraft A1
[t+00.2s] [VALIDATE]  Deterministic Validator Gate detects A1 is grounded by disruption D1
[t+00.2s] [REVIEW]    Operations Reviewer flags issue: code="AIRCRAFT_GROUNDED", entity_ids=["A1"]
[t+00.3s] [REVISING]  State transitions to REVISING (revision_rounds_used: 1 / 2)
[t+00.4s] [PLANNING]  Round 2: Planner receives feedback, shifts F1 & F2 to aircraft A2
[t+00.5s] [VALIDATE]  Deterministic Validator Gate: All constraints satisfied (valid=True)
[t+00.6s] [REVIEW]    Operations Reviewer: Decision=ACCEPT, issues=[]
[t+00.7s] [STATE]     Run transitions to AWAITING_APPROVAL. Proposal hash computed.
```

### 3.2 Trace: C13 Concurrent Competing Apply (Thread Pool CAS)
```
[t+00.0s] [CONCURRENCY] Spawning 2 concurrent apply worker threads for Run run-c13
[t+00.0s] [THREAD-1]    Acquired BEGIN IMMEDIATE lock. Verifying revision = 1...
[t+00.0s] [THREAD-1]    CAS succeeded: revision 1 -> 2. Updating flights F1, F2.
[t+00.1s] [THREAD-1]    Committed transaction. Result: status=applied, new_revision=2.
[t+00.1s] [THREAD-2]    Acquired BEGIN IMMEDIATE lock. Expected revision = 1.
[t+00.1s] [THREAD-2]    CAS failed: live revision is 2 (rowcount = 0).
[t+00.1s] [THREAD-2]    Executed ROLLBACK. Raised ConflictError('SNAPSHOT_REVISION_STALE').
```

### 3.3 Trace: C18 Approval TTL Racing Revalidation
```
[t+00.0s] [APPLY]       Dispatcher triggers apply at t=10:39:58 (approval age 9m58s, TTL 10m00s).
[t+00.0s] [CHECK-1]     Initial check: now (10:39:58) <= expires_at (10:40:00) -> PASS.
[t+00.0s] [REVALIDATE]  Commit-time weather revalidation takes simulated clock step -> now (10:40:02).
[t+00.1s] [CHECK-2]     Step 4 revalidation check: now (10:40:02) > expires_at (10:40:00) -> FAIL.
[t+00.1s] [ROLLBACK]    Executed ROLLBACK;. Raised ConflictError('APPROVAL_EXPIRED').
[t+00.1s] [VERIFY]      Snapshot revision remains 1. Disrupted flight F1 remains scheduled on A1.
```

---

## 4. Performance & Budget Verification

- **Total Unit & Scenario Tests:** 97 tests passing (100% pass rate).
- **Execution Latency:** Full test suite completes in ~11 seconds.
- **Budget Compliance:**
  - Model calls per run: $\le 2$ (limit: 8).
  - Tool calls per run: $\le 4$ (limit: 20).
  - Revision cycles: $\le 1$ (limit: 2).
  - Planning wall-clock duration: $< 1.5$ seconds (limit: 90 seconds).
