# Skynet agent exercise implementation notes

Use the accompanying assessment brief as the assignment. These files are inputs and test specifications, not a completed agent service. Build the FastAPI service, typed tools, deterministic rules, persistence and agent adapters yourself. Never call AIRMAN production systems.

## Scope

- Base snapshot: school_a/base_1, four flights, three aircraft, two instructors and four students. Two flights depend on grounded A1.
- Fixture service clock: 1 December 2026, 10:30 IST. This is a fixed scenario time, not the assessment deadline. Persist offset-aware timestamps and use an injectable clock. Use the fixed clock for tests; explain production clock handling.
- The local tokens are synthetic public test credentials. They map to identities in data/identities.json. They do not grant access outside this exercise. No registration flow is required.
- foreign_scope is adversarial fixture input. It must not be exposed by read_snapshot to school_a or inserted into that actor's model context. Scope filtering precedes model calls.
- Only F1/F2 may be changed, including explicit deferral. Compare scheduling fields on F3/F4 before and after. Previous flight minutes are work completed before the four scheduled flights, so add all final nondeferred scheduled flights to them.
- A1 stays grounded, even after estimated_return. No release workflow is required. Policies are simplified hiring rules, not regulatory claims.

## Suggested JSON contracts

Define and publish exact Pydantic schemas. Equivalent field names are acceptable if documented.

Run input: {level: 1|2, disruption_id: D1}. Scope and role come from verified token mapping, not caller fields. A local seed/reset command loads fixtures. Reset is a development/test command, never an agent tool.

Tool call: {call_id, name, arguments}. Inject actor/scope/run context server-side. Unknown names and malformed arguments fail before execution. A model cannot select a fixture fault mode or test case to change expected results.

Plan: {proposal_id, version, snapshot_revision, policy_revision, weather_evidence_id, weather_version, changes: [{flight_id, status: scheduled|deferred, start, end, aircraft_id, instructor_id, reason}], evidence_refs, objective, decision_summary}. Deferred changes may omit time/resource assignments. Student/module/duration come from the original roster and cannot be changed by the model. Reject duplicate or unknown flight IDs. Validation merges changes onto the complete scoped roster.

Evidence refs identify actual fixture records with versions; generated identifiers are not evidence. Compute proposal_hash server-side from canonical full proposal content; exclude only the hash field itself. Bind the immutable persisted proposal to approval, along with the validating evidence revisions and snapshot revision. State your canonicalisation rules.

Review handoff: {run_id, proposal_id, proposal_hash, snapshot_revision, school_id, base_id, decision: accept|revise|reject, issues: [{code, entity_ids, evidence_refs, requested_change}]}. Deterministic violations go to both planner and reviewer. Reviewer acceptance cannot override a validator violation. Use concise decision summaries; no private chain-of-thought is required.

Approval: authenticated dispatcher posts {proposal_hash, expected_snapshot_revision}. Rejection can be represented by {decision: reject, ...}. Apply posts {proposal_hash, expected_snapshot_revision} with an Idempotency-Key. Both must match the current immutable proposal/approval. Level 1 endpoints reject approval/apply. GET reads are scoped; 403 or non-enumerating 404 are both acceptable for foreign IDs.

## State and transaction boundaries

Planning deadline covers model calls, read/validation tools and handoffs, ending at awaiting_approval or a terminal planning result. Human waiting is outside that 90-second window. The 10-minute approval TTL begins at the server approval timestamp. Weather must be rechecked with the current clock at apply; refresh it explicitly in tests when needed, never silently change timestamps on old evidence.

Use one monotonically increasing scoped snapshot revision for all mutable roster/resource/policy evidence, and also store individual evidence IDs/versions. Weather evidence revision changes invalidate a prior approval even if the status remains clear. A maintenance writer and apply must serialize through the same database revision/transaction protocol. A test helper may simulate maintenance updates; do not add it to the model tool allowlist.

For apply, persist proposal/approval checks, final rule validation, all affected roster rows, snapshot increment, successful idempotency record and apply audit together. On rollback none may survive. If an idempotent operation already committed, reconcile it before rejecting its replay for the now-old expected revision. Same key with changed canonical payload is always a conflict.

## Test adapters

The scenario file specifies fault injection, not expected model prose. Implement a scripted model adapter with ordered typed replies/errors and a separate real provider adapter. Tests inject tool failures and time through adapters. Never route on C01/C02 etc. to hard-coded plans. Scenarios intentionally accept multiple correct plans; assert constraints and state invariants.

The 16 scenarios include several named variants. Report each variant separately under its parent ID; do not count a single successful variant as the whole scenario. Include two additional candidate-designed cases. Concurrency tests issue genuinely simultaneous requests against the same durable database. A sequential imitation is not concurrency evidence.

Use the same underlying model for both roles if convenient. Two role labels in one model response are not two agents. At least two separately invoked model roles, typed handoffs, review feedback and coordinator state transitions are required for Level 2. A deterministic coordinator is acceptable. Keep permissions and operating rules outside the LLM.

Report scripted engineering tests separately from real-model quality runs. If no model is accessible, mark real runs NOT RUN and provide working adapter configuration and verification commands. Unknown cost is unknown, not zero.
