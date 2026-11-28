"""Unit tests for objective comparator and proposal ranking logic."""

from app.engine.comparator import compare_objectives, rank_proposals
from app.models.domain import ObjectiveTuple, Proposal


def test_comparator_tier1_deferral_dominates():
    """Fewer deferred flights strictly beats lower delay."""
    # Plan A: 0 deferred, 500m delay
    obj_a = ObjectiveTuple(deferred_count=0, weighted_delay_minutes=500.0, substitution_count=5)
    # Plan B: 1 deferred, 0m delay
    obj_b = ObjectiveTuple(deferred_count=1, weighted_delay_minutes=0.0, substitution_count=0)

    # obj_a is strictly better because deferred_count is lower
    assert compare_objectives(obj_a, obj_b) == -1
    assert compare_objectives(obj_b, obj_a) == 1


def test_comparator_tier2_delay_dominates():
    """When deferred flights are tied, lower priority-weighted delay strictly wins."""
    # Both 0 deferred
    obj_a = ObjectiveTuple(deferred_count=0, weighted_delay_minutes=375.0, substitution_count=4)
    obj_b = ObjectiveTuple(deferred_count=0, weighted_delay_minutes=450.0, substitution_count=1)

    assert compare_objectives(obj_a, obj_b) == -1
    assert compare_objectives(obj_b, obj_a) == 1


def test_comparator_tier3_candidate_a_tiebreak():
    """
    Candidate A (C17): When deferred flights and weighted delay are identical (e.g. 0 and 0.0),
    substitution count strictly breaks the tie.
    """
    # Option 1: 0 deferred, 0.0 delay, 2 substitutions (Consolidated A2)
    option_1 = ObjectiveTuple(deferred_count=0, weighted_delay_minutes=0.0, substitution_count=2)
    # Option 2: 0 deferred, 0.0 delay, 3 substitutions (Split A2/A3)
    option_2 = ObjectiveTuple(deferred_count=0, weighted_delay_minutes=0.0, substitution_count=3)

    assert compare_objectives(option_1, option_2) == -1
    assert compare_objectives(option_2, option_1) == 1


def test_comparator_exact_tie():
    obj_a = ObjectiveTuple(deferred_count=1, weighted_delay_minutes=150.0, substitution_count=2)
    obj_b = ObjectiveTuple(deferred_count=1, weighted_delay_minutes=150.0, substitution_count=2)

    assert compare_objectives(obj_a, obj_b) == 0


def test_rank_proposals_sorting():
    p1 = Proposal(
        proposal_id="P1",
        snapshot_revision=1,
        policy_revision=1,
        weather_evidence_id="WX-1",
        weather_version=1,
        changes=[],
        objective=ObjectiveTuple(deferred_count=1, weighted_delay_minutes=50.0, substitution_count=1),
    )
    p2 = Proposal(
        proposal_id="P2",
        snapshot_revision=1,
        policy_revision=1,
        weather_evidence_id="WX-1",
        weather_version=1,
        changes=[],
        objective=ObjectiveTuple(deferred_count=0, weighted_delay_minutes=375.0, substitution_count=2),
    )
    p3 = Proposal(
        proposal_id="P3",
        snapshot_revision=1,
        policy_revision=1,
        weather_evidence_id="WX-1",
        weather_version=1,
        changes=[],
        objective=ObjectiveTuple(deferred_count=0, weighted_delay_minutes=200.0, substitution_count=2),
    )

    ranked = rank_proposals([p1, p2, p3])
    # Expected order: P3 (0 def, 200m) -> P2 (0 def, 375m) -> P1 (1 def, 50m)
    assert [p.proposal_id for p in ranked] == ["P3", "P2", "P1"]
