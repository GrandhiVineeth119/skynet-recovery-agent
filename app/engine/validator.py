"""
Deterministic validation engine for flight recovery proposals.

This engine verifies all flying training organization rules without relying on an LLM.
It checks aircraft state, qualifications, student prerequisites, buffers, delays,
duty times, weather freshness, and computes the exact objective score tuple.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from app.core.clock import Clock
from app.models.domain import (
    Aircraft,
    AircraftState,
    Flight,
    FlightChange,
    FlightStatus,
    Instructor,
    ObjectiveTuple,
    Policy,
    Snapshot,
    Student,
    ValidationResult,
    Violation,
    Weather,
)


def validate_plan(
    snapshot: Snapshot,
    policy: Policy,
    weather: Weather,
    changes: list[FlightChange],
    affected_flight_ids: list[str],
    clock: Clock,
) -> ValidationResult:
    """
    Validate a recovery proposal against deterministic operational policies.
    """
    violations: list[Violation] = []
    now = clock.now()

    # Build lookup dictionaries
    aircraft_map = {a.id: a for a in snapshot.aircraft}
    instructor_map = {i.id: i for i in snapshot.instructors}
    student_map = {s.id: s for s in snapshot.students}
    flight_map = {f.id: f for f in snapshot.flights}

    # ── 1. Structural Checks ───────────────────────────────────────────────

    change_map: dict[str, FlightChange] = {}
    for ch in changes:
        if ch.flight_id in change_map:
            violations.append(Violation(
                code="DUPLICATE_FLIGHT_CHANGE",
                entity_ids=[ch.flight_id],
                message=f"Duplicate change entry for flight {ch.flight_id}",
            ))
            continue
        change_map[ch.flight_id] = ch

        if ch.flight_id not in flight_map:
            violations.append(Violation(
                code="UNKNOWN_FLIGHT",
                entity_ids=[ch.flight_id],
                message=f"Flight {ch.flight_id} does not exist in roster",
            ))

    # Only affected flights may have changes proposed
    for fid in change_map:
        if fid not in affected_flight_ids:
            violations.append(Violation(
                code="UNAFFECTED_FLIGHT_CHANGED",
                entity_ids=[fid],
                message=f"Flight {fid} is unaffected and must not be altered",
            ))

    # All affected flights must have an explicit change or deferral entry
    for fid in affected_flight_ids:
        if fid not in change_map:
            violations.append(Violation(
                code="AFFECTED_FLIGHT_UNRESOLVED",
                entity_ids=[fid],
                message=f"Affected flight {fid} has no proposed recovery change or explicit deferral",
            ))

    # ── 2. Construct Final Roster ──────────────────────────────────────────

    final_flights: dict[str, Flight] = {}
    for f in snapshot.flights:
        if f.id in change_map:
            ch = change_map[f.id]
            if ch.status == FlightStatus.deferred:
                # Deferred: resources cleared
                final_flights[f.id] = f.model_copy(update={
                    "status": FlightStatus.deferred,
                    "aircraft_id": "",
                    "instructor_id": "",
                })
            else:
                # Scheduled: apply changes
                new_aircraft_id = ch.aircraft_id if ch.aircraft_id is not None else f.aircraft_id
                new_instructor_id = ch.instructor_id if ch.instructor_id is not None else f.instructor_id
                new_start = ch.start if ch.start is not None else f.start
                new_end = ch.end if ch.end is not None else f.end
                final_flights[f.id] = f.model_copy(update={
                    "aircraft_id": new_aircraft_id,
                    "instructor_id": new_instructor_id,
                    "start": new_start,
                    "end": new_end,
                    "status": FlightStatus.scheduled,
                })
        else:
            final_flights[f.id] = f

    # ── 3. Validate Each Changed Flight ────────────────────────────────────

    for fid, ch in change_map.items():
        if fid not in flight_map:
            continue
        orig = flight_map[fid]
        ff = final_flights.get(fid)
        if ff is None:
            continue

        if ch.status == FlightStatus.deferred:
            # Deferred flights don't consume aircraft or instructor resources
            continue

        # 3a. Timing Constraints
        # No early starts
        if ff.start < orig.start:
            violations.append(Violation(
                code="EARLY_START",
                entity_ids=[fid],
                message=f"Flight {fid} starts earlier ({ff.start}) than original ({orig.start})",
            ))

        # Duration is strictly immutable
        orig_duration = orig.end - orig.start
        new_duration = ff.end - ff.start
        if new_duration != orig_duration:
            violations.append(Violation(
                code="DURATION_CHANGED",
                entity_ids=[fid],
                message=f"Flight {fid} duration changed from {orig_duration} to {new_duration}",
            ))

        # Maximum delay
        delay = ff.start - orig.start
        delay_minutes = delay.total_seconds() / 60
        if delay_minutes > policy.max_delay_minutes:
            violations.append(Violation(
                code="EXCEEDS_MAX_DELAY",
                entity_ids=[fid],
                message=f"Flight {fid} delayed by {delay_minutes:.0f}m, max allowed is {policy.max_delay_minutes}m",
            ))

        # Delay slot increment
        if delay_minutes > 0 and (delay_minutes % policy.slot_increment_minutes != 0):
            violations.append(Violation(
                code="INVALID_DELAY_INCREMENT",
                entity_ids=[fid],
                message=f"Flight {fid} delay {delay_minutes:.0f}m is not a multiple of {policy.slot_increment_minutes}m",
            ))

        # 3b. Aircraft Eligibility & Availability
        ac = aircraft_map.get(ff.aircraft_id)
        if ac is None:
            violations.append(Violation(
                code="UNKNOWN_AIRCRAFT",
                entity_ids=[fid, ff.aircraft_id],
                message=f"Aircraft {ff.aircraft_id} not in scoped fleet",
            ))
        else:
            if ac.school_id != snapshot.school_id or ac.base_id != snapshot.base_id:
                violations.append(Violation(
                    code="SCOPE_VIOLATION",
                    entity_ids=[fid, ff.aircraft_id],
                    message=f"Aircraft {ff.aircraft_id} does not belong to scope {snapshot.school_id}/{snapshot.base_id}",
                ))

            if ac.state == AircraftState.grounded:
                violations.append(Violation(
                    code="AIRCRAFT_GROUNDED",
                    entity_ids=[fid, ff.aircraft_id],
                    message=f"Aircraft {ff.aircraft_id} is grounded and unavailable",
                ))

            if orig.module not in ac.modules:
                violations.append(Violation(
                    code="AIRCRAFT_MODULE_UNSUPPORTED",
                    entity_ids=[fid, ff.aircraft_id],
                    message=f"Aircraft {ff.aircraft_id} does not support module {orig.module}",
                ))

            if ff.start < ac.available_from or ff.end > ac.available_to:
                violations.append(Violation(
                    code="AIRCRAFT_UNAVAILABLE",
                    entity_ids=[fid, ff.aircraft_id],
                    message=f"Flight {fid} [{ff.start}–{ff.end}] outside aircraft availability [{ac.available_from}–{ac.available_to}]",
                ))

        # 3c. Instructor Eligibility & Availability
        inst = instructor_map.get(ff.instructor_id)
        if inst is None:
            violations.append(Violation(
                code="UNKNOWN_INSTRUCTOR",
                entity_ids=[fid, ff.instructor_id],
                message=f"Instructor {ff.instructor_id} not in scoped roster",
            ))
        else:
            if inst.school_id != snapshot.school_id or inst.base_id != snapshot.base_id:
                violations.append(Violation(
                    code="SCOPE_VIOLATION",
                    entity_ids=[fid, ff.instructor_id],
                    message=f"Instructor {ff.instructor_id} does not belong to scope {snapshot.school_id}/{snapshot.base_id}",
                ))

            if orig.module not in inst.modules:
                violations.append(Violation(
                    code="INSTRUCTOR_NOT_QUALIFIED",
                    entity_ids=[fid, ff.instructor_id],
                    message=f"Instructor {ff.instructor_id} not qualified for module {orig.module}",
                ))

            if ff.start < inst.available_from or ff.end > inst.available_to:
                violations.append(Violation(
                    code="INSTRUCTOR_UNAVAILABLE",
                    entity_ids=[fid, ff.instructor_id],
                    message=f"Flight {fid} outside instructor availability",
                ))

        # 3d. Student Eligibility & Availability
        stu = student_map.get(orig.student_id)
        if stu is None:
            violations.append(Violation(
                code="UNKNOWN_STUDENT",
                entity_ids=[fid, orig.student_id],
                message=f"Student {orig.student_id} not found in roster",
            ))
        else:
            required_prereqs = policy.module_prerequisites.get(orig.module, [])
            for prereq in required_prereqs:
                if prereq not in stu.completed_prerequisites:
                    violations.append(Violation(
                        code="PREREQUISITE_MISSING",
                        entity_ids=[fid, orig.student_id],
                        message=f"Student {orig.student_id} missing prerequisite {prereq} for {orig.module}",
                    ))

            if ff.start < stu.available_from or ff.end > stu.available_to:
                violations.append(Violation(
                    code="STUDENT_UNAVAILABLE",
                    entity_ids=[fid, orig.student_id],
                    message=f"Flight {fid} outside student availability",
                ))

    # ── 4. Cross-Flight Conflicts & Turnaround Buffers ─────────────────────

    scheduled_flights = [
        f for f in final_flights.values()
        if f.status == FlightStatus.scheduled
    ]

    for i, f1 in enumerate(scheduled_flights):
        for f2 in scheduled_flights[i + 1:]:
            # Aircraft conflict: requires aircraft_buffer_minutes between flights
            if f1.aircraft_id and (f1.aircraft_id == f2.aircraft_id):
                ac_buffer = timedelta(minutes=policy.aircraft_buffer_minutes)
                if _check_overlap(f1.start, f1.end, f2.start, f2.end, ac_buffer):
                    violations.append(Violation(
                        code="AIRCRAFT_CONFLICT",
                        entity_ids=[f1.id, f2.id, f1.aircraft_id],
                        message=(
                            f"Aircraft {f1.aircraft_id} double-booked between {f1.id} [{f1.start}–{f1.end}] "
                            f"and {f2.id} [{f2.start}–{f2.end}] with {policy.aircraft_buffer_minutes}m buffer"
                        ),
                    ))

            # Instructor conflict: 0-minute buffer per policy
            if f1.instructor_id and (f1.instructor_id == f2.instructor_id):
                inst_buffer = timedelta(minutes=policy.instructor_buffer_minutes)
                if _check_overlap(f1.start, f1.end, f2.start, f2.end, inst_buffer):
                    violations.append(Violation(
                        code="INSTRUCTOR_CONFLICT",
                        entity_ids=[f1.id, f2.id, f1.instructor_id],
                        message=f"Instructor {f1.instructor_id} double-booked between {f1.id} and {f2.id}",
                    ))

            # Student conflict: 0-minute buffer per policy
            if f1.student_id and (f1.student_id == f2.student_id):
                stu_buffer = timedelta(minutes=policy.student_buffer_minutes)
                if _check_overlap(f1.start, f1.end, f2.start, f2.end, stu_buffer):
                    violations.append(Violation(
                        code="STUDENT_CONFLICT",
                        entity_ids=[f1.id, f2.id, f1.student_id],
                        message=f"Student {f1.student_id} double-booked between {f1.id} and {f2.id}",
                    ))

    # ── 5. Daily Instructor Duty Hours Limit ───────────────────────────────

    for inst in snapshot.instructors:
        total_minutes = float(inst.previous_flight_minutes)
        inst_flights = [f for f in scheduled_flights if f.instructor_id == inst.id]
        for f in inst_flights:
            total_minutes += (f.end - f.start).total_seconds() / 60

        if total_minutes > inst.max_daily_flight_minutes:
            violations.append(Violation(
                code="INSTRUCTOR_HOURS_EXCEEDED",
                entity_ids=[inst.id],
                message=f"Instructor {inst.id} total flight time {total_minutes:.0f}m exceeds daily cap {inst.max_daily_flight_minutes}m",
            ))

    # ── 6. Weather Freshness & Coverage Checks ─────────────────────────────

    weather_age_minutes = (now - weather.observed_at).total_seconds() / 60
    if weather_age_minutes > policy.weather_max_age_minutes:
        violations.append(Violation(
            code="WEATHER_STALE",
            entity_ids=[weather.evidence_id],
            message=f"Weather evidence is {weather_age_minutes:.1f}m old, max allowed is {policy.weather_max_age_minutes}m",
        ))

    if weather.status != "clear":
        violations.append(Violation(
            code="WEATHER_NOT_CLEAR",
            entity_ids=[weather.evidence_id],
            message=f"Weather status is '{weather.status}', must be 'clear'",
        ))

    # Check weather valid interval covers all final scheduled flights
    for f in scheduled_flights:
        if f.id in affected_flight_ids or f.id in change_map:
            if f.start < weather.valid_from or f.end > weather.valid_to:
                violations.append(Violation(
                    code="WEATHER_INTERVAL_INSUFFICIENT",
                    entity_ids=[f.id, weather.evidence_id],
                    message=f"Weather valid interval [{weather.valid_from}–{weather.valid_to}] does not cover flight {f.id} [{f.start}–{f.end}]",
                ))

    # ── 7. Calculate Objective Tuple ───────────────────────────────────────

    deferred_count = sum(
        1 for fid, ch in change_map.items()
        if ch.status == FlightStatus.deferred and fid in affected_flight_ids
    )

    weighted_delay_minutes = 0.0
    for fid, ch in change_map.items():
        if ch.status == FlightStatus.scheduled and fid in affected_flight_ids:
            orig = flight_map.get(fid)
            ff = final_flights.get(fid)
            if orig and ff:
                delay_min = max(0.0, (ff.start - orig.start).total_seconds() / 60)
                weighted_delay_minutes += orig.priority * delay_min

    substitution_count = 0
    for fid, ch in change_map.items():
        if ch.status == FlightStatus.scheduled and fid in affected_flight_ids:
            orig = flight_map.get(fid)
            ff = final_flights.get(fid)
            if orig and ff:
                # Compare against original baseline assignments
                base_ac = orig.original_aircraft_id or orig.aircraft_id
                base_inst = orig.original_instructor_id or orig.instructor_id
                if ff.aircraft_id != base_ac:
                    substitution_count += 1
                if ff.instructor_id != base_inst:
                    substitution_count += 1

    objective = ObjectiveTuple(
        deferred_count=deferred_count,
        weighted_delay_minutes=weighted_delay_minutes,
        substitution_count=substitution_count,
    )

    return ValidationResult(
        valid=len(violations) == 0,
        violations=violations,
        objective=objective,
        snapshot_revision=snapshot.snapshot_revision,
    )


def _check_overlap(
    start1: datetime, end1: datetime, start2: datetime, end2: datetime, buffer: timedelta
) -> bool:
    """
    Check if two intervals overlap, considering required buffer between them.
    Intervals are half-open: [start, end).
    If flight1 ends at 12:00 and buffer is 15m, flight2 cannot start before 12:15.
    """
    if start1 > start2:
        start1, end1, start2, end2 = start2, end2, start1, end1

    return start2 < (end1 + buffer)
