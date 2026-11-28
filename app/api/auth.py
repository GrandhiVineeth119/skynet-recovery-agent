"""Authentication middleware and FastAPI dependencies for token-based identity verification."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional
from fastapi import Depends, Header, HTTPException, status

from app.models.domain import Identity, Role

DEFAULT_IDENTITIES_FILE = Path(__file__).parent.parent.parent / "candidate_kit" / "data" / "identities.json"


def load_identities(identities_path: Path = DEFAULT_IDENTITIES_FILE) -> dict[str, Identity]:
    """Load authorized identities from authoritative identities.json fixture."""
    registry: dict[str, Identity] = {}
    if identities_path.exists():
        data = json.loads(identities_path.read_text(encoding="utf-8"))
        for item in data:
            role_enum = Role(item["role"])
            identity = Identity(
                token=item["token"],
                actor_id=item["actor_id"],
                school_id=item["school_id"],
                base_id=item["base_id"],
                role=role_enum,
            )
            registry[item["token"]] = identity
    return registry


_IDENTITIES_CACHE: dict[str, Identity] = load_identities()


def reload_identities(identities_path: Path = DEFAULT_IDENTITIES_FILE) -> dict[str, Identity]:
    """Refresh cached identities."""
    global _IDENTITIES_CACHE
    _IDENTITIES_CACHE = load_identities(identities_path)
    return _IDENTITIES_CACHE


def get_current_actor(authorization: Optional[str] = Header(None)) -> Identity:
    """
    FastAPI dependency extracting and authenticating actor identity from Bearer token.
    Enforces strict token validation and tenant scope binding.
    """
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authorization format. Must be 'Bearer <token>'",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = authorization.replace("Bearer ", "").strip()
    actor = _IDENTITIES_CACHE.get(token)

    if actor is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or unrecognized bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return actor


def require_dispatcher(actor: Identity = Depends(get_current_actor)) -> Identity:
    """
    FastAPI dependency asserting that the authenticated caller has the 'dispatcher' role.
    Rejects viewers, auditors, and non-dispatcher callers with HTTP 403 Forbidden.
    """
    if actor.role != Role.dispatcher:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Forbidden: role '{actor.role.value}' cannot authorize or apply operational schedule changes",
        )
    return actor
