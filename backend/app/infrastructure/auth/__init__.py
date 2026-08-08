"""Authentication adapters (Milestone 6).

`MockJwtValidator` verifies a development HS256 JWT so the auth pipeline can be
built and tested before NQD's OAuth is available. The production `NqdJwtValidator`
(verifying an RS256 token against NQD's JWKS) is added when NQD exposes its
endpoints; both implement `TokenValidatorPort`.
"""

from app.infrastructure.auth.mock_entitlement import MockEntitlement
from app.infrastructure.auth.mock_validator import MockJwtValidator

__all__ = ["MockEntitlement", "MockJwtValidator"]
