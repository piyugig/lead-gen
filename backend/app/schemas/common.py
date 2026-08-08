"""Schemas shared across every endpoint.

The error envelope is the important one: it is the contract the Chrome extension
branches on. Every failure -- validation, domain error, or unhandled crash --
comes back in exactly this shape, so the extension has one error path, not three.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ErrorDetail(BaseModel):
    """The body of an error response."""

    model_config = ConfigDict(frozen=True)

    code: str = Field(
        description=(
            "Stable machine-readable identifier, e.g. CAPTCHA_DETECTED. Clients must "
            "branch on this, never on `message`, which is free to be reworded."
        ),
        examples=["VALIDATION_ERROR"],
    )
    message: str = Field(
        description="Human-readable explanation, safe to display to the user.",
        examples=["The submitted data is invalid."],
    )
    retryable: bool = Field(
        default=False,
        description=(
            "Whether retrying the identical request could plausibly succeed. A timeout "
            "is retryable; a validation error never is."
        ),
    )
    details: dict[str, Any] | None = Field(
        default=None,
        description="Structured context about the failure. Never contains secrets.",
    )
    request_id: str = Field(
        description="Correlation id. Quote this when reporting a problem; it locates "
        "every log line produced by the failing request.",
        examples=["3f1a9c0b7d4e4f0aa1b2c3d4e5f60718"],
    )


class ErrorResponse(BaseModel):
    """The envelope returned by every non-2xx response."""

    model_config = ConfigDict(frozen=True)

    error: ErrorDetail
