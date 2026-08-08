"""The health-check port.

A health check is a self-contained probe of one dependency. The `HealthService`
knows nothing about *what* is being checked -- it just runs every registered
port and aggregates the results.

That is what makes the endpoint honest as the system grows: Step 2 registers a
`DatabaseHealthCheck`, Step 3 registers a `BrowserHealthCheck`, and `/health`
starts reporting on them without a line of the endpoint or the service changing.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.domain.entities import ComponentHealth


class HealthCheckPort(ABC):
    """A probe of a single component's health."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Stable component identifier, e.g. "database". Appears in the response."""

    @property
    def critical(self) -> bool:
        """Whether a failure of this component makes the whole system UNHEALTHY.

        A non-critical component that fails downgrades the system to DEGRADED
        instead. The database is critical (nothing can be saved without it); the
        export directory is not (scraping still works, export will not).

        Defaults to True: a new check must opt *out* of being critical, so that
        forgetting to think about it fails safe.
        """
        return True

    @abstractmethod
    async def check(self) -> ComponentHealth:
        """Probe the component.

        Implementations must never raise. A health check that throws takes down
        the endpoint whose entire job is to report that something is broken.
        Catch everything, and return an UNHEALTHY `ComponentHealth` instead.
        """
