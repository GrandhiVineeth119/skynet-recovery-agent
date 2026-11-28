# AI Usage & Verification Log

This document records the artificial intelligence and large language model tooling used during the design, implementation, and verification of the **Skynet Flight Disruption Recovery Service**.

---

## 1. Tooling & Agent Stack Summary

| Component | Technology / Model | Role in System |
| :--- | :--- | :--- |
| **Development Assistant** | Google DeepMind Antigravity Agent | Code scaffolding, architecture synthesis, test generation |
| **Recovery Planner Agent** | Gemini 2.5 Flash / Pro (`gemini-2.5-flash`) | Formulates recovery plan candidate assignments from live snapshot |
| **Operations Reviewer Agent** | Gemini 2.5 Pro (`gemini-2.5-pro`) | Zero-tool operational reviewer auditing schedule realism |
| **Validation Gate** | Deterministic Python Engine (Zero LLM) | Enforces hard constraints: duty hours, buffers, weather |
| **Mock / Unit Testing Adapter** | `ScriptedModelAdapter` | Deterministic simulation of model turns for CI/CD test harness |

---

## 2. Representative Prompts

### Prompt 1: Level 2 Recovery Planner System Prompt
```markdown
You are an autonomous flight operations recovery planner for flying school {school_id} at base {base_id}.
A disruption occurred on disruption ID: {disruption_id}.
Your objective is to propose a safe, minimal-delay recovery schedule for all affected flights.

Operating Constraints & Hard Policies:
1. Fleet Qualifications: Module NAV requires Cessna 172. Piper Archer supports BASIC only.
2. Turnaround Buffer: Maintain at least 15 minutes between flights on the same aircraft.
3. Instructor Duty Limits: Daily flight minutes cannot exceed max_minutes (I1 max: 240m, currently 120m).
4. Weather: Only schedule within valid weather observation windows with status 'clear'.
5. Delay Increments: Departures may only be delayed in 15-minute slot increments (max delay: 90m).
6. Unaffected Flights: Never modify flights unaffected by the disruption (F3, F4).

Format your plan proposal strictly as JSON:
{
  "changes": [
    {
      "flight_id": "F1",
      "status": "scheduled",
      "aircraft_id": "A2",
      "instructor_id": "I1",
      "start": "2026-12-01T12:15:00+05:30",
      "end": "2026-12-01T13:15:00+05:30",
      "reason": "Sequential shift to A2 after F3"
    }
  ],
  "decision_summary": "Sequential recovery on aircraft A2"
}
```

### Prompt 2: Operations Reviewer System Prompt (Anti-Hallucination)
```markdown
You are an expert Flight Operations Reviewer auditing recovery proposals for flying school {school_id} at base {base_id}.
You do not have access to tools. Evaluate the proposal strictly against operational safety, turnaround feasibility, and fleet realism.

Anti-Hallucination Policy:
- You must cite concrete entity IDs (aircraft_id, instructor_id, flight_id) for every issue identified.
- Generic, vague, or non-specific objections (e.g., "Schedule seems tight") will be rejected by the validation layer.
- If the plan is operationally sound and realistic, accept it.

Format your review strictly as JSON:
{
  "decision": "accept" | "revise",
  "issues": [
    {
      "code": "INSUFFICIENT_TURNAROUND",
      "entity_ids": ["A2", "F1", "F2"],
      "requested_change": "Ensure at least 15 minutes buffer between F1 arrival and F2 departure on A2"
    }
  ],
  "recommendation": "Summary explanation of review determination"
}
```

---

## 3. Independently Verified Execution Trace

The trace below captures the full lifecycle of test case `tests/scenarios/test_level2_scenarios.py::test_scenario_c09_reviewer_correction`, executed on Python 3.14 on Windows under pytest:

```
=== Scenario C09: Reviewer Correction Lifecycle ===
1. Run Initialization:
   - Run ID: run-c09
   - Level: 2
   - Disruption: D1 (Aircraft A1 grounded)
   - State: queued -> planning

2. Planning Cycle 1:
   - Planner Model Call #1: Proposes assigning F1 to grounded aircraft A1.
   - Deterministic Gate: Flags A1 is grounded.
   - Operations Reviewer Call #1:
     Reviewer Decision: "revise"
     Issue Reported: code="AIRCRAFT_GROUNDED", entity_ids=["A1"], requested_change="A1 is grounded; use A2"
   - Coordinator State: Transition to 'revising'
   - Revision Round: 1 / 2 consumed.

3. Planning Cycle 2:
   - Planner Model Call #2: Receives reviewer feedback citing A1.
     Revised Plan:
       * F1 assigned to A2 (12:15 - 13:15)
       * F2 assigned to A2 (13:30 - 14:30)
   - Deterministic Gate: All constraints pass (valid=True).
     Objective: deferred_count=0, weighted_delay_minutes=375.0, substitution_count=2.
   - Operations Reviewer Call #2:
     Reviewer Decision: "accept", issues=[]
   - Coordinator State: Transition to 'awaiting_approval'.

4. Verification:
   - Stored Run status: awaiting_approval.
   - Revision count used: 1.
   - Plan hash: 64-character SHA-256 computed and matched.
   - Test assertion: PASSED.
```
