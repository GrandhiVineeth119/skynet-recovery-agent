# Video Demonstration Script (Under 3 Minutes)

This script provides a precise, time-coded walkthrough for recording the 3-minute demonstration video required for the **Skynet Flight Disruption Recovery Service** assessment.

**Maximum Duration:** 3 minutes (180 seconds)  
**File Size Target:** Under 100 MB  
**Key Goal:** Explain operational evidence, role separation, and concurrency safety rather than decorative UI.

---

## Timeline & Narration Script

```
[0:00 - 0:30] Context & Disruption Setup
[0:30 - 1:00] Architecture: Level 1 vs Level 2 Role Separation
[1:00 - 1:45] Live Demo: Planner, Hard Rules Gate & Operations Reviewer
[1:45 - 2:30] Live Demo: Dispatcher Approval, Atomic Apply & CAS Collision
[2:30 - 3:00] Verification Suite: 18 Scenarios & Concurrency Proof
```

---

### Segment 1: Context & Disruption Setup (0:00 – 0:30)
- **Visual:** Terminal showing repository root and candidate kit data (`candidate_kit/data/snapshot.json`, `disruption.json`).
- **Narration:**
  > "Hello. Today we demonstrate the Skynet Flight Disruption Recovery Service, built for flight training academies.
  > Our operational base is `school_a/base_1` on 1 December 2026 at 10:30 IST. 
  > A maintenance disruption grounds aircraft A1. This affects two scheduled flights: Flight F1, a high-priority Navigation flight, and Flight F2, a Basic training flight. 
  > Meanwhile, unaffected flights F3 and F4 on aircraft A2 and A3 must remain completely untouched."

---

### Segment 2: Architecture & Multi-Agent Separation (0:30 – 1:00)
- **Visual:** Open `README.md` or `DECISIONS.md` showing the architecture Mermaid diagram.
- **Narration:**
  > "We implemented two distinct levels of agent autonomy:
  > Level 1 is a single autonomous agent using read-only tools to investigate and rank options. By design, it has zero write permissions and cannot mutate the flying roster.
  > Level 2 is a supervised multi-agent coordinator that cleanly separates concerns:
  > An LLM Recovery Planner formulates schedules;
  > A 100% deterministic, zero-LLM Python Hard Rules Gate validates operational invariants like pilot duty limits, turnaround buffers, and weather freshness;
  > An independent Operations Reviewer audits operational realism with a strict anti-hallucination constraint requiring concrete entity IDs;
  > And finally, a human dispatcher must approve before an atomic CAS engine commits changes."

---

### Segment 3: Live Narrative Demonstration (1:00 – 1:45)
- **Visual:** Terminal window running `python cli.py demo D1 --level 2`.
- **Narration:**
  > "Let's run the Level 2 demonstration using our CLI tool.
  > Notice the relative timestamps:
  > At t+0.0s, the SQLite database is seeded under WAL mode with foreign scope stripped.
  > The Planner receives the disruption and explores candidate reassignments.
  > The Hard Rules Gate verifies aircraft A2's qualification for NAV and confirms the 15-minute turnaround buffer between flights.
  > The Operations Reviewer audits the plan and verifies duty hours.
  > Because all rules pass, the state machine transitions to `awaiting_approval` and generates a 64-character canonical SHA-256 proposal hash."

---

### Segment 4: Human Approval, Atomic Apply & CAS Collision (1:45 – 2:30)
- **Visual:** Terminal output continuing to the `[APPLY]`, `[IDEMP]`, and `[SAFETY]` log lines.
- **Narration:**
  > "Now the human dispatcher approves the proposal. The approval is bound to live snapshot revision 1, weather evidence WX-1, and an explicit 10-minute TTL.
  > At t+0.4s, the atomic apply transaction begins using `BEGIN IMMEDIATE`.
  > It executes an optimistic revision CAS: `UPDATE snapshots SET revision = revision + 1 WHERE revision = 1`.
  > Snapshot revision bumps from 1 to 2, and flights F1 and F2 are updated.
  > Notice the next two tests:
  > First, an identical request replays idempotently without double-mutating the roster.
  > Second, when an apply is attempted with stale revision 1, the CAS engine detects the mismatch and immediately rolls back, raising `ConflictError('SNAPSHOT_REVISION_STALE')`. Live flight operations are fully protected from race conditions."

---

### Segment 5: Automated Test Suite & Scenario Verification (2:30 – 3:00)
- **Visual:** Run `python -m pytest -v` in terminal showing 99 passing tests.
- **Narration:**
  > "Every invariant is continuously verified across 99 automated tests.
  > This includes all 16 candidate kit scenarios plus our two candidate-designed scenarios: C17, proving Tier-3 substitution tiebreakers, and C18, proving approval TTL expiration racing commit-time revalidation.
  > Concurrency is proven through real multi-threaded worker pools under SQLite WAL.
  > Full architecture decisions, evaluation matrices, and trace logs are documented in `DECISIONS.md`, `EVALUATION.md`, and `AI_USAGE.md`. Thank you."

---

## Recording Tips for Candidate

1. **Terminal Font Size:** Set terminal font to 14pt–16pt (e.g. Menlo, Consolas, JetBrains Mono) with high contrast dark background.
2. **Resolution:** 1080p (1920x1080) at 30 fps is ideal to stay comfortably under 100 MB.
3. **Pacing:** Speak at a steady, clear conversational pace (~130 words per minute).
4. **Commands to Run:**
   - Command 1: `python cli.py demo D1 --level 2`
   - Command 2: `python -m pytest tests/scenarios/`
