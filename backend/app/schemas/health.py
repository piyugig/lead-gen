"""Schemas for GET /api/v1/health."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.domain.entities import ComponentHealth, SystemHealth
from app.domain.enums import HealthStatus


class ComponentHealthResponse(BaseModel):
    """The health of one component."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="Component identifier.", examples=["filesystem"])
    status: HealthStatus = Field(description="healthy | degraded | unhealthy")
    detail: str = Field(
        description="What was checked and, on failure, what is wrong.",
        examples=["The data and log directories exist and are writable."],
    )
    latency_ms: float = Field(description="How long the probe took, in milliseconds.")
    metadata: dict[str, str] = Field(
        default_factory=dict,
        description="Structured facts about the component, such as the paths probed.",
    )

    @classmethod
    def from_domain(cls, component: ComponentHealth) -> ComponentHealthResponse:
        return cls(
            name=component.name,
            status=component.status,
            detail=component.detail,
            latency_ms=component.latency_ms,
            metadata=dict(component.metadata),
        )


class HealthResponse(BaseModel):
    """The aggregate health of the service.

    The Chrome extension polls this to render its connection indicator and to
    decide whether to enable the Search button.
    """

    model_config = ConfigDict(frozen=True)

    status: HealthStatus = Field(
        description=(
            "healthy: everything works. degraded: the service works but something is "
            "impaired (export may fail). unhealthy: the service cannot do its job."
        )
    )
    version: str = Field(description="Application version.", examples=["0.1.0"])
    environment: str = Field(description="Active environment.", examples=["development"])
    uptime_seconds: float = Field(description="Seconds since the process started.")
    checked_at: datetime = Field(description="When the probes ran, in UTC.")
    components: list[ComponentHealthResponse] = Field(
        description="One entry per registered health check."
    )

    @classmethod
    def from_domain(cls, health: SystemHealth) -> HealthResponse:
        return cls(
            status=health.status,
            version=health.version,
            environment=health.environment,
            uptime_seconds=health.uptime_seconds,
            checked_at=health.checked_at,
            components=[
                ComponentHealthResponse.from_domain(component) for component in health.components
            ],
        )
