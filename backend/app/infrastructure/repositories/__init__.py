"""Repository adapters implementing the domain persistence ports (Step 2).

`SqlLeadRepository` implements `LeadRepositoryPort`; `SqlJobRepository`
implements `JobRepositoryPort`; `SqlJobLeadRepository` implements
`JobLeadRepositoryPort` (the job-to-lead association, Step 5); `SqlLocationRepository`
implements `LocationRepositoryPort` (the read-only pincode/area catalogue,
Milestone 2). All are constructed by the container from the `Database` session
factory and injected as their ports.
"""

from app.infrastructure.repositories.job_lead_repository import SqlJobLeadRepository
from app.infrastructure.repositories.job_repository import SqlJobRepository
from app.infrastructure.repositories.lead_repository import SqlLeadRepository
from app.infrastructure.repositories.location_repository import SqlLocationRepository

__all__ = [
    "SqlJobLeadRepository",
    "SqlJobRepository",
    "SqlLeadRepository",
    "SqlLocationRepository",
]
