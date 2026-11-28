"""Canonical hashing utility for proposals and payloads."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from app.models.domain import Proposal


def compute_proposal_hash(proposal: Proposal) -> str:
    """
    Compute deterministic SHA-256 hash of a proposal.
    Serializes canonical JSON excluding only the proposal_hash field.
    """
    data = proposal.model_dump(mode="json")
    data.pop("proposal_hash", None)
    canonical_json = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def compute_canonical_hash(payload: dict[str, Any]) -> str:
    """
    Compute deterministic SHA-256 hash of any arbitrary dictionary payload.
    """
    canonical_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
