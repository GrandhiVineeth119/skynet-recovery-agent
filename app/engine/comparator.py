"""Objective tuple calculation and comparator logic for recovery proposals."""

from __future__ import annotations

from app.models.domain import ObjectiveTuple, Proposal


def compare_objectives(obj_a: ObjectiveTuple, obj_b: ObjectiveTuple) -> int:
    """
    Compare two objective tuples according to policy tiebreaker rules:
    1. deferred_count (lower is better)
    2. weighted_delay_minutes (lower is better)
    3. substitution_count (lower is better)

    Returns:
        -1 if obj_a is strictly better than obj_b
         1 if obj_b is strictly better than obj_a
         0 if they are exactly tied
    """
    tup_a = obj_a.as_tuple()
    tup_b = obj_b.as_tuple()

    if tup_a < tup_b:
        return -1
    elif tup_a > tup_b:
        return 1
    return 0


def rank_proposals(proposals: list[Proposal]) -> list[Proposal]:
    """
    Sort a list of proposals by validity first, then their objective tuples.
    Valid proposals (is_valid=True) strictly precede invalid ones.
    Proposals without an objective are sorted to the end.
    """
    def sort_key(p: Proposal) -> tuple[int, int, float, int]:
        is_valid_rank = 0 if p.is_valid else 1
        if p.objective is None:
            return (is_valid_rank, 999999, float("inf"), 999999)
        return (is_valid_rank, *p.objective.as_tuple())

    return sorted(proposals, key=sort_key)
