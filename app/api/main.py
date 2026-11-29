"""FastAPI main application entrypoint with middleware and exception handlers."""

from __future__ import annotations

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routers.runs import router as runs_router
from app.core.exceptions import (
    BudgetExceededError,
    ConflictError,
    DeadlineExceededError,
    InvalidToolArgumentsError,
    NotFoundError,
    ScopeError,
    UnknownToolError,
)

app = FastAPI(
    title="Skynet Flight Disruption Recovery API",
    description="Deterministic and multi-agent flight disruption recovery service with optimistic revision CAS and idempotency reconciliation.",
    version="1.0.0",
)

# CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount API routers
app.include_router(runs_router)


# ─── Global Exception Handlers ────────────────────────────────────────────────

@app.exception_handler(ConflictError)
def conflict_exception_handler(request: Request, exc: ConflictError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": str(exc)},
    )


@app.exception_handler(ScopeError)
def scope_exception_handler(request: Request, exc: ScopeError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={"detail": str(exc)},
    )


@app.exception_handler(NotFoundError)
def not_found_exception_handler(request: Request, exc: NotFoundError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": str(exc)},
    )


@app.exception_handler(InvalidToolArgumentsError)
def invalid_args_exception_handler(request: Request, exc: InvalidToolArgumentsError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": str(exc)},
    )


@app.exception_handler(UnknownToolError)
def unknown_tool_exception_handler(request: Request, exc: UnknownToolError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={"detail": str(exc)},
    )


@app.exception_handler(DeadlineExceededError)
def deadline_exceeded_handler(request: Request, exc: DeadlineExceededError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        content={"detail": str(exc)},
    )


@app.exception_handler(BudgetExceededError)
def budget_exceeded_handler(request: Request, exc: BudgetExceededError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"detail": str(exc)},
    )


@app.get("/healthz", status_code=status.HTTP_200_OK)
@app.get("/health", status_code=status.HTTP_200_OK)
def health_check() -> dict[str, str]:
    """Liveness probe."""
    return {"status": "ok", "service": "skynet-recovery-agent"}


@app.get("/", status_code=status.HTTP_200_OK)
def root_info() -> dict[str, str]:
    """Root info."""
    return {
        "service": "Skynet Flight Disruption Recovery API",
        "docs_url": "/docs",
        "health_url": "/healthz",
    }
